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
import signal
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from apps.commondata.collector.budget import outbound
from apps.commondata.collector.errors import BudgetExhausted, PollError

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
    def __init__(self, transport=None, timeout=30, min_interval=0, sleep=None, clock=None, *, deadline=None):
        self.transport = transport
        self.timeout = timeout
        self.min_interval = min_interval or 0
        self.sleep = sleep or time.sleep
        self.clock = clock or time.monotonic
        self.deadline = deadline
        self._last = None

    def request(self, method, url, **kwargs):
        if urlsplit(str(url)).scheme != "https":
            raise PollError("insecure_target")
        verify = kwargs.get("verify", True)
        if verify is False or (isinstance(verify, str) and not os.path.isfile(verify)):
            raise PollError("insecure_target")
        send = _live if self.transport is None else self.transport
        kwargs.setdefault("allow_redirects", False)
        self._pace()
        try:
            with outbound(url):
                if self.deadline is None:
                    kwargs["timeout"] = _pair(kwargs.get("timeout", self.timeout))
                    response = send(method, url, **kwargs)
                else:
                    response = self._request_before_deadline(send, method, url, kwargs)
        except (PollError, BudgetExhausted):
            raise
        except Exception:
            raise PollError("network") from None
        if getattr(response, "status_code", None) == 429:
            raise status_error(response)
        return response

    def _remaining(self):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise BudgetExhausted("source")
        return remaining

    def _request_before_deadline(self, send, method, url, kwargs):
        remaining = self._remaining()
        kwargs["timeout"] = _pair(remaining)
        try:
            with _source_request_timer(remaining):
                response = send(method, url, **kwargs)
        finally:
            self._remaining()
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


@contextmanager
def _source_request_timer(remaining):
    # Sync Gunicorn and the collector source reader execute on their process main threads.
    # Socket inactivity timeouts alone cannot bound DNS or a trickling response.
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def expire(signum, frame):
        raise BudgetExhausted("source")

    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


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


def _folded(headers):
    if not headers:
        return {}
    return {str(key).lower(): value for key, value in dict(headers).items()}


def throttle_wait(headers):
    """Seconds to wait after a throttle, from ``Retry-After`` and ``RateLimit-Reset``.

    Both are honored; the longer one wins. ``None`` means neither header carried a wait.
    """
    folded = _folded(headers)
    waits = [item for item in (
        _delay_seconds(folded.get("retry-after")),
        _delay_seconds(folded.get("ratelimit-reset")),
    ) if item is not None]
    if not waits:
        return None
    return max(waits)


def rate_limit_snapshot(headers):
    """``RateLimit-Limit``, ``RateLimit-Remaining``, and ``RateLimit-Reset`` as numbers.

    ``None`` when the response carried none of them. Reset is seconds until the window
    opens, the same reading as the throttle wait. Limit and remaining are counts.
    """
    folded = _folded(headers)
    limit = _count_header(folded.get("ratelimit-limit"))
    remaining = _count_header(folded.get("ratelimit-remaining"))
    reset = _delay_seconds(folded.get("ratelimit-reset"))
    if limit is None and remaining is None and reset is None:
        return None
    return {"limit": limit, "remaining": remaining, "reset_seconds": reset}


def status_error(response, *, error_class=None):
    """The poll error for a non-success response. Keep an explicit server wait."""
    code = getattr(response, "status_code", None)
    headers = getattr(response, "headers", None)
    if code == 429:
        wait = throttle_wait(headers) or 0
    else:
        wait = _delay_seconds(_folded(headers).get("retry-after"))
    if error_class is None:
        error_class = f"HTTP_{code}"
    return PollError(error_class, retry_after=wait, rate_limit=rate_limit_snapshot(headers))


def _count_header(value):
    """The first count in a RateLimit-Limit or RateLimit-Remaining header."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _bounded_count(value)
    text = str(value).strip()
    if not text:
        return None
    token = text.split(",", 1)[0].split(";", 1)[0].strip().strip('"')
    try:
        return _bounded_count(float(token))
    except ValueError:
        return None


def _bounded_count(number):
    if not math.isfinite(number) or number < 0:
        return None
    return int(number)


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
