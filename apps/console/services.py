"""Console's seam. Other apps read the deployment's generated logo theme through here."""
from apps.console.logo_theme import deployment_has_logo_theme, deployment_style

__all__ = ["deployment_has_logo_theme", "deployment_style"]
