"""Which source can answer a date-bounded query, and the fact when it cannot.

Analytics report datasets and QuickBooks query entities are read live. Every
other dataset keeps a sentence that is true of that source. A demo twin has
no company API. Notes do not claim an API is unable to take a range when the
vendor accepts one and this route simply does not call that form.
"""
from apps.commondata.collector.pollers import REGISTRY

DEMO_KEYS = frozenset({"quickbooks_demo", "plaid_demo"})
_ANALYTICS_LIVE = frozenset({"event", "daily_traffic", "top_page", "traffic_source", "host_name"})
_QBO_CURRENT = frozenset({"companyinfo", "preferences"})

_DEMO = {
    "quickbooks_demo": "QuickBooks demo data is sample data. There is no live company API.",
    "plaid_demo": "Plaid demo data is sample data. There is no live company API.",
}
_SPECIFIC = {
    ("quickbooks", "companyinfo"): (
        "QuickBooks company info is the current company record. It does not accept a date range."
    ),
    ("quickbooks", "preferences"): (
        "QuickBooks preferences are the current company record. They do not accept a date range."
    ),
    ("quickbooks", "profit_line"): (
        "Net profit is calculated from staged documents and is not a date-bounded QuickBooks query."
    ),
}
_NOTES = {
    "godaddy": "GoDaddy returns the current domains and DNS records. It does not accept a date range.",
    "porkbun": "Porkbun returns the current domain and DNS records. It does not accept a date range.",
    "websites": "A website probe reads the site as it answers now. It cannot read the site as of a past date.",
    "render": "Render lists current services and their deploys. It does not accept a date range.",
    "proxmox": (
        "Proxmox node, guest, storage, and cluster reads are the current status and do not accept a date range. "
        "The task list can take a start time; this route does not call that form."
    ),
    "square": (
        "Square locations, customers, bank accounts, and subscriptions are current lists and do not accept a date range. "
        "Payments, payouts, and orders can take a start and end time; this route does not call that form."
    ),
    "plaid": (
        "Plaid accounts, balances, and liabilities are the current record and do not accept a date range. "
        "Transactions can be requested with a start and end date; this route does not call that form."
    ),
    "meta": (
        "Meta profiles are the current page, Instagram account, and ad account. "
        "Insights can take a start and end time; this route does not call that form."
    ),
    "homeassistant": (
        "Home Assistant states, config, and calendars are the current record and do not accept a date range. "
        "History and the logbook can take a start and end time; this route does not call that form."
    ),
    "grafana": (
        "Grafana folders, dashboards, alert rules, and silences are the current record. "
        "Annotations and alert history can take a time range; this route does not call that form."
    ),
    "github": (
        "GitHub's repository, branch, pull, workflow, and check pages do not take a start and end date. "
        "Commit listing can take since and until; this route does not call that form."
    ),
    "unifi_home": (
        "UniFi site, device, and client reads are the current controller record and do not accept a date range. "
        "Some statistics can take a start and end time; this route does not call that form."
    ),
}


def reads_live(key, dataset):
    """True when this route polls that dataset with the query's dates."""
    if key in DEMO_KEYS:
        return False
    if key == "analytics":
        return dataset in _ANALYTICS_LIVE
    if key == "quickbooks":
        return dataset in _qbo_live()
    return False


def reader(key):
    """The live poll for this integration, or None when the route does not call one."""
    if key not in {"analytics", "quickbooks"}:
        return None
    return getattr(REGISTRY[key], "read_bounded", None)


def fact(key, dataset):
    """The plain capability sentence, or None when the dataset is read live."""
    if key in _DEMO:
        return _DEMO[key]
    if reads_live(key, dataset):
        return None
    specific = _SPECIFIC.get((key, dataset))
    if specific:
        return specific
    if key in _NOTES:
        return _NOTES[key]
    if key == "analytics":
        return "This Analytics record is not a date-bounded report."
    return "This route does not call a date-bounded form of this source."


def _qbo_live():
    return frozenset(REGISTRY["quickbooks"].DATASETS) - _QBO_CURRENT
