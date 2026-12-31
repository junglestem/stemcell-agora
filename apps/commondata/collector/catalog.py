"""Datasets each collector poller declares.

A poller declares ``DATASETS``. The exposure contract reads the datasets ``poll``
passes to ``Record`` and fails when that set and this declaration differ. A name
in either set, and nowhere on the registered schema or the exclusion list, is an
omission.
"""
from functools import cache
import json
from pathlib import Path

from apps.commondata.collector.pollers import REGISTRY
from apps.commondata.collector.window import record_date_refusal, record_in_window


def datasets():
    """``{integration_key: frozenset[dataset]}`` for every registered poller."""
    found = {}
    missing = []
    for key, module in REGISTRY.items():
        declared = getattr(module, "DATASETS", None)
        if not declared:
            missing.append(key)
            continue
        found[key] = frozenset(declared)
    if missing:
        raise RuntimeError("collector pollers without DATASETS: " + ", ".join(missing))
    return found


@cache
def payload_shapes():
    """Raw shapes from the December 31 staged-current inventory for #788."""
    return json.loads(Path(__file__).with_name("payload_shapes.json").read_text())


# Paths are in order of authority. An explicit empty tuple declares a
# current-state dataset governed only by capture age.
# A declared source clock must be available and parseable before staging.
_QBO_TRANSACTIONS = frozenset("""
    estimate changeorder salesorder salesreceipt purchaseorder purchase billpayment
    payment creditmemo statementcharge chargecredit creditcardpaymenttxn reimbursecharge
    journalentry transfer deposit timeactivity taxpayment taxreturn vendorcredit
    vendorprepayment refundreceipt invoice bill inventoryadjustment
""".split())
_QBO_DATES = {
    dataset: ("AsOfDate",) if dataset == "exchangerate"
    else ("TxnDate",) if dataset in _QBO_TRANSACTIONS
    else ("MetaData.LastUpdatedTime",)
    for dataset in REGISTRY["quickbooks"].DATASETS
}
# These QuickBooks payload shapes carry no record clock.
_QBO_DATES.update(preferences=(), taxclassification=())
RECORD_DATES = {
    "quickbooks": _QBO_DATES,
    "quickbooks_demo": _QBO_DATES,
    "square": {
        "customers": ("updated_at", "created_at"),
        "payments": ("created_at",),
        "orders": ("created_at",),
        "subscriptions": ("updated_at", "created_at", "start_date"),
        "payouts": ("created_at",),
    },
    "plaid": {"transaction": ("date",)},
    "plaid_demo": {"transaction": ("date",)},
    "github": {
        "repository": ("updated_at",),
        "pull": ("updated_at",),
        "workflow_job": ("completed_at", "started_at", "created_at"),
        "commit": ("commit.committer.date",),
        "workflow_run": ("created_at",),
        "check_run": ("completed_at", "started_at"),
    },
    "render": {"service": ("updatedAt",), "deploy": ("createdAt",)},
    "proxmox": {"tasks": ("starttime",)},
    "unifi_home": {
        "stat_event": ("time", "datetime"),
        "stat_ips_event": ("timestamp", "time", "datetime"),
        "stat_payment": ("time", "datetime"),
        "stat_report_archive.speedtest": ("time", "timestamp"),
    },
    "homeassistant": {
        "state": ("last_updated",),
        "history": ("last_updated", "last_changed"),
        "logbook": ("when",),
        "calendar_event": ("start.dateTime", "start.date", "start"),
    },
    "analytics": {"daily_traffic": ("dimensions.date",)},
    "meta": {
        "page_insight": ("end_time",),
        "instagram_account_insight": ("end_time",),
        "instagram_media_insight": ("end_time", "media_timestamp"),
        "ads_insight": ("date_start",),
        "ads_conversion": ("date_start",),
    },
    "grafana": {
        "grafana_annotations": ("time",),
        "grafana_silences": ("updated_at", "starts_at"),
        "grafana_alerts": ("starts_at",),
    },
}


def record_date_paths(integration, dataset):
    return RECORD_DATES.get(integration, {}).get(dataset, ())


def admits_record_date(integration, record, threshold):
    return admission_refusal(integration, record, threshold) is None


def admission_refusal(integration, record, threshold):
    paths = RECORD_DATES.get(integration, {}).get(record.dataset)
    if paths == ():
        return None
    payload = _record_date_payload(integration, record.dataset, record.payload, paths)
    return record_date_refusal(payload, paths, threshold, observed=record.observed_at)


def record_date_expired(integration, dataset, payload, threshold):
    """Only an actual declared date can expire a stored observation."""
    paths = record_date_paths(integration, dataset)
    if not paths:
        return False
    payload = _record_date_payload(integration, dataset, payload, paths)
    return not record_in_window(payload, paths, threshold, allow_unknown=True)


def _record_date_payload(integration, dataset, payload, paths):
    if integration in ("quickbooks", "quickbooks_demo") and paths and isinstance(payload, dict):
        if dataset != "exchangerate" and payload.get("Id") in (None, ""):
            child = REGISTRY[integration]._wrapper_child(payload)
            if child is not None:
                # The wrapper identity and source clock belong to the same child.
                _, payload = child
    return payload
