from django.db import models


class ClientProfile(models.Model):
    """What Agora knows about a registered OAuth client beyond DOT's Application: which module's roles it is issued (its audience),
    what kind it is, and which scopes it may ever ask for. DOT's own management UI is not mounted (it would be a second write path),
    so clients are declared in a file (apps/oidc/clients.py) and repaired through the break-glass console."""

    WEB, SYNC, LOGIN = "web", "sync", "login"
    KINDS = [
        (WEB, "Web app (authorization code + PKCE)"),
        (SYNC, "Reference data reader (client credentials)"),
        (LOGIN, "App login screen (back-channel credential validation: password grant)"),
    ]

    application = models.OneToOneField("oauth2_provider.Application", on_delete=models.PROTECT, related_name="profile")
    kind = models.CharField(max_length=10, choices=KINDS)
    audience = models.CharField(max_length=40)  # a catalog module key: the roles this client is issued
    scopes = models.CharField(max_length=200)  # space-separated: the most this client may request
