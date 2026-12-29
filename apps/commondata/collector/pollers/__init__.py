"""Pollers keyed by ``collector_integration.integration_key``. Missing keys fail that row only."""
from apps.commondata.collector.pollers import (
    analytics,
    github,
    godaddy,
    homeassistant,
    plaid,
    porkbun,
    prism,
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
    "homeassistant": homeassistant,
    "plaid": plaid,
    "porkbun": porkbun,
    "prism": prism,
    "proxmox": proxmox,
    "quickbooks": quickbooks,
    "render": render,
    "square": square,
    "unifi_home": unifi_home,
    "websites": websites,
}

DEFAULT_RUN_ORDER = ("websites", *(key for key in REGISTRY if key != "websites"))
