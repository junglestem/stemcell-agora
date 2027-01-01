"""Shared request checks. A poller reads only the credentials and settings the scheduler hands it."""
import os
import re
from urllib.parse import urlsplit

from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.http import read_json

TRUE_WORDS = ("1", "true", "yes", "on")
FALSE_WORDS = ("0", "false", "no", "off")


def require_credentials(credentials, *names):
    if any(not str((credentials or {}).get(name) or "").strip() for name in names):
        raise NotConfigured()


def setting(settings, name, default=None):
    value = (settings or {}).get(name, default)
    if isinstance(value, str):
        value = value.strip()
    return default if value in (None, "") else value


def require_setting(settings, name):
    value = setting(settings, name)
    if not value:
        raise NotConfigured()
    return value


def base_url(value, *, https_only=True):
    """An https origin with no userinfo. ``https_only`` is retained for callers; http is never accepted."""
    del https_only
    parts = urlsplit(str(value).strip())
    if parts.scheme == "http":
        raise PollError("insecure_target")
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise PollError("invalid_target")
    return f"{parts.scheme}://{parts.netloc}"


def tls_verify(settings, ca_name, switch_name):
    """Verified TLS. A CA path is a trusted private bundle. Turning verification off is refused."""
    switch = (settings or {}).get(switch_name, None)
    if switch not in (None, "") and not flag(switch, default=True):
        raise PollError("insecure_target")
    path = setting(settings, ca_name)
    if path is None:
        return True
    if not isinstance(path, str) or not os.path.isfile(path):
        raise PollError("invalid_settings")
    return path


def flag(value, default=False):
    if value is None or value == "":
        return default
    text = str(value).strip().lower()
    if text in TRUE_WORDS:
        return True
    if text in FALSE_WORDS:
        return False
    raise PollError("invalid_settings")


def segment(value, pattern):
    text = str(value)
    if not re.fullmatch(pattern, text):
        raise PollError("invalid_response")
    return text


def request_json(http, method, url, *, ok=(200,), **kwargs):
    return read_json(http, method, url, ok=ok, **kwargs)


def source_id(item, index, *keys):
    if isinstance(item, dict):
        for key in keys:
            value = item.get(key)
            if value not in (None, ""):
                return str(value)
    return str(index)


def unserved_dataset_error(records):
    """Return the first error from a dataset with failures and no settled observations."""
    served = {record.dataset for record in records if record.state == "settled"}
    return next(
        (record.error_class for record in records if record.state == "failed" and record.dataset not in served),
        None,
    )
