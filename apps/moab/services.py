from apps.access import services as access
from apps.accounts import services as accounts
from apps.tenancy import services as tenancy

from . import integrations
from .document_views import scope_for


INTEGRATION_NAMES = {
    "analytics": "Analytics", "cpanel": "cPanel", "github": "GitHub", "godaddy": "GoDaddy",
    "homeassistant": "Home Assistant", "nodered": "Node-RED", "plaid": "Plaid", "porkbun": "Porkbun",
    "prism": "PRISM", "proxmox": "Proxmox", "quickbooks": "QuickBooks", "render": "Render",
    "square": "Square", "unifi_home": "UniFi Home", "websites": "Websites",
}


ICON_NAMES = {"godaddy": "domains", "cpanel": "hosting", "porkbun": "registrar", "unifi_home": "unifi"}
ON_DARK_ICONS = {"prism", "square", "github", "render", "godaddy", "plaid", "proxmox"}


def integration_mark(key):
    name = ICON_NAMES.get(key, key)
    extension = "png" if key == "prism" else "svg"
    return {
        "key": key,
        "name": INTEGRATION_NAMES[key],
        "icon": f"shell/img/integrations/{name}.{extension}",
        "on_dark": key in ON_DARK_ICONS,
        "hue": 7,
    }


def entitled(user):
    tenant = tenancy.deployment_tenant()
    if not tenant or not tenant.is_active or not user.is_authenticated or not user.is_active:
        return False
    if not accounts.has_active_membership(user, tenant):
        return False
    if access.account_side(user, tenant) == access.cat.CLIENT_SIDE:
        return False
    if access.integration_department_claims(user, tenant):
        return True
    _, rights = access.access_resolver().access_for(user.pk)
    return bool(rights.get("view"))


def dataset_badges():
    """E8c badges for Integration health: datasets staged N / exposed M."""
    from .read_models.exposure import dataset_badges as build

    return build()


def source_links(user):
    keys = scope_for(user).integration_keys & {item.key for item in integrations.catalog()}
    return [(key, label) for key, label in INTEGRATION_NAMES.items() if key in keys and key != "nodered"]
