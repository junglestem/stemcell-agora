"""Keep anonymous share tokens and client-intake resume tokens out of the deployment's request logs.

render.yaml runs Gunicorn with its default access log on stdout. That format records the
request line, so every visit and every HTMX poll would otherwise write a working
`/s/<token>/` or `/client-intake/r/<token>/` link. A failed request is logged the same way
(the access line, and the error line when the worker raises). The token is the credential:
the log must not keep it. A request that still carries `issued=<token>` is the same secret.
"""
import logging
import re

# The share route is the first path segment (`/s/<token>/`), including inside a request line or an
# absolute URL. A later segment such as `/api/s/<id>` is a different path and stays in the log.
_SHARE = re.compile(r"(^|\s|\"|'|https?://[^/\s\"']+)(/s/)([^/?#\s\"'\\]+)", re.MULTILINE)
# Intake resume tokens are at least 20 url-safe characters. Shorter path segments stay visible.
_INTAKE = re.compile(r"(/client-intake/r/)([A-Za-z0-9_-]{20,})")
_ISSUED = re.compile(r"(issued=)([A-Za-z0-9_-]{20,})")


def redact_share_secret(value: str) -> str:
    """Replace a share token or an intake resume token. Other paths are unchanged."""
    if "/s/" not in value and "/client-intake/r/" not in value and "issued=" not in value:
        return value
    if "/s/" in value:
        value = _SHARE.sub(lambda match: f"{match.group(1)}/s/[redacted]", value)
    value = _INTAKE.sub(r"\1[redacted]", value)
    return _ISSUED.sub(r"\1[redacted]", value)


def _redact_call(msg, args):
    if isinstance(msg, str):
        msg = redact_share_secret(msg)
    if isinstance(args, tuple):
        args = tuple(redact_share_secret(item) if isinstance(item, str) else item for item in args)
    elif isinstance(args, dict):
        args = {key: redact_share_secret(item) if isinstance(item, str) else item for key, item in args.items()}
    return msg, args


class RedactShareToken(logging.Filter):
    """Drop share tokens from Django request lines, including `Not Found: /s/<token>/`."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = _redact_call(record.msg, record.args)
        return True


def install_share_log_filter() -> None:
    """Attach the filter where Django emits request failures. Idempotent across reloads."""
    for name in ("django", "django.server", "django.request"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, RedactShareToken) for item in logger.filters):
            logger.addFilter(RedactShareToken())
        for handler in logger.handlers:
            if not any(isinstance(item, RedactShareToken) for item in handler.filters):
                handler.addFilter(RedactShareToken())


try:
    from gunicorn.glogging import Logger as _GunicornLogger
except ImportError:  # a process that does not serve HTTP has no access log to redact
    ShareLogger = None
else:
    class ShareLogger(_GunicornLogger):
        """Gunicorn logger that redacts share and intake resume tokens before the line is written."""

        def atoms(self, resp, req, environ, request_time):
            raw = super().atoms(resp, req, environ, request_time)
            # Default access format prints `r` (the request line) and `f` (the referrer).
            # Redact every string atom so a custom format, a header, or a failed request cannot keep the token.
            return {key: redact_share_secret(value) if isinstance(value, str) else value for key, value in raw.items()}

        def _emit(self, name, msg, args, kwargs):
            msg, args = _redact_call(msg, args)
            getattr(super(), name)(msg, *args, **kwargs)

        def critical(self, msg, *args, **kwargs):
            self._emit("critical", msg, args, kwargs)

        def error(self, msg, *args, **kwargs):
            self._emit("error", msg, args, kwargs)

        def warning(self, msg, *args, **kwargs):
            self._emit("warning", msg, args, kwargs)

        def info(self, msg, *args, **kwargs):
            self._emit("info", msg, args, kwargs)

        def debug(self, msg, *args, **kwargs):
            self._emit("debug", msg, args, kwargs)

        def exception(self, msg, *args, **kwargs):
            self._emit("exception", msg, args, kwargs)

        def log(self, lvl, msg, *args, **kwargs):
            msg, args = _redact_call(msg, args)
            super().log(lvl, msg, *args, **kwargs)
