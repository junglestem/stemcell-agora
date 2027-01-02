"""Query schemas for the deployment's staged integration records."""
import json
import logging
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import partial
from math import isfinite

from django.db import connections

from apps.commondata import services as shared
from apps.core.services import utcnow

from .. import integrations
from ..integrations.query import MAX_LIMIT
from ..integrations.schema import Origin, OriginKind
from ..query_protection import QueryBudgetExceeded
from ..semantics import wiki_pack
from ..services import INTEGRATION_NAMES, integration_names
from .outcomes import empty_read, settled_source, unavailable

logger = logging.getLogger(__name__)

# Entity -> (collector dataset, allowlisted scalar projections).
# A projection names a public query field, its type and the path in the staged payload.
# Bindings are this book filtered by the collector catalog. A staged dataset with no
# projection here and no exclusion fails the exposure check.
_PLAID_KEYS = {"plaid", "plaid_demo"}
_PLAID_BALANCE_SIGNS = {"depository": 1, "investment": 1, "credit": -1, "loan": -1}
_QUICKBOOKS_KEYS = {"quickbooks", "quickbooks_demo"}
# Each demo key registers the same staged schema as its parent and borrows its pack.
_DEMO_PARENT_PACKS = {"quickbooks_demo": "quickbooks", "plaid_demo": "plaid"}


@dataclass(frozen=True)
class Lookup:
    """One catalog-declared reference: source field, same-integration dataset, field taken."""

    source: str
    dataset: str
    take: str
    target: str = "id"


@dataclass(frozen=True)
class DerivedProjection:
    """Read-time catalog entry: output fields plus posting set and lookup chains.

    ``documents`` maps a staged dataset to ``(lookups, direction)``. Each lookup
    step writes an output from a ``Lookup``; later steps may consume earlier
    outputs on the same projected row. Direction is ``1`` or ``-1``.
    """

    fields: str
    documents: dict
    origins: dict[str, Origin]


_QBO_PROFIT_ENTITY = "profit_line"

# Shared catalog entry for both QuickBooks twins. Posted sales, purchases and
# ledger adjustments affect profit. Credits and refunds reverse document
# direction. Payment and billpayment settle balances and are outside this set.
# Estimates and purchase orders are non-posting. Transfers and deposits are out.
_QBO_ACCOUNT = Lookup("account_id", "account", "AccountType", "Id")
_QBO_SALES = (
    ("account_id", Lookup("item_id", "item", "IncomeAccountRef.value", "Id")),
    ("account_type", _QBO_ACCOUNT),
)
_QBO_DIRECT = (("account_type", _QBO_ACCOUNT),)
_PROFIT_ORIGINS = {
    "source_record": Origin(OriginKind.BOOKKEEPING, "Staged record identifier plus the zero-based line index."),
    "document": Origin(OriginKind.DERIVED, "Name of the staged dataset containing the posting document."),
    "date": Origin(OriginKind.RENAMED, "TxnDate"),
    "amount": Origin(OriginKind.RENAMED, "Line[].Amount"),
    "currency": Origin(OriginKind.RENAMED, "CurrencyRef.value"),
    "description": Origin(OriginKind.FALLBACK, "Line[].Description → PrivateNote → empty string (first nonempty value)"),
    "signed_amount": Origin(
        OriginKind.DERIVED,
        "Sign Line[].Amount positive for income and negative for expenses. Reverse that sign for "
        "debits to income or credits to expenses on journal entries, and reverse document "
        "direction for credit memos, refund receipts and vendor credits. Empty when the amount, "
        "supported account type or required journal posting type is unavailable.",
    ),
}
_QBO_PROFIT_LINE = DerivedProjection(
    fields="document date:d account_type amount:n signed_amount:n currency description",
    origins=_PROFIT_ORIGINS,
    documents={
        "invoice": (_QBO_SALES, 1),
        "salesreceipt": (_QBO_SALES, 1),
        "creditmemo": (_QBO_SALES, -1),
        "refundreceipt": (_QBO_SALES, -1),
        "bill": (_QBO_DIRECT, 1),
        "purchase": (_QBO_DIRECT, 1),
        "vendorcredit": (_QBO_DIRECT, -1),
        "journalentry": (_QBO_DIRECT, 1),
    },
)


def _quickbooks_projections():
    """Expose richer fields for selected entities and identity metadata for the rest."""
    from apps.commondata.services import collector_datasets

    wide = "id:Id updated:MetaData.LastUpdatedTime"
    book = {
        "invoice": ("invoice", "id:Id number:DocNumber date:d:TxnDate due_date:d:DueDate customer:CustomerRef.name total:n:TotalAmt balance:n:Balance currency:CurrencyRef.value aging_bucket"),
        "bill": ("bill", f"{wide} due_date:d:DueDate balance:n:Balance total:n:TotalAmt aging_bucket"),
        "payment": ("payment", "id:Id date:d:TxnDate customer:CustomerRef.name total:n:TotalAmt currency:CurrencyRef.value"),
        "account": ("account", "id:Id name:Name type:AccountType active:b:Active balance:n:CurrentBalance currency:CurrencyRef.value"),
        "exchangerate": ("exchangerate", "source:SourceCurrencyCode target:TargetCurrencyCode as_of:d:AsOfDate rate:n:Rate updated:MetaData.LastUpdatedTime"),
        "taxclassification": (
            "taxclassification",
            "id:Id name:Name code:Code description:Description level:Level parent_name:ParentRef.name parent_id:ParentRef.value",
        ),
    }
    for dataset in sorted(collector_datasets()["quickbooks"]):
        book.setdefault(dataset, (dataset, wide))
    return book


# Typed POST /stat/report/<interval>.<scope> stages this series. The attrs are
# time, bytes, tx_bytes, and rx_bytes.
_UNIFI_REPORT_SERIES = "time:i bytes:n tx_bytes:n rx_bytes:n"
# Bare GET left {} on the DPI datasets and {o, oid, site} on these twelve reports.
# An empty typed poll writes _empty.<dataset> and does not replace that current
# fact, and this poller does not retire a shorter window. Client (.user) reports
# stay on GET, so they are not in this set.
_UNIFI_TYPED_DETAIL = frozenset({
    "stat_dpi",
    "stat_sitedpi",
    *(
        f"stat_report_{period}.{suffix}"
        for period in ("5minutes", "hourly", "daily", "monthly")
        for suffix in ("ap", "gw", "site")
    ),
})


PROJECTIONS = {
    "meta": {
        "page_profile": ("page_profile", "id name username about category description fan_count:i followers_count:i is_published:b link website phone"),
        "ad_account_profile": ("ad_account_profile", "id account_id name account_status:i disable_reason:i currency timezone_id:i timezone_name timezone_offset_hours_utc:n business_country_code amount_spent:n balance:n spend_cap:n"),
        "instagram_profile": ("instagram_profile", "id username name biography website followers_count:i follows_count:i media_count:i profile_picture_url"),
        "page_insight": ("page_insight", "account_id asset_id metric period start_date:d end_time:d value:n"),
        "instagram_account_insight": ("instagram_account_insight", "account_id asset_id metric period start_date:d end_time:d value:n"),
        "instagram_media_insight": ("instagram_media_insight", "account_id asset_id metric period start_date:d end_time:d value:n"),
        "ads_insight": ("ads_insight", "account_id account_currency level campaign_id campaign_name adset_id adset_name ad_id ad_name date_start:d date_stop:d spend:n impressions:i reach:i clicks:i ctr:n"),
        "ads_conversion": ("ads_conversion", "account_id level campaign_id adset_id ad_id date_start:d date_stop:d measure action_type value:n"),
    },
    "analytics": {
        "event": ("event", "property_id name:dimensions.eventName count:i:metrics.eventCount users:i:metrics.totalUsers"),
        "daily_traffic": ("daily_traffic", "property_id date:d:dimensions.date sessions:i:metrics.sessions users:i:metrics.totalUsers"),
        "top_page": ("top_page", "property_id page:dimensions.pagePath views:i:metrics.screenPageViews users:i:metrics.totalUsers"),
        "traffic_source": ("traffic_source", "property_id source:dimensions.sessionSource medium:dimensions.sessionMedium sessions:i:metrics.sessions users:i:metrics.totalUsers"),
        "host_name": ("host_name", "property_id host:dimensions.hostName sessions:i:metrics.sessions"),
    },
    "github": {
        "workflow_job": ("workflow_job", "id:i run_id:i name workflow_name head_sha status conclusion started_at completed_at"),
        "repository": ("repository", "name full_name description default_branch private:b"),
        "pull": ("pull", "number:i title state created_at merged_at body body_text body_html"),
        "branch": ("branch", "name sha:commit.sha protected:b"),
        "commit": ("commit", "sha message:commit.message committed_at:commit.committer.date html_url"),
        "workflow_run": ("workflow_run", "id:i name head_branch head_sha run_attempt:i status conclusion created_at updated_at"),
        "check_run": ("check_run", "id:i name head_sha status conclusion started_at completed_at details_url"),
        "open_count": ("open_count", "number:i"),
        "main_ci": ("main_ci", "conclusion total:i"),
        "merges": ("merges", "count:i"),
        "gate": ("gate", "check"),
    },
    "godaddy": {
        "domain": ("domain", "domain status expires renew_auto:b:renewAuto"),
        "dns_record": ("dns_record", "name type data ttl:i"),
    },
    "homeassistant": {
        "config": ("config", "location_name version time_zone state length_unit:unit_system.length"),
        "state": ("state", "entity_id state name:attributes.friendly_name unit:attributes.unit_of_measurement last_changed"),
        "api_status": ("api_status", "message"),
        "service": ("service", "domain"),
        "event": ("event", "event listener_count:i"),
        "component": ("component", "name"),
        "discovery_info": ("discovery_info", "location_name version base_url"),
        "calendar": ("calendar", "entity_id name"),
        "calendar_event": ("calendar_event", "calendar_entity_id summary start_at:start.dateTime end_at:end.dateTime start_date:d:start.date end_date:d:end.date"),
        "history": ("history", "entity_id state last_changed last_updated name:attributes.friendly_name"),
        "logbook": ("logbook", "entity_id name state when"),
    },
    "plaid": {
        "item": ("item", "item_id institution_id consent_expiration_time update_type error_code:error.error_code"),
        "account": ("account", "account_id name type subtype current:n:balances.current available:n:balances.available currency:balances.iso_currency_code"),
        "balance": ("balance", "account_id name type subtype current:n:balances.current available:n:balances.available limit:n:balances.limit currency:balances.iso_currency_code signed_balance:n"),
        "transaction": ("transaction", "transaction_id account_id name date:d amount:n pending:b currency:iso_currency_code"),
        "removed_transaction": ("removed_transaction", "transaction_id account_id"),
        "liability": ("liability", "account_id minimum_payment_amount:n next_monthly_payment:n next_payment_amount:n next_payment_due_date:d last_payment_amount:n last_payment_date:d last_statement_balance:n last_statement_issue_date:d interest_rate_percentage:n interest_rate:n:interest_rate.percentage is_overdue:b"),
        "liability_apr": ("liability_apr", "apr_percentage:n apr_type balance_subject_to_apr:n interest_charge_amount:n"),
    },
    "porkbun": {
        "dns_access": ("dns_access", "domain api_access:b"),
        "domain": ("domain", "domain status expiry_date:expireDate labels"),
        "dns_record": ("dns_record", "name type content ttl:i"),
        "nameservers": ("nameservers", "domain api_access:b nameservers:ns"),
        "url_forwarding": ("url_forwarding", "domain api_access:b forwards"),
        "email_forwarding": ("email_forwarding", "domain api_access:b forwards limits dns_configured:b:dnsConfigured"),
        "glue": ("glue", "domain api_access:b glue hosts"),
        "dnssec": ("dnssec", "domain api_access:b records"),
        "ssl_bundle": ("ssl_bundle", "domain api_access:b certificate_chain:certificatechain public_key:publickey"),
    },
    "grafana": {
        "alert_state": ("grafana_states", "uid name group folder_uid state health last_evaluation:lastEvaluation airport"),
        "alert_history": ("grafana_history", "uid timestamp_ms:i previous_state:previous current_state:current airport"),
        "alert_rule": ("grafana_rules", "uid title condition airport"),
        "folder": ("grafana_folders", "uid title parent_uid:parentUid grafana_id:i:id airport"),
        "silence": ("grafana_silences", "id status comment created_by starts_at ends_at matchers airport"),
        "annotation": ("grafana_annotations", "id text dashboard_uid time:i tags airport"),
        "dashboard": ("grafana_dashboards", "uid title folder_uid folder_title url airport"),
        "dashboard_body": ("grafana_dashboard", "uid title folder_uid version:i airport"),
        "alert_instance": ("grafana_alerts", "fingerprint status starts_at ends_at airport"),
    },
    "proxmox": {
        "node_status": ("node_status", "cpu:n uptime:i memory_used:i:memory.used memory_total:i:memory.total swap_used:i:swap.used swap_total:i:swap.total"),
        "task": ("tasks", "node type status start_time:i:starttime end_time:i:endtime upid"),
        "cluster_member": ("cluster_status", "name type online:i"),
        "virtual_machine": ("qemu", "vmid:i name status cpu:n mem:i maxmem:i"),
        "container": ("lxc", "vmid:i name status cpu:n mem:i maxmem:i"),
        "storage": ("storage", "storage type used:i total:i avail:i"),
    },
    "quickbooks": _quickbooks_projections(),
    "render": {
        "service": ("service", "id name type suspended region:serviceDetails.region url:serviceDetails.url"),
        "deploy": ("deploy", "id status created_at:createdAt finished_at:finishedAt commit:commit.id"),
    },
    "square": {
        "location": ("locations", "id name status type timezone currency country merchant_id"),
        "customer": ("customers", "id given_name family_name company_name created_at updated_at"),
        "bank_account": ("bank_accounts", "id bank_name account_type currency country status creditable:b debitable:b"),
        "payment": ("payments", "id status location_id created_at amount_minor:i:amount_money.amount currency:amount_money.currency"),
        "order": ("orders", "id state location_id created_at total_minor:i:total_money.amount currency:total_money.currency"),
        "subscription": ("subscriptions", "id status location_id start_date:d"),
        "payout": ("payouts", "id status location_id arrival_date:d amount_minor:i:amount_money.amount currency:amount_money.currency"),
    },
    "unifi_home": {
        "site": ("site", "id name"),
        "device": ("device", "id name model state"),
        "client": ("client", "id name is_wired:b is_guest:b"),
        "device_detail": ("device_detail", "id name model state firmware_version:firmwareVersion"),
        "device_statistics": ("device_statistics", "uptime_seconds:i:uptimeSec cpu_utilization:n:cpuUtilizationPct memory_utilization:n:memoryUtilizationPct"),
        "site_status": ("stat_sites", "id:_id name description:desc"),
        "site_health": ("stat_health", "subsystem status gateways:i:num_gw access_points:i:num_ap users:i:num_user guests:i:num_guest"),
        "system_info": ("stat_sysinfo", "hostname version uptime:i"),
        "network": ("rest_networkconf", "id:_id name purpose enabled:b vlan:i"),
        "wireless_network": ("rest_wlanconf", "id:_id name enabled:b"),
        "port_profile": ("list_portconf", "id:_id name"),
        "device_basic": ("stat_device-basic", "id:mac name model state type"),
        "known_client": ("stat_alluser", "id:_id name hostname first_seen:i last_seen:i"),
        "guest": ("stat_guest", "id:_id name hostname start:i end:i"),
        "user": ("list_user", "id:_id name hostname"),
        "authorization": ("stat_authorization", "id:_id start:i end:i"),
        "event": ("stat_event", "id:_id key message:msg time:i"),
        "alarm": ("list_alarm", "id:_id key message:msg time:i archived:b"),
        "alarm_count": ("cnt_alarm", "count:i"),
        "intrusion_event": ("stat_ips_event", "id:_id key time:i"),
        "rogue_access_point": ("stat_rogueap", "ssid:essid channel:i"),
        "known_rogue_access_point": ("rest_rogueknown", "id:_id ssid"),
        "current_channel": ("stat_current-channel", "code name"),
        "country_code": ("stat_ccode", "code name"),
        "traffic_category": ("stat_dpi", "category:cat application:app tx_bytes:n rx_bytes:n"),
        "site_traffic_category": ("stat_sitedpi", "category:cat application:app tx_bytes:n rx_bytes:n"),
        "dashboard_status": ("stat_dashboard", "time:i"),
        "speed_test": ("stat_report_archive.speedtest", "time:i download:n:xput_download upload:n:xput_upload latency:n"),
        "firewall_rule": ("rest_firewallrule", "id:_id name enabled:b action"),
        "firewall_group": ("rest_firewallgroup", "id:_id name type:group_type"),
        "route": ("rest_routing", "id:_id name enabled:b type"),
        "port_forward": ("rest_portforward", "id:_id name enabled:b"),
        "port_forward_list": ("list_portforward", "id:_id name enabled:b"),
        "port_forward_status": ("stat_portforward", "id:_id name enabled:b"),
        "dynamic_dns": ("rest_dynamicdns", "id:_id service"),
        "tag": ("rest_tag", "id:_id name"),
        "user_group_list": ("list_usergroup", "id:_id name"),
        "wireless_group": ("list_wlangroup", "id:_id name"),
        "user_group": ("rest_usergroup", "id:_id name"),
        "voucher": ("stat_voucher", "id:_id status duration:i"),
        "payment": ("stat_payment", "id:_id status amount:n currency"),
        "firmware_update": ("stat_fwupdate_latest-version", "latest download_link has_upgradable_controller:b"),
        "radius_user": ("rest_account", "id:_id name vlan:i"),
        "hotspot_operator": ("rest_hotspotop", "id:_id name"),
        "radius_profile": ("rest_radiusprofile", "id:_id name"),
        "site_setting": ("get_setting", "key"),
        "signed_in_account": ("self", "id:admin_id name email"),
        **{
            f"{period}_{entity}_report": (
                f"stat_report_{dataset_period}.{suffix}",
                _UNIFI_REPORT_SERIES,
            )
            for period, dataset_period in (("five_minute", "5minutes"), ("hourly", "hourly"), ("daily", "daily"), ("monthly", "monthly"))
            for entity, suffix in (("site", "site"), ("access_point", "ap"), ("client", "user"), ("gateway", "gw"))
        },
    },
}


PROJECTIONS["plaid_demo"] = PROJECTIONS["plaid"]
PROJECTIONS["quickbooks_demo"] = PROJECTIONS["quickbooks"]


DERIVED_PROJECTIONS = {
    key: {_QBO_PROFIT_ENTITY: _QBO_PROFIT_LINE}
    for key in _QUICKBOOKS_KEYS
}


def _surfaces():
    """Composer bindings: collector datasets that have a projection and are not excluded."""
    from apps.commondata.services import collector_datasets

    from .exposure import EXCLUSIONS

    catalog = collector_datasets()
    surfaces = {}
    for key, entities in PROJECTIONS.items():
        staged = catalog[key]
        surface = {}
        for entity, (dataset, spec) in entities.items():
            if dataset not in staged or (key, dataset) in EXCLUSIONS:
                continue
            surface[entity] = (dataset, spec)
        surfaces[key] = surface
    return surfaces


SURFACES = _surfaces()


def _catalog_surfaces():
    """Collector surfaces plus derived read-time entities for schema, Ossie, and reads."""
    surfaces = {key: dict(entries) for key, entries in SURFACES.items()}
    for key, derived in DERIVED_PROJECTIONS.items():
        surfaces.setdefault(key, {}).update(
            {entity: (entity, entry.fields) for entity, entry in derived.items()}
        )
    return surfaces


CATALOG_SURFACES = _catalog_surfaces()
DOMAINS = {"analytics": "sales_marketing", "meta": "sales_marketing", "plaid": "finance", "plaid_demo": "finance", "quickbooks": "finance", "quickbooks_demo": "finance", "square": "finance"}
SCHEMA_NOTES = {
    "github": (
        "For how many PRs are currently open, query open_count and display its staged number. "
        "For the collector's recent merge count, query merges and display its staged count. "
        "Filter source_record by the repository slug (the name without the owner) for either count. "
        "In a StatTile or Kpi, use sum on the numeric field, never count the rows. "
        "Use pull for individual PR details. It includes retained historical PRs and cannot answer either count.",
        "gate names a required check. Per-pull conclusions are not projected.",
    ),
    "porkbun": (
        "Each dns_access row identifies a zone whose DNS API access was disabled when collected.",
        "Labels, nameserver sets, forwards, glue, and DNSSEC records are JSON text when present.",
        "On per-domain reads, api_access=false means Porkbun refused the read because API access was disabled.",
    ),
    "grafana": (
        "Use alert_state for the latest alert rule states and alert_history for their recorded transitions.",
        "In alert_history, timestamp_ms is the transition time in milliseconds since the Unix epoch.",
        "airport is the folder title, or an explicit airport label when the payload carried one.",
        "folder, silence, annotation, dashboard, and alert_instance are everything the token can list. "
        "A project allow-list is not applied at staging.",
    ),
    "proxmox": (
        "In node_status, source_record is the node name, uptime is in seconds, and memory and swap amounts are in bytes.",
        "Task rows cover active and archived workers of any type. Their start_time and end_time are seconds since the Unix epoch.",
    ),
    "render": (
        "service includes preview services. deploy is every deploy the API returns for that service, including older deploys.",
    ),
    "unifi_home": (
        "Site health rows are per subsystem and carry status and available device and client counts. "
        "Device rows are the inventory with normalized connection state. Alarm rows are individual "
        "alarms with a key, message, timestamp, and archived flag where supplied.",
        "Dataset availability varies by controller and API. Device detail and device statistics are "
        "from the integration API. Site health, alarms, and reports are from the classic API.",
        "A client row carries is_wired and is_guest. A device_basic id is the device MAC, and its state "
        "uses the same online and offline words as device. A signed-in account id is admin_id. "
        "A rogue access point ssid is the payload essid.",
        "current_channel is the site country's allowed-channel table (code and name). The channels_* "
        "lists stay on the payload. dashboard_status carries the sample time. firmware_update is the "
        "controller update check: latest version, download link, and whether the controller can be upgraded.",
        "Access-point, gateway, site, and client report rows carry the byte series: time, bytes, "
        "tx_bytes, and rx_bytes. Traffic category rows (stat_dpi and stat_sitedpi) carry category, "
        "application, tx_bytes, and rx_bytes from the typed by_app read.",
    ),
    "quickbooks": (
        "invoice, payment, and account keep their bookkeeping fields. "
        "ExchangeRate rows have no Id and are exposed by source currency, target currency, as-of date, and rate. "
        "Every other Intuit object type is staged with id and updated.",
    ),
    "homeassistant": (
        "Device-related readings are represented by state rows, one per Home Assistant entity. "
        "Use state for a device overview with entity_id, name (friendly name), and state (current value). "
        "A physical device can expose multiple entities, and the Home Assistant device registry is not staged.",
        "Use history for entity state observations and logbook for activity entries. "
        "Both query the previous 24 hours on each poll. The event dataset lists event types and listener counts. "
        "Calendar events cover the next 24 hours.",
    ),
    "analytics": (
        "host_name is one hostname for the property over the available reporting history.",
    ),
    "plaid": (
        "balance is the real-time balance from /accounts/balance/get. account keeps the cached balance from /accounts/get.",
        "For net cash position, sum balance.signed_balance where it is not null, within each currency. "
        "Use one Net cash position KPI. Depository and investment retain balances.current. "
        "Credit and loan reverse its sign. Missing current balances and other account types are excluded.",
        "removed_transaction is a transaction id Plaid reported in the transactions/sync removed set.",
        "A transaction is staged for every account the sync returns, including an account_id that /accounts/get did not list.",
        "liability is one credit, mortgage, student, closed-end loan, or line-of-credit object as Plaid returned it. "
        "minimum_payment_amount, last statement fields, and interest_rate_percentage are the credit, student, and line-of-credit fields. "
        "next_monthly_payment is the mortgage's next payment. interest_rate is the mortgage, closed-end loan, or line-of-credit percentage. "
        "liability_apr is one APR object from a credit card or line of credit. Its source_record is the liability record key, a colon, and the APR's index.",
    ),
}
SCHEMA_NOTES["plaid_demo"] = SCHEMA_NOTES["plaid"]
SCHEMA_NOTES["quickbooks"] += (
    "For net profit on staged documents, sum profit_line.signed_amount where it is not null in one Net profit KPI. "
    "Invoice, sales receipt, customer credit and refund lines resolve their item's income account. "
    "Bill, purchase, vendor credit and journal lines resolve their direct account. "
    "Income and Other Income are positive. Expense, Cost of Goods Sold and Other Expense are negative. "
    "Other or unresolved accounts have no signed amount. Credits and refunds reverse the document sign. "
    "Journal debits reduce income and increase expense, while credits do the reverse. "
    "Payments and bill payments settle balances and contribute nothing. "
    "Filter by transaction date for a period and keep amounts in their transaction currencies.",
)
SCHEMA_NOTES["quickbooks_demo"] = SCHEMA_NOTES["quickbooks"]

TYPES = {"i": "integer", "n": "decimal", "b": "boolean", "s": "string", "d": "date"}


_AGING_ORIGIN = Origin(
    OriginKind.DERIVED,
    "Days from DueDate to the current UTC date: Current when not overdue, then 1–30, 31–60, "
    "61–90, or 91+. Empty when Balance is missing or nonpositive, or DueDate is missing or invalid.",
)
_UNIFI_ID_ORIGIN = Origin(OriginKind.FALLBACK, "id → _id (first truthy value)")
_UNIFI_STATE_ORIGIN = Origin(
    OriginKind.DERIVED, "Trim and lowercase state. Map 0 to offline and 1 to online.",
)
_SOURCE_RECORD_ORIGIN = Origin(OriginKind.BOOKKEEPING, "Staged record identifier.")
_PORKBUN_JSON = Origin(OriginKind.DERIVED, "Serialize arrays and objects as JSON text with sorted keys.")
_GRAFANA_ORIGINS = {
    "alert_state": {
        **{
            field: Origin(OriginKind.RENAMED, f"data.groups[].rules[].{path} in a rules envelope; {path} otherwise")
            for field, path in (
                ("uid", "uid"), ("name", "name"), ("state", "state"),
                ("health", "health"), ("last_evaluation", "lastEvaluation"),
            )
        },
        "group": Origin(OriginKind.FALLBACK, "In a Prometheus rules envelope, data.groups[].name; otherwise group."),
        "folder_uid": Origin(
            OriginKind.FALLBACK, "In a Prometheus rules envelope, rule.folderUid → group.folderUid; otherwise folder_uid.",
        ),
        "airport": Origin(
            OriginKind.FALLBACK, "In a rules envelope, stored airport → labels.airport → labels.airport_name "
            "→ labels.site → last segment of group.file. Otherwise use the stored airport.",
        ),
    },
    "alert_rule": {
        **{
            field: Origin(OriginKind.RENAMED, f"<folder>[].rules[].grafana_alert.{field} in ruler data; [].{field} in provisioning data")
            for field in ("uid", "title", "condition")
        },
        "airport": Origin(
            OriginKind.FALLBACK, "For legacy ruler rules, stored airport → merged labels.airport → "
            "labels.airport_name → labels.site → folder key → alert title. Provisioning rows use stored airport.",
        ),
    },
    "alert_history": {
        "uid": Origin(OriginKind.FALLBACK, "For history frames, the staged record identifier before its last colon; otherwise uid."),
        "timestamp_ms": Origin(OriginKind.FALLBACK, "For history frames, data.values[0][]; otherwise timestamp_ms."),
        "previous_state": Origin(OriginKind.RENAMED, "data.values[1][].previous in a history frame; previous otherwise"),
        "current_state": Origin(OriginKind.RENAMED, "data.values[1][].current in a history frame; current otherwise"),
        "airport": Origin(
            OriginKind.FALLBACK, "Stored airport → legacy grafana_rules lookup by UID for history frames → empty string.",
        ),
    },
}


def _derived_origins(entry):
    # Describe the same lookup steps the resolver runs. Intermediate outputs
    # appear in the chain even when the final projection does not expose them.
    origins = dict(entry.origins)
    chains = dict.fromkeys(steps for steps, _ in entry.documents.values())
    for output in dict.fromkeys(output for chain in chains for output, _ in chain):
        details = []
        for chain in chains:
            prefix = []
            for name, lookup in chain:
                prefix.append(f"{lookup.dataset}.{lookup.take} (match {lookup.dataset}.{lookup.target} to {lookup.source})")
                if name == output:
                    details.append(" → ".join(prefix))
                    break
        origins[output] = Origin(OriginKind.LOOKUP, " or ".join(details))
    return origins


def _field_origins(key, entity):
    if key in _PLAID_KEYS and entity == "balance":
        return {"signed_balance": Origin(
            OriginKind.DERIVED,
            "Keep balances.current for depository and investment accounts and negate it for credit "
            "and loan accounts. Empty for other account types or missing or invalid current balances.",
        )}
    if entity in DERIVED_PROJECTIONS.get(key, {}):
        return _derived_origins(DERIVED_PROJECTIONS[key][entity])
    if key in _QUICKBOOKS_KEYS:
        if entity in {"invoice", "bill"}:
            return {"aging_bucket": _AGING_ORIGIN}
        if entity == "recurringtransaction":
            return {
                name: Origin(
                    OriginKind.FALLBACK,
                    f"Top-level {path} when Id is present → {path} inside the single Id-bearing child "
                    f"→ top-level {path} if the wrapper cannot be resolved.",
                )
                for name, path in (("id", "Id"), ("updated", "MetaData.LastUpdatedTime"))
            }
    if key == "unifi_home":
        origins = {}
        if entity in {"site", "device", "device_detail", "client"}:
            origins["id"] = _UNIFI_ID_ORIGIN
        if entity in {"device", "device_detail", "device_basic"}:
            origins["state"] = _UNIFI_STATE_ORIGIN
        return origins
    if key == "grafana":
        return _GRAFANA_ORIGINS.get(entity, {})
    if key == "porkbun":
        return dict.fromkeys({
            "domain": ("labels",),
            "nameservers": ("nameservers",),
            "url_forwarding": ("forwards",),
            "email_forwarding": ("forwards", "limits"),
            "glue": ("glue", "hosts"),
            "dnssec": ("records",),
        }.get(entity, ()), _PORKBUN_JSON)
    return {}


def _projection_fields(key, entity, spec, wiki):
    origins = _field_origins(key, entity)
    source_record = integrations.Field(
        "source_record", "string", "Collector record identifier.",
        origin=origins.get("source_record", _SOURCE_RECORD_ORIGIN),
    )
    fields = [source_record]
    for field, _ in _fields(spec):
        if entity in DERIVED_PROJECTIONS.get(key, {}):
            # A field on a synthesized row must identify the way it was built.
            origin = origins[field.name]
        else:
            origin = origins.get(field.name, field.origin)
        fields.append(replace(field, origin=origin))
    if wiki is None:
        return tuple(fields)

    page = wiki / f"{entity}.md"
    names = [field.name for field in fields]
    if not page.is_file():
        raise wiki_pack.OssieError([f"{key}.{entity}.{name}: missing pack page {page.name}" for name in names])
    try:
        _, terms, _ = wiki_pack.parse_dataset(page.read_text(), entity, names)
    except wiki_pack.OssieError as exc:
        raise wiki_pack.OssieError([f"{key}: {problem}" for problem in exc.problems]) from exc
    return tuple(replace(field, description=terms[field.name].description) for field in fields)

def _fields(spec):
    for item in spec.split():
        parts = item.split(":")
        name = parts[0]
        kind = parts[1] if len(parts) == 3 or (len(parts) == 2 and parts[1] in TYPES) else "s"
        path = parts[-1] if len(parts) == 3 or (len(parts) == 2 and parts[1] not in TYPES) else name
        origin = Origin(OriginKind.RENAMED, path) if path != name else None
        yield integrations.Field(name, TYPES[kind], name.replace("_", " ").capitalize(), origin=origin), path


def _path_value(payload, path, *, projected=False):
    for part in (path,) if projected else path.split("."):
        payload = payload.get(part) if isinstance(payload, dict) else None
    return payload


def _value(payload, path, kind, *, projected=False):
    payload = _path_value(payload, path, projected=projected)
    if kind == "string":
        return str(payload) if type(payload) in (str, int, float) else None
    if kind == "date":
        if not isinstance(payload, str):
            return None
        try:
            # GA4 stages dates in compact YYYYMMDD form.
            return date.fromisoformat(payload).isoformat()
        except ValueError:
            try:
                return datetime.fromisoformat(payload).date().isoformat()
            except ValueError:
                return None
    if kind == "boolean":
        return payload if type(payload) is bool else None
    if type(payload) not in (str, int, float):
        return None
    try:
        number = int(payload) if kind == "integer" else float(payload)
        return number if isfinite(number) else None
    except (ValueError, OverflowError):
        return None


def _readable(key, scope):
    return key in scope.integration_keys and "moab_ro" in connections


def _aging_bucket(payload, today):
    balance = _value(payload, "Balance", "decimal")
    due_date = _value(payload, "DueDate", "date")
    if balance is None or balance <= 0 or due_date is None:
        return None
    days_past_due = (today - date.fromisoformat(due_date)).days
    if days_past_due <= 0:
        return "Current"
    for upper, label in ((30, "1–30"), (60, "31–60"), (90, "61–90")):
        if days_past_due <= upper:
            return label
    return "91+"


class ReferenceResolver:
    """Resolve catalog lookups using current records visible to this integration read."""

    def __init__(self, integration, scope):
        self.integration = integration
        self.scope = scope
        self.indexes = {}

    def resolve(self, payload, lookups):
        row = dict(payload)
        for output, lookup in lookups:
            reference = _value(row, lookup.source, "string")
            row[output] = self._index(lookup).get(reference) if reference else None
        return row

    def _index(self, lookup):
        key = lookup.dataset, lookup.target, lookup.take
        if key not in self.indexes:
            values = {}
            records = _stored(self.integration, lookup.dataset, self.scope, [lookup.target, lookup.take])
            for _, _, _, payload in records:
                identity = _value(payload, lookup.target, "string", projected=True)
                if identity:
                    value = _path_value(payload, lookup.take, projected=True)
                    # A conflicting identity is ambiguous, so leave it unresolved.
                    if type(value) not in (str, int, float, bool):
                        value = None
                    previous = values.get(identity, value)
                    values[identity] = value if type(previous) is type(value) and previous == value else None
            self.indexes[key] = values
        return self.indexes[key]


_QBO_ACCOUNT_SIGNS = {
    "Income": 1, "Other Income": 1,
    "Expense": -1, "Cost of Goods Sold": -1, "Other Expense": -1,
}


def _qbo_signed_amount(row, posting_type, journal, direction):
    sign = _QBO_ACCOUNT_SIGNS.get(row["account_type"])
    amount = row["amount"]
    if sign is None or amount is None or (journal and posting_type not in {"Debit", "Credit"}):
        return None
    if journal and posting_type != ("Credit" if sign > 0 else "Debit"):
        sign = -sign
    return amount * sign * direction


def _qbo_profit_rows(record, dataset, payload, resolver, documents):
    lines = payload.get("Line") if isinstance(payload, dict) else None
    if not isinstance(lines, list):
        return
    lookups, direction = documents[dataset]
    memo = _value(payload, "PrivateNote", "string") or ""
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            continue
        detail_type = line.get("DetailType")
        detail = line.get(detail_type) if isinstance(detail_type, str) else None
        row = resolver.resolve({
            "source_record": f"{record}:{index}",
            "document": dataset,
            "date": payload.get("TxnDate"),
            "currency": payload.get("CurrencyRef.value"),
            "description": _value(line, "Description", "string") or memo,
            "amount": _value(line, "Amount", "decimal"),
            "item_id": _value(detail, "ItemRef.value", "string"),
            "account_id": _value(detail, "AccountRef.value", "string"),
        }, lookups)
        row["signed_amount"] = _qbo_signed_amount(
            row, _value(detail, "PostingType", "string"), dataset == "journalentry", direction,
        )
        yield row


def project_records(key, entity, records, *, now=None):
    """Rows for a live poll, in the same shape a staged read projects.

    The payload is the source record, so paths are dotted. A dataset other than
    this entity's, a row that did not settle, or a payload that is not an object
    is left out. Profit is not one of these records.
    """
    surface = CATALOG_SURFACES.get(key, {})
    if entity not in surface or entity == _QBO_PROFIT_ENTITY:
        return []
    dataset, spec = surface[entity]
    fields = tuple(_fields(spec))
    now = now or utcnow()
    rows = []
    for record in records:
        if record.dataset != dataset or record.state != "settled" or record.empty:
            continue
        payload = record.payload
        if not isinstance(payload, dict):
            continue
        for row in _payload_rows(key, dataset, record.source_record, payload, now):
            rows.append({"source_record": record.source_record, **{
                field.name: _value(row, path, field.type, projected=False) for field, path in fields
            }})
    return rows


def _payload_rows(key, dataset, record, payload, now, rule_airports=None, *, projected=False):
    if key in _PLAID_KEYS and dataset == "balance":
        current = _value(payload, "balances.current", "decimal", projected=projected)
        sign = _PLAID_BALANCE_SIGNS.get(_value(payload, "type", "string"))
        return ({**payload, "signed_balance": current * sign if current is not None and sign else None},)
    if key in _QUICKBOOKS_KEYS and dataset == "recurringtransaction":
        return (shared.quickbooks_record_payload(key, payload),)
    if key in _QUICKBOOKS_KEYS and dataset in {"invoice", "bill"} and isinstance(payload, dict):
        return ({**payload, "aging_bucket": _aging_bucket(payload, now.date())},)
    if key == "porkbun" and dataset not in {"dns_record", "dns_access"} and isinstance(payload, dict):
        return ({
            field: json.dumps(value, sort_keys=True) if isinstance(value, (list, dict)) else value
            for field, value in payload.items()
        },)
    if key == "unifi_home" and dataset in {"site", "device", "device_detail", "client", "stat_device-basic"} and isinstance(payload, dict):
        # Classic and integration API records use different identifiers.
        row = dict(payload)
        if dataset != "stat_device-basic":
            row["id"] = payload.get("id") or payload.get("_id")
        if dataset in {"device", "device_detail", "stat_device-basic"}:
            state = _value(payload, "state", "string")
            if state is not None:
                state = state.strip().lower()
                row["state"] = {"0": "offline", "1": "online"}.get(state, state)
        return (row,)
    if key == "grafana" and dataset == "grafana_states":
        expanded = _grafana_state_rows(payload)
        if expanded is not None:
            return expanded
    if key == "grafana" and dataset == "grafana_history":
        expanded = _grafana_history_rows(record, payload, rule_airports)
        if expanded is not None:
            return expanded
    if dataset != "grafana_rules":
        return (payload,)
    if isinstance(payload, list):
        return payload  # Grafana provisioning API.
    return _grafana_rule_rows(payload)


def _grafana_rule_rows(payload):
    """Ruler rules. The folder key is the airport when the stored alert has none."""
    rows = []
    for folder_key, groups in payload.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for rule in group.get("rules") or ():
                alert = rule.get("grafana_alert") if isinstance(rule, dict) else None
                if not isinstance(alert, dict):
                    continue
                rows.append(_with_legacy_airport(
                    alert, _rule_labels(alert, rule), folder_key, alert.get("title"),
                ))
    return rows


def _grafana_state_rows(payload):
    """Rows of one Prometheus rules envelope, or None when this is not that envelope."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict) or "groups" not in data:
        return None
    groups = data.get("groups")
    if not isinstance(groups, list):
        return None
    rows = []
    for group in groups:
        rules = group.get("rules") if isinstance(group, dict) else None
        title = _state_folder_title(group)
        for rule in rules if isinstance(rules, list) else ():
            if isinstance(rule, dict):
                row = {
                    **rule, "group": group.get("name"),
                    "folder_uid": rule.get("folderUid") or group.get("folderUid"),
                }
                rows.append(_with_legacy_airport(row, _labeled_source(row), title, ""))
    return rows


def _grafana_history_rows(record, payload, rule_airports=None):
    """One row per transition in a history frame, or None when this is not that frame."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict) or "values" not in data:
        return None
    columns = data.get("values")
    if not isinstance(columns, list) or len(columns) < 2:
        return []
    timestamps, transitions = columns[:2]
    if not isinstance(timestamps, list) or not isinstance(transitions, list):
        return []
    uid = record.rsplit(":", 1)[0]
    airport = _history_airport(payload, uid, rule_airports)
    return [
        {
            "uid": uid, "timestamp_ms": timestamp,
            "previous": transition.get("previous"), "current": transition.get("current"),
            "airport": airport,
        }
        for timestamp, transition in zip(timestamps, transitions)
        if type(timestamp) in (int, float) and isinstance(transition, dict)
    ]


_AIRPORT_LABELS = ("airport", "airport_name", "site")


def _plain(value):
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _labeled_airport(labels):
    if not isinstance(labels, dict):
        return ""
    for key in _AIRPORT_LABELS:
        found = _plain(labels.get(key))
        if found:
            return found
    return ""


def _rule_labels(alert, rule):
    """Alert labels win. A label stored only on the ruler rule still names the airport."""
    outer = rule.get("labels") if isinstance(rule.get("labels"), dict) else {}
    inner = alert.get("labels") if isinstance(alert.get("labels"), dict) else {}
    return {**outer, **inner}


def _labeled_source(row):
    labels = row.get("labels")
    return labels if isinstance(labels, dict) else {}


def _state_folder_title(group):
    """Prometheus ``file`` is the Grafana folder title. A path keeps its last segment."""
    if not isinstance(group, dict):
        return ""
    file = _plain(group.get("file"))
    if not file:
        return ""
    if "/" in file:
        return file.rsplit("/", 1)[-1].strip()
    return file


def _airport_unset(row):
    """A missing field is legacy. An empty string is the collector's own answer."""
    return "airport" not in row or row.get("airport") is None


def _with_legacy_airport(row, labels, folder_title, rule_name):
    """Keep a stored airport. Otherwise the same order the collector uses: label, folder, rule name."""
    if not _airport_unset(row):
        return row
    airport = _labeled_airport(labels) or _plain(folder_title) or _plain(rule_name)
    if not airport:
        return row
    return {**row, "airport": airport}


def _history_airport(payload, uid, rule_airports):
    if not _airport_unset(payload):
        return payload.get("airport") if isinstance(payload.get("airport"), str) else ""
    if rule_airports:
        found = rule_airports.get(uid)
        if found:
            return found
    return ""


def _history_needs_rule_airport(key, dataset, records):
    if key != "grafana" or dataset != "grafana_history":
        return False
    for _, _, _, payload in records:
        if not isinstance(payload, dict):
            continue
        data = payload.get("data")
        if isinstance(data, dict) and "values" in data and _airport_unset(payload):
            return True
    return False


def _legacy_rule_airports(scope):
    """UID to airport for ruler facts that never had the field written onto them."""
    airports = {}
    for _, _, _, payload in _stored("grafana", "grafana_rules", scope):
        if not isinstance(payload, dict):
            continue
        for row in _grafana_rule_rows(payload):
            uid = row.get("uid") if isinstance(row, dict) else None
            airport = _plain(row.get("airport")) if isinstance(row, dict) else ""
            if isinstance(uid, str) and uid and airport and uid not in airports:
                airports[uid] = airport
    return airports


def _legacy_unifi_filter(key, dataset):
    """Exclude the bare-GET object shape for the affected UniFi datasets."""
    if key != "unifi_home" or dataset not in _UNIFI_TYPED_DETAIL:
        return {}
    identity_keys = () if dataset in {"stat_dpi", "stat_sitedpi"} else ("o", "oid", "site")
    return {"exclude_objects_with_only": identity_keys}


def _stored(key, dataset, scope, fields=None):
    """Latest rows on the integration's domain, then on any other domain this viewer can read."""
    primary = DOMAINS.get(key, "operations")
    return shared.moab_staged_facts(
        integration=key, dataset=dataset, domain=primary, grants=scope.fact_grants, fields=fields,
    )


def _read(key, entity, scope, query_spec=None):
    name = integration_names([key])[key] if key in scope.integration_keys else INTEGRATION_NAMES.get(key, key)
    surface = CATALOG_SURFACES.get(key, {})
    dataset = surface[entity][0] if entity in surface else entity
    if not _readable(key, scope) or entity not in surface:
        return integrations.EntityRead([], unavailable(key, dataset, f"{name} is not available."))
    try:
        return _project(key, entity, scope, name, dataset, query_spec)
    except Exception as exc:
        logger.exception("staged read failed for %s.%s", key, dataset)
        read = integrations.EntityRead([], unavailable(
            key, dataset, f"{name} could not be read ({type(exc).__name__}).",
        ))
        if isinstance(exc, QueryBudgetExceeded):
            exc.degraded = True
        return read


def _project(key, entity, scope, name, dataset, query_spec=None):
    _, spec = CATALOG_SURFACES[key][entity]
    fields = tuple(_fields(spec))
    if query_spec is not None:
        needed = set(query_spec.select) | {c.field for c in query_spec.where} | {f for f, _ in query_spec.order_by}
        fields = tuple((field, path) for field, path in fields if field.name in needed)
    if key in _QUICKBOOKS_KEYS and entity == _QBO_PROFIT_ENTITY:
        return _project_qbo_profit(key, scope, name, fields)
    paths = {path for _, path in fields}
    if key in _PLAID_KEYS and "signed_balance" in paths:
        paths.remove("signed_balance")
        paths.update(("type", "balances.current"))
    if key in _QUICKBOOKS_KEYS and "aging_bucket" in paths:
        paths.remove("aging_bucket")
        paths.update(("DueDate", "Balance"))
    if key == "unifi_home" and dataset in {"site", "device", "device_detail", "client"} and "id" in paths:
        paths.add("_id")
    # Legacy Grafana envelopes expand a fact into multiple logical rows.
    expands = key == "grafana" and dataset in {"grafana_states", "grafana_history", "grafana_rules"}
    local_query = query_spec is not None and bool(query_spec.where or query_spec.order_by or expands)
    limit = None
    if query_spec is not None and query_spec.limit is not None:
        limit = MAX_LIMIT if local_query else query_spec.limit
    # The recurring transaction wrapper key varies with the transaction type.
    unwraps = key in _QUICKBOOKS_KEYS and dataset == "recurringtransaction"
    projected = None if expands or unwraps else sorted(paths)
    legacy_filter = _legacy_unifi_filter(key, dataset)
    if query_spec is None and not legacy_filter:
        records = _stored(key, dataset, scope, projected)
        total = None
        staged = max((staged for _, _, staged, _ in records), default=None)
    else:
        page = partial(
            shared.moab_staged_page, integration=key, dataset=dataset,
            domain=DOMAINS.get(key, "operations"), grants=scope.fact_grants,
            fields=projected, **legacy_filter,
        )
        records, total, staged = page(limit=limit)
        if local_query and total > len(records):
            # Only extend a completed bounded read, using its count as the next
            # limit. Both statements use the same deadline on Analytics asks.
            records, total, staged = page(limit=total)
            if total > len(records):
                return integrations.EntityRead([], unavailable(
                    key, dataset, f"{name} changed while it was being read. Try again shortly.",
                ))

    if not records and legacy_filter:
        # Current facts remain, but none of them are typed detail. That is a
        # zero, not a grant miss: empty_read would say the rows cannot be seen.
        _, leftover_total, leftover_staged = shared.moab_staged_page(
            integration=key, dataset=dataset, domain=DOMAINS.get(key, "operations"),
            grants=scope.fact_grants, limit=1,
        )
        if leftover_total and leftover_staged is not None:
            return _settled_read(key, dataset, [], leftover_staged, utcnow(), 0 if limit is not None else None)
    if not records:
        return empty_read(key, dataset, name)
    now = utcnow()
    rule_airports = _legacy_rule_airports(scope) if _history_needs_rule_airport(key, dataset, records) else None
    rows = [
        {"source_record": record, **{
            field.name: _value(row, path, field.type, projected=projected is not None) for field, path in fields
        }}
        for record, _, _, payload in records
        for row in _payload_rows(key, dataset, record, payload, now, rule_airports, projected=projected is not None)
    ]
    if local_query:
        return _settled_read(key, dataset, rows, staged, now, None)
    if limit is not None:
        rows = [{field: row[field] for field in query_spec.select} for row in rows]
    return _settled_read(key, dataset, rows, staged, now, total if limit is not None else None)


def _project_qbo_profit(key, scope, name, fields):
    entry = DERIVED_PROJECTIONS[key][_QBO_PROFIT_ENTITY]
    load = partial(_stored, key, scope=scope)
    resolver = ReferenceResolver(key, scope)
    rows = []
    staged = None
    for document in entry.documents:
        for record, _, observed_stage, payload in load(
            document, fields=["Line", "TxnDate", "CurrencyRef.value", "PrivateNote"],
        ):
            staged = observed_stage if staged is None else max(staged, observed_stage)
            for row in _qbo_profit_rows(record, document, payload, resolver, entry.documents):
                rows.append({"source_record": row["source_record"], **{
                    field.name: _value(row, path, field.type, projected=True) for field, path in fields
                }})
    if staged is None:
        return empty_read(key, _QBO_PROFIT_ENTITY, name)
    return _settled_read(key, _QBO_PROFIT_ENTITY, rows, staged, utcnow(), None)


def _settled_read(key, dataset, rows, staged, now, total):
    publication = shared.moab_publication(key)
    return integrations.EntityRead(rows, settled_source(
        key, dataset, outcome="matched" if rows else "zero", observed_at=staged.isoformat(), staged_at=staged.isoformat(),
        age_seconds=max(0, int((now - staged).total_seconds())),
        cadence_seconds=publication["cadence_seconds"],
    ), total)


def _read_query(key, query_spec, scope):
    return _read(key, query_spec.entity, scope, query_spec)


def register():
    for key, surface in CATALOG_SURFACES.items():
        name = INTEGRATION_NAMES[key]
        wiki = wiki_pack.locate_pack(_DEMO_PARENT_PACKS.get(key, key)) / "wiki"
        if not (wiki / "index.md").is_file():
            wiki = None
        entities = []
        for entity, (dataset, spec) in surface.items():
            projected = _projection_fields(key, entity, spec, wiki)
            entities.append(integrations.Entity(
                entity, f"{name} {entity.replace('_', ' ')} records staged by the collector.",
                projected,
                currency_field="currency" if key in {"plaid", "plaid_demo", "quickbooks", "quickbooks_demo"} and
                any(field.name == "currency" for field in projected) else "",
                dataset=dataset,
            ))
        schema = integrations.Schema(entities=tuple(entities), notes=(
            "Reads the latest settled observation of each record. Dataset freshness follows the latest verification.",
            *SCHEMA_NOTES.get(key, ()),
        ))
        integrations.register(integrations.Integration(
            key=key, display_name=name, domain=DOMAINS.get(key, "devops"),
            description=f"Staged {name} data", schema=schema,
            read=partial(_read, key), can_read=partial(_readable, key),
            read_query=partial(_read_query, key),
            net_metric=(
                ("Net cash position", "position", "balance", "signed_balance") if key in _PLAID_KEYS
                else ("Net profit", "profit", "profit_line", "signed_amount") if key in _QUICKBOOKS_KEYS
                else None
            ),
            self_serve=key not in {"plaid_demo", "quickbooks_demo"},
        ))
