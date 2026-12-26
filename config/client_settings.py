"""Settings for a client tenant deployment.

jungleSTEM's own stack uses config.settings, which installs apps.intake. A client
blueprint sets DJANGO_SETTINGS_MODULE=config.client_settings so the intake app is
absent and its tables are not migrated. This rebinds INSTALLED_APPS to a new list.
It does not mutate the list object config.settings (and Django) already hold.
"""
from config.settings import *  # noqa: F401,F403
from config.settings import INSTALLED_APPS as _JUNGLESTEM_APPS

INSTALLED_APPS = [app for app in _JUNGLESTEM_APPS if app != "apps.intake"]
ROOT_URLCONF = "config.client_urls"
