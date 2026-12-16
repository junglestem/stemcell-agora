"""Pollers keyed by ``collector_integration.integration_key``. Missing keys fail that row only."""
from apps.commondata.collector.pollers import (
    github,
    godaddy,
    homeassistant,
    nodered,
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
    "github": github,
    "godaddy": godaddy,
    "homeassistant": homeassistant,
    "nodered": nodered,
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
