"""The one HTTP exit the pollers use. Tests pass a transport and never open a socket.

Collector calls are verified HTTPS. HTTP, and TLS verification turned off, are refused before
a byte is sent. A string ``verify`` is a path to a trusted private CA bundle.

``min_interval`` is the gap between requests when the row sets ``rate_limit_per_minute``. A 429
keeps ``Retry-After`` and ``RateLimit-Reset`` on the ``PollError`` so the scheduler can defer the
integration instead of calling again inside the window.
"""
import json
import math
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from apps.commondata.collector.errors import PollError

# A delay-seconds header past a week is capped so a bad hint cannot park an integration forever.
MAX_SERVER_WAIT = 7 * 24 * 3600


class Response:
    def __init__(self, status_code, body=b"", headers=None, cookies=None):
        self.status_code = status_code
        self.content = body if isinstance(body, (bytes, bytearray)) else str(body).encode()
        self.text = self.content.decode("utf-8", "replace")
        self.headers = headers or {}
        self.cookies = cookies or {}

    def json(self, **kwargs):
        try:
            return json.loads(self.text, **kwargs)
        except ValueError as exc:
            raise PollError("invalid_response") from exc


def _pair(timeout):
    if isinstance(timeout, tuple):
        return timeout
    timeout = 30 if timeout is None else timeout
    return (min(5, timeout), timeout)


class Http:
    def __init__(self, transport=None, timeout=30, min_interval=0, sleep=None, clock=None):
        self.transport = transport
        self.timeout = timeout
        self.min_interval = min_interval or 0
        self.sleep = sleep or time.sleep
        self.clock = clock or time.monotonic
        self._last = None

    def request(self, method, url, **kwargs):
        if urlsplit(str(url)).scheme != "https":
            raise PollError("insecure_target")
        verify = kwargs.get("verify", True)
        if verify is False or (isinstance(verify, str) and not os.path.isfile(verify)):
            raise PollError("insecure_target")
        kwargs["timeout"] = _pair(kwargs.get("timeout", self.timeout))
        kwargs.setdefault("allow_redirects", False)
        self._pace()
        try:
            if self.transport is not None:
                response = self.transport(method, url, **kwargs)
            else:
                response = _live(method, url, **kwargs)
        except PollError:
            raise
        except Exception:
            raise PollError("network") from None
        if getattr(response, "status_code", None) == 429:
            raise status_error(response)
        return response

    def _pace(self):
        """Wait out the configured gap. The first request in a cycle is not delayed."""
        if self.min_interval <= 0:
            return
        now = self.clock()
        if self._last is not None:
            gap = self.min_interval - (now - self._last)
            if gap > 0:
                self.sleep(gap)
                now = self.clock()
        self._last = now


def _live(method, url, **kwargs):
    import requests

    json_body = kwargs.pop("json", None)
    response = requests.request(method, url, json=json_body, **kwargs)
    cookies = response.cookies.get_dict() if response.cookies else {}
    return Response(response.status_code, response.content, dict(response.headers), cookies)


def read_json(http, method, url, *, ok=(200,), parse_float=None, **kwargs):
    response = http.request(method, url, **kwargs)
    if response.status_code not in ok:
        raise status_error(response)
    return response.json() if parse_float is None else response.json(parse_float=parse_float)


def throttle_wait(headers):
    """Seconds to wait after a throttle, from ``Retry-After`` and ``RateLimit-Reset``.

    Both are honored; the longer one wins. ``None`` means neither header carried a wait.
    """
    if not headers:
        return None
    folded = {str(key).lower(): value for key, value in dict(headers).items()}
    waits = [item for item in (
        _delay_seconds(folded.get("retry-after")),
        _delay_seconds(folded.get("ratelimit-reset")),
    ) if item is not None]
    if not waits:
        return None
    return max(waits)


def status_error(response, *, error_class=None):
    """The poll error for a non-success response. A 429 keeps the server's wait."""
    code = getattr(response, "status_code", None)
    wait = throttle_wait(getattr(response, "headers", None)) if code == 429 else None
    if code == 429 and wait is None:
        wait = 0
    if error_class is None:
        error_class = f"HTTP_{code}"
    return PollError(error_class, retry_after=wait)


def _delay_seconds(value):
    """A delay-seconds header, or an HTTP-date. Unreadable values are ignored."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _bounded_delay(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return _bounded_delay(float(text))
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return _bounded_delay((moment - datetime.now(timezone.utc)).total_seconds())


def _bounded_delay(number):
    if not math.isfinite(number):
        return None
    if number <= 0:
        return 0
    return min(math.ceil(number), MAX_SERVER_WAIT)
