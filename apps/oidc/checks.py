from django.conf import settings
from django.core.checks import Error, Warning, register


@register(deploy=True)
def oidc_deploy_checks(app_configs, **kwargs):
    """`manage.py check --deploy` (run in the Render pre-deploy command): the issuer cannot ship without a signing key."""
    problems = []
    key = settings.OIDC_RSA_PRIVATE_KEY
    if not key:
        problems.append(Error("OIDC_RSA_PRIVATE_KEY is not set.", hint="Generate one at deploy time: manage.py generate_oidc_key, and store it in the vault.", id="oidc.E001"))
        return problems
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        loaded = load_pem_private_key(key.encode(), password=None)
        if getattr(loaded, "key_size", 0) < 2048:
            problems.append(Error("OIDC_RSA_PRIVATE_KEY is shorter than 2048 bits.", id="oidc.E003"))
    except (ValueError, TypeError):
        problems.append(Error("OIDC_RSA_PRIVATE_KEY is not a valid unencrypted PEM private key.", id="oidc.E002"))
    if settings.OIDC_RSA_PRIVATE_KEY_INACTIVE and settings.OIDC_RSA_PRIVATE_KEY_INACTIVE == key:
        problems.append(Warning("The inactive signing key equals the active one; the rotation overlap is not doing anything.", id="oidc.W001"))
    if not settings.OIDC_CLIENTS_FILE:
        problems.append(Warning("OIDC_CLIENTS_FILE is not set: no clients are declared, so no app can sign in.", id="oidc.W002"))
    if settings.CACHED_LOGIN_MAX_AGE_SECONDS < 3 * settings.PUSH_HEARTBEAT_SECONDS:
        problems.append(Warning("CACHED_LOGIN_MAX_AGE_SECONDS is under three heartbeat intervals: cached login would be refused by an idle but healthy cache.", id="oidc.W003"))
    return problems
