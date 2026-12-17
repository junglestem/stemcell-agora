"""Identifier and topic rules lifted from stemcell-canopy apps/registry/validators.py.

A device identifier is written into a password-file line and an ACL topic, so it
carries none of the characters those formats treat as structure.
"""
import re

from django.core.exceptions import ValidationError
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

# Topic rules lifted from stemcell-canopy apps/registry/validators.py at 6a748cb.
IDENTIFIER_PLACEHOLDER = "{identifier}"
DEFAULT_TOPIC_TEMPLATE = "canopy/dev/{identifier}/#"
DEFAULT_OFFLINE_TIMEOUT_MINUTES = 15

_FORBIDDEN_TOPIC_CHARS = re.compile(r"[\s+%\x00]")
_IDENTIFIER_RE = re.compile(rf"\A{IDENTIFIER_PATTERN}\Z")


def validate_topic_template(value):
    """One device type's publish template. ``{identifier}`` is a whole segment, once."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("A topic template is required.", code="registry.topic_template")
    segments = value.split("/")
    if value.count(IDENTIFIER_PLACEHOLDER) != 1 or IDENTIFIER_PLACEHOLDER not in segments:
        raise ValidationError(
            "The template must contain {identifier} exactly once, as a whole topic segment.",
            code="registry.topic_template",
        )
    index = segments.index(IDENTIFIER_PLACEHOLDER)
    stripped = value.replace(IDENTIFIER_PLACEHOLDER, "x")
    if "{" in stripped or "}" in stripped:
        raise ValidationError("{identifier} is the only placeholder.", code="registry.topic_template")
    if _FORBIDDEN_TOPIC_CHARS.search(stripped):
        raise ValidationError("A topic may not contain whitespace, '+' or '%'.", code="registry.topic_template")
    if segments[0].startswith("$"):
        raise ValidationError("A topic may not start with '$' (broker system topics).", code="registry.topic_template")
    for position, segment in enumerate(segments):
        if "#" in segment and not (segment == "#" and position == len(segments) - 1 and position > index):
            raise ValidationError(
                "'#' may appear only as the last segment, after {identifier}.", code="registry.topic_template"
            )
    if any(segment == "" for segment in segments[1:]):
        raise ValidationError("A topic may not contain empty segments.", code="registry.topic_template")


def _valid_identifier(value):
    return _IDENTIFIER_RE.fullmatch(value) is not None


def _template_shape(value):
    segments = value.split("/")
    multi = segments[-1] == "#"
    if multi:
        segments = segments[:-1]
    index = segments.index(IDENTIFIER_PLACEHOLDER)
    return tuple(segments[:index]), tuple(segments[index + 1:]), multi


def _base_is_prefix(head, tail):
    head_prefix, head_suffix, _head_multi = head
    tail_prefix, tail_suffix, _tail_multi = tail
    need = len(head_prefix) + 1 + len(head_suffix)
    full_len = len(tail_prefix) + 1 + len(tail_suffix)
    if full_len < need:
        return False
    head_at = len(head_prefix)
    tail_at = len(tail_prefix)
    if head_at == tail_at:
        return False
    pinned_head = None
    pinned_tail = None

    def segment(prefix, suffix, at, pos):
        if pos < at:
            return prefix[pos]
        if pos == at:
            return None
        return suffix[pos - at - 1]

    for pos in range(need):
        left = segment(head_prefix, head_suffix, head_at, pos)
        right = segment(tail_prefix, tail_suffix, tail_at, pos)
        if left is None and right is None:
            return False
        if left is None:
            if pinned_head not in (None, right):
                return False
            pinned_head = right
        elif right is None:
            if pinned_tail not in (None, left):
                return False
            pinned_tail = left
        elif left != right:
            return False
    if pinned_head is None or not _valid_identifier(pinned_head):
        return False
    if pinned_tail is None:
        return True
    return _valid_identifier(pinned_tail) and pinned_head != pinned_tail


def topic_templates_can_overlap(left, right):
    """True when two accepted templates can grant one device the other's topic.

    The same template repeated does not overlap: distinct identifiers stay in distinct segments.
    """
    return _shapes_share_a_topic(_template_shape(left), _template_shape(right))


def _shapes_share_a_topic(left, right):
    _left_prefix, _left_suffix, left_multi = left
    _right_prefix, _right_suffix, right_multi = right
    if left_multi and _base_is_prefix(left, right):
        return True
    if right_multi and _base_is_prefix(right, left):
        return True
    same_length = len(left[0]) + len(left[1]) == len(right[0]) + len(right[1])
    return not left_multi and not right_multi and same_length and _base_is_prefix(left, right)
