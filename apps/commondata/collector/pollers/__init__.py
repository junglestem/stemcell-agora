"""Pollers keyed by ``collector_integration.integration_key``. Missing keys fail that row only."""
from apps.commondata.collector.pollers import (
    analytics,
    github,
    godaddy,
    grafana,
    homeassistant,
    meta,
    plaid,
    porkbun,
    proxmox,
    quickbooks,
    render,
    square,
    unifi_home,
    websites,
)

REGISTRY = {
    "analytics": analytics,
    "github": github,
    "godaddy": godaddy,
    "grafana": grafana,
    "homeassistant": homeassistant,
    "meta": meta,
    "plaid": plaid,
    "plaid_demo": plaid,
    "porkbun": porkbun,
    "proxmox": proxmox,
    "quickbooks": quickbooks,
    "quickbooks_demo": quickbooks,
    "render": render,
    "square": square,
    "unifi_home": unifi_home,
    "websites": websites,
}

DEFAULT_RUN_ORDER = ("websites", *(key for key in REGISTRY if key != "websites"))
