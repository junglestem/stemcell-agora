"""The ZenEngine loader callback: it reads `DecisionDefinition` rows, so the exact pinned version's bytes are what evaluate.

The engine asks for a decision by key on EVERY evaluate and caches nothing (E0 gate b). The version rides in the key: `qc.ph@2`. The
callback runs on the calling thread and sees the caller's open transaction, so a decision evaluated inside an advance reads inside it.

Cost: re-parsing the JDM on each call is the dominant expense (0.02 ms at 1 KB, 0.6 ms at 31 KB), so the parsed `ZenDecisionContent`
is cached per process. The cache is safe because a published row is immutable (migration 0002) and is keyed by `(key, version,
content_hash)`: each call still reads the row's status and hash (a primary-key lookup), so a row that was rolled back, restored, or
tampered with never serves stale content. Drafts are mutable and are never cached.

Whatever is loaded is checked first: the stored bytes must hash to `content_hash`, and the document must pass lint (so a function node
written around the service, by a script or a shell, is refused before the engine can run it).
"""
import hashlib

import zen

from . import jdm
from .models import DecisionDefinition

CACHE_LIMIT = 512  # a few dozen definitions is typical; the bound only stops a pathological loop from growing the dict forever
_cache: dict[tuple[str, int, str], "Loaded"] = {}


class RulesError(Exception):
    """Base for every failure `apps.rules.services` raises. A failure is never a pass: callers park the work (spec §4)."""


class DecisionNotFound(RulesError):
    pass


class DefinitionInvalid(RulesError):
    """The stored definition cannot be trusted: its bytes do not match its hash, or it fails lint."""


class Loaded:
    """One definition, ready to evaluate: the engine content, the declared input schema, and the facts the evidence records.
    `status` is exact for a draft (never cached) and for a fresh read; a cached entry is shared by published and superseded readers, so
    callers use it only to tell a draft from not-a-draft (those two never change the content)."""

    __slots__ = ("key", "version", "status", "content_hash", "content", "schema")

    def __init__(self, key, version, status, content_hash, content, schema):
        self.key, self.version, self.status, self.content_hash, self.content, self.schema = key, version, status, content_hash, content, schema


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def split_ref(ref: str) -> tuple[str, int]:
    """`qc.ph@2` -> ("qc.ph", 2). A key with no version is refused: nothing evaluates an unpinned decision."""
    key, at, version = ref.rpartition("@")
    if not at or not key or not version.isdigit() or int(version) < 1:
        raise DecisionNotFound(f"{ref!r} is not a pinned decision reference (expected key@version)")
    return key, int(version)


def load(key: str, version: int) -> Loaded:
    row = DecisionDefinition.objects.filter(key=key, version=version).values_list("status", "content_hash").first()
    if row is None:
        raise DecisionNotFound(f"no decision definition {key}@{version}")
    status, content_hash = row
    if status != DecisionDefinition.DRAFT and (cached := _cache.get((key, version, content_hash))):
        return cached
    # A miss, or a draft: read the bytes with the hash in the same query, so the pair is consistent.
    status, content_hash, text = DecisionDefinition.objects.filter(key=key, version=version).values_list("status", "content_hash", "jdm").get()
    if sha256_hex(text) != content_hash:
        raise DefinitionInvalid(f"{key}@{version}: the stored bytes do not match content_hash")
    if problems := jdm.lint(text):
        raise DefinitionInvalid(f"{key}@{version} fails lint: " + "; ".join(problems))
    loaded = Loaded(key, version, status, content_hash, zen.ZenDecisionContent(text), jdm.input_schema(jdm.parse(text)))
    if status != DecisionDefinition.DRAFT:
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[(key, version, content_hash)] = loaded
    return loaded


def callback(ref: str) -> "zen.ZenDecisionContent":
    """The engine's loader: called with `key@version`, returns that row's parsed content. Status is the caller's business
    (`services.evaluate` refuses a draft unless asked); this only guarantees integrity and lint."""
    return load(*split_ref(ref)).content


_engine = None


def engine() -> "zen.ZenEngine":
    global _engine
    if _engine is None:
        _engine = zen.ZenEngine({"loader": callback})
    return _engine


def clear_cache() -> None:
    _cache.clear()
