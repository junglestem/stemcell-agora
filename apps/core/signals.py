"""Cross-app notifications that carry no import dependency (apps.core is the shared leaf every app may import).

`user_deactivated` is sent inside the transaction that deactivates the user. The OIDC issuer listens and revokes the
user's tokens, because django-oauth-toolkit does not check `is_active` on refresh (S0 spike finding). The sender never
knows who listens: an edition without the issuer simply has no receiver.
"""
from django.dispatch import Signal

user_deactivated = Signal()  # kwargs: user_id (str, the stable sub)
