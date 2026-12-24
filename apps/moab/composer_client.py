"""OpenAI-compatible chat-completions client. One client, deployment-configured: base URL, key and model come from
settings (env). OpenRouter is the jungleSTEM default; pointing at a provider directly is a config-only swap.
Nothing here depends on any conductor or agent harness (U8).

Prompt caching: a message's `content` may be a list of text blocks, and a block may carry `cache_control` (`cached`, below): "everything up to here is a stable prefix". The composer's
system prompt (the pack context: components, entities, endpoint catalog, the ratified catalog) is the same for every question a viewer asks, so it is marked and the provider
does not re-charge full price for it per call. The marker is the one OpenRouter forwards to Anthropic; it is sent ONLY to an OpenRouter base URL (any other OpenAI-compatible
provider gets the same text, flattened, with no marker field it might reject) and can be turned off with `COMPOSER_PROMPT_CACHE=0`. What the provider says it read from and wrote
to the cache comes back on the `Completion`, so the saving is measured, not assumed."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import requests
from django.conf import settings


class ComposerNotConfigured(Exception):
    pass


class ProviderError(Exception):
    """The provider call failed (transport error, non-2xx, or malformed body). `status` is the HTTP status when the provider answered with one."""

    def __init__(self, cause: str, status: int | None = None):
        super().__init__(cause)
        self.status = status

    @property
    def cause(self) -> str:
        """The class name of what failed (`HTTPError`, `ConnectionError`, `KeyError`): safe to log, it carries no message, body or URL."""
        return str(self)

    @property
    def detail(self) -> str:
        """What the failure was, for the record: `HTTP 402` when the provider answered with a status, else the cause's class name. Never a response body or any question text."""
        return f"HTTP {self.status}" if self.status else str(self)


@dataclass
class Completion:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cost_usd: float | None  # only when the provider reports it; never estimated
    # Tool use (the explorer's loop; the serving path passes no tools and these stay empty): the assistant message exactly as the provider returned it (to append to
    # the transcript) and its tool calls as {id, name, arguments}, where `arguments` is None when the provider's JSON for them did not parse.
    message: dict | None = None
    tool_calls: list = field(default_factory=list)
    # Prompt-cache accounting, as the provider reports it in the usage record (OpenRouter: `prompt_tokens_details.cached_tokens` / `.cache_write_tokens`; Anthropic's own names
    # `cache_read_input_tokens` / `cache_creation_input_tokens` are read too). None when the provider reported nothing: never estimated, so "no report" is not "no cache".
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    finish_reason: str | None = None


def model_for_integration(key: str | None) -> str:
    """The model stored for this integration: override, then tuned winner, then the global default.

    A question does not try another model when this one fails. ``key`` is None for an
    ask that spans more than one integration, which stays on the global default.
    """
    from apps.moab.model_registry import resolve_model

    if not key:
        return settings.COMPOSER_MODEL
    found = _stored_selection(key)
    if found is None:
        return settings.COMPOSER_MODEL
    return resolve_model(found[0], found[1], settings.COMPOSER_MODEL) or settings.COMPOSER_MODEL


def _stored_selection(key: str):
    """``(override, tuned)`` from the integration record, or None when the row cannot be read.

    A test that forbids database access has no record, so the caller uses the global default.
    A real database error still propagates: this is not a second model to try.
    """
    from django.db import connections

    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return None
    try:
        with connections[alias].cursor() as cursor:
            cursor.execute(
                "SELECT model_override, tuned_model FROM public.collector_integration WHERE integration_key = %s",
                (key,),
            )
            return cursor.fetchone()
    except Exception as exc:
        if exc.__class__.__name__ != "DatabaseOperationForbidden":
            raise
        return None


def configured(model: str | None = None) -> bool:
    return bool(settings.COMPOSER_API_KEY and (model or settings.COMPOSER_MODEL))


def provider_name() -> str:
    host = urlparse(settings.COMPOSER_BASE_URL).hostname or "unknown"
    return "openrouter" if host.endswith("openrouter.ai") else host


def _catalog_label(name: str, model_id: str) -> str:
    label = " ".join(name.split())
    if not label:
        label = model_id
    return label[:80].rstrip() or model_id[:80]


def list_models():
    """Models this deployment's composer key can call.

    None when the catalog does not answer. The registry and every saved
    selection keep working without this list. The same key and base URL as
    ``complete``; a redirect is not followed, so the key stays on that host.
    """
    if not settings.COMPOSER_API_KEY or not settings.COMPOSER_BASE_URL:
        return None
    try:
        response = requests.get(
            f"{settings.COMPOSER_BASE_URL}/models",
            headers={"Authorization": f"Bearer {settings.COMPOSER_API_KEY}"},
            timeout=10,
            allow_redirects=False,
        )
        response.raise_for_status()
        body = response.json()
    except (requests.RequestException, ValueError):
        return None
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return None
    found = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str):
            continue
        model_id = model_id.strip()
        if not model_id or len(model_id) > 200 or model_id in seen or any(ord(char) < 32 for char in model_id):
            continue
        name = item.get("name") if isinstance(item.get("name"), str) else ""
        found.append({"id": model_id, "label": _catalog_label(name, model_id)})
        seen.add(model_id)
    found.sort(key=lambda item: (item["label"].casefold(), item["id"]))
    return tuple(found)


EPHEMERAL = {"type": "ephemeral"}


def cached(text: str, *, cache: bool = True) -> dict:
    """One text block of a message, marked (or not) as the end of a cacheable prefix."""
    return {"type": "text", "text": text, **({"cache_control": dict(EPHEMERAL)} if cache else {})}


def text_of(content) -> str:
    """The text of a message's content, whether it is a string or a list of blocks."""
    if isinstance(content, str):
        return content
    return "".join(block.get("text", "") for block in content or () if isinstance(block, dict))


def caching() -> bool:
    """True when cache markers are sent: an OpenRouter base URL, and `COMPOSER_PROMPT_CACHE` not switched off."""
    return bool(getattr(settings, "COMPOSER_PROMPT_CACHE", True)) and provider_name() == "openrouter"


def _wire(messages: list[dict]) -> list[dict]:
    """The messages as they go out: block lists with their markers when `caching()`, else every list flattened to one string (the plain OpenAI-compatible shape)."""
    if caching():
        return messages
    return [{**m, "content": text_of(m["content"])} if isinstance(m.get("content"), list) else m for m in messages]


def _cache_tokens(usage: dict) -> tuple[int | None, int | None]:
    """(read, written) prompt-cache tokens from a usage record, None where it does not say."""
    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    out = []
    for names in (("cached_tokens", "cache_read_input_tokens"), ("cache_write_tokens", "cache_creation_input_tokens")):
        value = next((v for v in (details.get(names[0]), usage.get(names[0]), usage.get(names[1])) if isinstance(v, (int, float)) and not isinstance(v, bool)), None)
        out.append(int(value) if value is not None else None)
    return out[0], out[1]


def complete(messages: list[dict], *, model: str | None = None, timeout: int = 60, tools: list[dict] | None = None, max_tokens: int = 2000) -> Completion:
    if not configured(model):
        raise ComposerNotConfigured("The composer requires an API key and a model")
    model = model or settings.COMPOSER_MODEL
    start = time.monotonic()
    try:
        response = requests.post(
            f"{settings.COMPOSER_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {settings.COMPOSER_API_KEY}", "Content-Type": "application/json"},
            json={"model": model, "messages": _wire(messages), "temperature": 0, "max_tokens": max_tokens, **({"tools": tools} if tools else {})},
            timeout=timeout,
        )
        response.raise_for_status()
        body = response.json()
        choice = body["choices"][0]
        message = choice["message"]
        text = text_of(message["content"])
        finish = choice.get("finish_reason")
        calls = [_tool_call(c) for c in (message.get("tool_calls") or [])] if tools else []
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        raise ProviderError(exc.__class__.__name__, status if isinstance(status, int) else None) from exc
    usage = body.get("usage") or {}
    cost = usage.get("cost")
    read, written = _cache_tokens(usage)
    return Completion(
        text=text, model=body.get("model") or model, tokens_in=int(usage.get("prompt_tokens") or 0),
        tokens_out=int(usage.get("completion_tokens") or 0), latency_ms=int((time.monotonic() - start) * 1000),
        cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
        message={k: v for k, v in message.items() if k in ("role", "content", "tool_calls")} if tools else None, tool_calls=calls,
        cache_read_tokens=read, cache_creation_tokens=written,
        finish_reason=finish if finish in ("stop", "length", "tool_calls", "content_filter", "error") else None,
    )


def _tool_call(raw: dict) -> dict:
    """One tool call of an assistant message, in the OpenAI-compatible shape: `arguments` is a JSON string there, parsed here (None when it is not a JSON object)."""
    function = raw["function"]
    try:
        arguments = json.loads(function.get("arguments") or "{}")
    except ValueError:
        arguments = None
    return {"id": raw["id"], "name": function["name"], "arguments": arguments if isinstance(arguments, dict) else None}
