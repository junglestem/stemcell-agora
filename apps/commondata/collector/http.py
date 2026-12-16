"""The one HTTP exit the pollers use. Tests pass a transport and never open a socket.

Collector calls are verified HTTPS. HTTP, and TLS verification turned off, are refused before
a byte is sent. A string ``verify`` is a path to a trusted private CA bundle.
"""
import json
import os
from urllib.parse import urlsplit

from apps.commondata.collector.errors import PollError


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
    def __init__(self, transport=None, timeout=30):
        self.transport = transport
        self.timeout = timeout

    def request(self, method, url, **kwargs):
        if urlsplit(str(url)).scheme != "https":
            raise PollError("insecure_target")
        verify = kwargs.get("verify", True)
        if verify is False or (isinstance(verify, str) and not os.path.isfile(verify)):
            raise PollError("insecure_target")
        kwargs["timeout"] = _pair(kwargs.get("timeout", self.timeout))
        kwargs.setdefault("allow_redirects", False)
        try:
            if self.transport is not None:
                return self.transport(method, url, **kwargs)
            return _live(method, url, **kwargs)
        except PollError:
            raise
        except Exception:
            raise PollError("network") from None


def _live(method, url, **kwargs):
    import requests

    json_body = kwargs.pop("json", None)
    response = requests.request(method, url, json=json_body, **kwargs)
    cookies = response.cookies.get_dict() if response.cookies else {}
    return Response(response.status_code, response.content, dict(response.headers), cookies)


def read_json(http, method, url, *, ok=(200,), parse_float=None, **kwargs):
    response = http.request(method, url, **kwargs)
    if response.status_code not in ok:
        raise PollError(f"HTTP_{response.status_code}")
    return response.json() if parse_float is None else response.json(parse_float=parse_float)
