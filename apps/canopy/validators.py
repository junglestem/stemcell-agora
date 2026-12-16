"""Identifier rules lifted from stemcell-canopy apps/registry/validators.py.

A device identifier is written into a password-file line and an ACL topic, so it
carries none of the characters those formats treat as structure.
"""
from django.core.validators import RegexValidator

IDENTIFIER_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
SLUG_PATTERN = r"[a-z][a-z0-9_-]{0,63}"
METRIC_KEY_PATTERN = r"[a-z][a-z0-9_]{0,63}"

validate_identifier = RegexValidator(
    rf"\A{IDENTIFIER_PATTERN}\Z",
    "Use letters, digits, '.', '_' or '-' (starting with a letter or digit), at most 64 characters. "
    "No colons, slashes, spaces or MQTT wildcards.",
    code="registry.identifier",
)
validate_slug = RegexValidator(
    rf"\A{SLUG_PATTERN}\Z",
    "Use lower-case letters, digits, '_' or '-' (starting with a letter), at most 64 characters.",
    code="registry.slug",
)
validate_metric_key = RegexValidator(
    rf"\A{METRIC_KEY_PATTERN}\Z",
    "Use lower-case letters, digits or '_' (starting with a letter), at most 64 characters.",
    code="registry.metric_key",
)
