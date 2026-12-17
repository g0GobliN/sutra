"""In-memory, cache-aware request state for multi-turn hosts.

This module never decides what a provider caches. It keeps a small bounded
ledger of what SUTRA last sent per ``(namespace, provider, model, session)``
(where namespace covers host, profile, store and proxy upstream) and what the
provider reported in its usage payload, so the request stage can keep the
already-sent prefix byte-identical while the provider's prompt cache is warm
and only optimize newly appended messages.

Nothing here touches disk, credentials or request content logging. Session
keys come from non-auth host fields or an explicit allowlist of session
headers; authorization headers and API keys are never read here. Every
operation fails open: malformed state is ignored and the optimizer falls back
to its cold behaviour.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Mapping

#: Conservative lifetime for a warm prefix. DeepSeek documents automatic
#: clearing "usually within a few hours to a few days" with no fixed value;
#: Anthropic's default cache TTL is 5 minutes and its extended TTL is 1 hour,
#: refreshed on use. One hour stays below both documented windows.
DEFAULT_TTL_SECONDS = 3_600
DEFAULT_MAX_ENTRIES = 64
DEFAULT_MAX_BYTES = 32 * 1024 * 1024

#: Host headers that carry a session key and never carry credentials. Only
#: these names are ever read from an inbound proxy request.
SESSION_HEADERS = (
    "x-opencode-session",
    "x-session-id",
    "x-sutra-session",
    "x-conversation-id",
    "x-thread-id",
    "session-id",
)

#: Top-level request fields the request stage can transform and must replay
#: byte-for-byte from the frozen outbound snapshot.
FROZEN_FIELD_KEYS = (
    "system", "instructions", "tools", "memory", "memories", "memory_entries",
)

MAX_SESSION_BYTES = 256

logger = logging.getLogger(__name__)


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    return 0


def _valid_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _first_valid_int(mapping: Mapping[str, Any], *paths: str) -> tuple[int | None, bool]:
    """First present non-negative integer along dotted paths."""
    saw_field = False
    for path in paths:
        node: Any = mapping
        for part in path.split("."):
            if not isinstance(node, Mapping) or part not in node:
                node = None
                break
            node = node[part]
        if node is None:
            continue
        saw_field = True
        value = _valid_int(node)
        if value is not None:
            return value, True
    return None, saw_field


@dataclass(frozen=True)
class CacheUsage:
    """Normalized provider usage buckets."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    reported_cache: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "reported_cache": self.reported_cache,
        }


_USAGE_INPUT_PATHS = (
    "prompt_tokens", "input_tokens", "promptTokenCount", "prompt_token_count",
)
_USAGE_OUTPUT_PATHS = (
    "completion_tokens", "output_tokens", "candidatesTokenCount",
    "completionTokens", "completion_tokens",
)
_USAGE_CACHED_PATHS = (
    "prompt_tokens_details.cached_tokens",
    "input_tokens_details.cached_tokens",
    "prompt_cache_hit_tokens",
    "cache_read_input_tokens",
    "cache_read_tokens",
    "cached_tokens",
    "cachedContentTokenCount",
    "cacheReadInputTokens",
)
_USAGE_WRITE_PATHS = (
    "cache_creation_input_tokens",
    "cache_write_tokens",
    "cacheCreationInputTokens",
    "cache_creation_tokens",
)


def _unwrap_usage(raw: Mapping[str, Any]) -> Mapping[str, Any] | None:
    # Accept a full response wrapper as well as a bare usage object.
    nested = raw.get("usage")
    if isinstance(nested, Mapping):
        return nested if nested else None
    message = raw.get("message")
    if isinstance(message, Mapping) and isinstance(message.get("usage"), Mapping):
        return message["usage"] or None
    metadata = raw.get("usageMetadata")
    if isinstance(metadata, Mapping):
        return metadata or None
    return raw if raw else None


def _read_counts(node: Mapping[str, Any]):
    inputs, has_input = _first_valid_int(node, *_USAGE_INPUT_PATHS)
    outputs, has_output = _first_valid_int(node, *_USAGE_OUTPUT_PATHS)
    cached, has_cached = _first_valid_int(node, *_USAGE_CACHED_PATHS)
    written, has_write = _first_valid_int(node, *_USAGE_WRITE_PATHS)
    if inputs is None and outputs is None and cached is None and written is None:
        return None
    if not any((has_input, has_output, has_cached, has_write)):
        return None
    return inputs, has_input, outputs, cached, written, has_cached, has_write


def normalize_usage(raw: Any) -> CacheUsage | None:
    """Read provider usage shapes into one flat bucket set; ``None`` if absent.

    Supported: OpenAI/DeepSeek prompt/completion plus cached details or
    ``prompt_cache_hit_tokens``; Anthropic input/output plus cache read and
    write buckets; Google ``usageMetadata``; and the already-normalized
    ``input_tokens``/``output_tokens``/``cache_read_tokens`` shape used by the
    metrics hook and proxy. Non-integer, boolean and negative values are
    ignored rather than trusted.
    """
    try:
        if not isinstance(raw, Mapping):
            return None
        node = _unwrap_usage(raw)
        if node is None:
            return None
        counts = _read_counts(node)
        if counts is None:
            return None
        inputs, has_input, outputs, cached, written, has_cached, has_write = counts
        anthropic_shape = (
            "cache_read_input_tokens" in node
            or "cache_creation_input_tokens" in node
        )
        input_count = _int(inputs)
        output_count = _int(outputs)
        cached_count = _int(cached)
        write_count = _int(written)
        if anthropic_shape and has_input:
            # Anthropic reports cache buckets outside input_tokens; fold them
            # in so input_tokens means everything processed, as providers.py.
            input_count = input_count + cached_count + write_count
        if has_input and cached_count + write_count > input_count:
            cached_count = min(cached_count, input_count)
            write_count = min(write_count, max(0, input_count - cached_count))
        return CacheUsage(
            input_tokens=input_count,
            output_tokens=output_count,
            cached_input_tokens=cached_count,
            cache_write_tokens=write_count,
            reported_cache=bool(has_cached or has_write),
        )
    except Exception as exc:
        logger.debug("sutra: cache usage normalization failed open: %s",
                     type(exc).__name__)
        return None


def _canonical(value: Any) -> str | None:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    except Exception as exc:
        logger.debug("sutra: cache canonical serialization failed open: %s",
                     type(exc).__name__)
        return None


def _payload_bytes(value: Any) -> int:
    encoded = _canonical(value)
    return len(encoded.encode("utf-8")) if encoded is not None else 0


def _shape_of(request: Mapping[str, Any]) -> str | None:
    for shape in ("messages", "input"):
        if isinstance(request.get(shape), list):
            return shape
    return None


def raw_prefix_hash(request: Any, shape: str, message_count: int) -> str | None:
    """Digest of the raw prefix fields and the first ``message_count`` items."""
    try:
        if not isinstance(request, Mapping) or shape not in ("messages", "input"):
            return None
        items = request.get(shape)
        if not isinstance(items, list) or message_count < 0 or message_count > len(items):
            return None
        fields: dict[str, Any] = {}
        if "model" in request:
            fields["model"] = request["model"]
        for key in FROZEN_FIELD_KEYS:
            if key in request:
                fields[key] = request[key]
        payload = {
            "shape": shape,
            "fields": fields,
            "messages": items[:message_count],
        }
        encoded = _canonical(payload)
        if encoded is None:
            return None
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    except Exception as exc:
        logger.debug("sutra: cache raw prefix hash failed open: %s",
                     type(exc).__name__)
        return None


def frozen_fields(request: Mapping[str, Any]) -> dict[str, Any]:
    """Deep copy of the top-level fields a frozen snapshot should replay."""
    try:
        return {
            key: copy.deepcopy(request[key])
            for key in FROZEN_FIELD_KEYS
            if key in request
        }
    except Exception as exc:
        logger.debug("sutra: cache frozen fields copy failed open: %s",
                     type(exc).__name__)
        return {}


@dataclass
class FrozenPrefix:
    """The transformed prefix last sent for one session, held in memory only."""

    shape: str
    raw_message_count: int
    raw_prefix_hash: str
    prefix_fields: dict[str, Any] = field(default_factory=dict)
    message_prefix: list[Any] = field(default_factory=list)
    epoch: int = 0

    def snapshot_bytes(self) -> int:
        return _payload_bytes({
            "fields": self.prefix_fields,
            "messages": self.message_prefix,
        })


@dataclass(frozen=True)
class RequestCacheState:
    """What a host knows before optimizing one request."""

    provider: str = ""
    model: str = ""
    session_id: str = ""
    matched: bool = False
    warm: bool = False
    cached_prefix_tokens: int = 0
    frozen_prefix: FrozenPrefix | None = None
    epoch: int = 0
    scope: str = ""
    namespace: str = ""


@dataclass
class CacheEntry:
    """One bounded per-session ledger row."""

    provider: str
    model: str
    session_id: str
    created_at: float
    updated_at: float
    usage: CacheUsage | None = None
    cached_tokens: int = 0
    warm: bool = False
    epoch: int = 0
    frozen: FrozenPrefix | None = None
    last_raw_prefix_hash: str = ""
    last_raw_shape: str = ""
    last_raw_count: int = 0
    last_sent_replayed: bool = False
    last_sent_at: float | None = None
    scope: str = ""
    namespace: str = ""


def _coerce_frozen(value: Any) -> FrozenPrefix | None:
    if isinstance(value, FrozenPrefix):
        return value
    if not isinstance(value, Mapping):
        return None
    shape = value.get("shape")
    count = value.get("raw_message_count")
    digest = value.get("raw_prefix_hash")
    fields = value.get("prefix_fields", {})
    messages = value.get("message_prefix")
    if (shape not in ("messages", "input")
            or isinstance(count, bool) or not isinstance(count, int) or count < 0
            or not isinstance(digest, str) or not digest
            or not isinstance(fields, Mapping)
            or not isinstance(messages, list)):
        return None
    epoch = value.get("epoch", 0)
    return FrozenPrefix(
        shape=shape,
        raw_message_count=count,
        raw_prefix_hash=digest,
        prefix_fields=copy.deepcopy(dict(fields)),
        message_prefix=copy.deepcopy(messages),
        epoch=_int(epoch),
    )


def config_signature(cfg: Any) -> str:
    """Digest of optimization-relevant config, so a mode change refreshes."""
    try:
        parts: dict[str, Any] = {}
        for name in (
            "enabled", "mode", "prompt_enabled", "prompt_keep_last",
            "prompt_min_message_bytes", "prompt_min_request_bytes",
            "prompt_min_saving_percent", "prompt_max_messages",
            "prompt_store_host", "prompt_preview", "prompt_preview_head",
            "prompt_preview_tail", "policy_mode",
        ):
            if hasattr(cfg, name):
                parts[name] = getattr(cfg, name)
        policy = getattr(cfg, "mode_policy", None)
        as_dict = getattr(policy, "as_dict", None)
        if callable(as_dict):
            parts["mode_policy"] = as_dict()
        encoded = _canonical(parts)
        if encoded is None:
            return ""
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
    except Exception as exc:
        logger.debug("sutra: cache config signature failed open: %s",
                     type(exc).__name__)
        return ""


def ledger_namespace(*, host: str = "", profile: str = "",
                     store: str = "", upstream: str = "") -> str:
    """Stable namespace so ledger rows never cross host, profile or store."""
    payload = {
        "host": str(host or ""),
        "profile": str(profile or ""),
        "store": str(store or ""),
        "upstream": str(upstream or ""),
    }
    encoded = _canonical(payload)
    if encoded is None:
        return ""
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def coerce_request_state(value: Any) -> RequestCacheState | None:
    """Read a host or test cache state safely; malformed input is ``None``."""
    try:
        if value is None:
            return None
        if isinstance(value, RequestCacheState):
            return value
        if isinstance(value, CacheEntry):
            return RequestCacheState(
                provider=value.provider,
                model=value.model,
                session_id=value.session_id,
                matched=bool(value.frozen),
                warm=bool(value.warm),
                cached_prefix_tokens=int(value.cached_tokens),
                frozen_prefix=value.frozen,
                epoch=value.epoch,
                namespace=value.namespace,
            )
        if isinstance(value, FrozenPrefix):
            return RequestCacheState(matched=True, frozen_prefix=value,
                                     epoch=value.epoch)
        if not isinstance(value, Mapping):
            return None
        if ("shape" in value and "message_prefix" in value
                and "raw_prefix_hash" in value):
            frozen = _coerce_frozen(value)
            if frozen is None:
                return None
            return RequestCacheState(matched=True, frozen_prefix=frozen,
                                     epoch=frozen.epoch)
        frozen_raw = value.get("frozen_prefix")
        if frozen_raw is None:
            frozen_raw = value.get("frozen")
        if frozen_raw is None:
            frozen_raw = value.get("frozen_state")
        if ("frozen_prefix" in value or "frozen" in value
                or "frozen_state" in value) and frozen_raw is not None:
            frozen = _coerce_frozen(frozen_raw)
            if frozen is None:
                return None
        else:
            frozen = _coerce_frozen(frozen_raw)
        cached = value.get("cached_prefix_tokens", value.get("cached_tokens", 0))
        return RequestCacheState(
            provider=str(value.get("provider") or ""),
            model=str(value.get("model") or ""),
            session_id=str(value.get("session_id") or ""),
            matched=bool(value.get("matched", frozen is not None)),
            warm=bool(value.get("warm", False)),
            cached_prefix_tokens=_int(cached),
            frozen_prefix=frozen,
            epoch=_int(value.get("epoch", 0)),
            scope=str(value.get("scope") or ""),
            namespace=str(value.get("namespace") or ""),
        )
    except Exception as exc:
        logger.debug("sutra: cache state coercion failed open: %s",
                     type(exc).__name__)
        return None


def frozen_matches_request(request: Any, state: RequestCacheState | None) -> bool:
    """True when the raw request extends the frozen snapshot's raw prefix."""
    try:
        if not isinstance(state, RequestCacheState) or state.frozen_prefix is None:
            return False
        frozen = state.frozen_prefix
        if not isinstance(frozen, FrozenPrefix):
            return False
        if frozen.shape not in ("messages", "input"):
            return False
        if not isinstance(frozen.prefix_fields, dict):
            return False
        if not isinstance(frozen.message_prefix, list):
            return False
        if (isinstance(frozen.raw_message_count, bool)
                or not isinstance(frozen.raw_message_count, int)
                or frozen.raw_message_count < 0):
            return False
        if not isinstance(request, Mapping):
            return False
        items = request.get(frozen.shape)
        if not isinstance(items, list) or len(items) < frozen.raw_message_count:
            return False
        digest = raw_prefix_hash(request, frozen.shape, frozen.raw_message_count)
        return bool(digest and digest == frozen.raw_prefix_hash)
    except Exception as exc:
        logger.debug("sutra: cache frozen prefix match failed open: %s",
                     type(exc).__name__)
        return False


def session_from_headers(headers: Any) -> str:
    """Read a non-auth session header from an allowlist; never auth headers."""
    try:
        if headers is None:
            return ""
        for name in SESSION_HEADERS:
            try:
                value = headers.get(name)
            except (AttributeError, TypeError):
                continue
            if not isinstance(value, str):
                continue
            cleaned = value.strip()
            if not cleaned or len(cleaned.encode("utf-8")) > MAX_SESSION_BYTES:
                continue
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
                continue
            return cleaned
    except Exception as exc:
        logger.debug("sutra: cache session header read failed open: %s",
                     type(exc).__name__)
    return ""


class CacheLedger:
    """Bounded in-process LRU of per-session provider cache observations."""

    def __init__(self, *, ttl_seconds: int = DEFAULT_TTL_SECONDS,
                 max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_bytes: int = DEFAULT_MAX_BYTES,
                 clock=None) -> None:
        self.ttl_seconds = max(0, _int(ttl_seconds))
        self.max_entries = max(1, _int(max_entries) or DEFAULT_MAX_ENTRIES)
        self.max_bytes = max(1, _int(max_bytes) or DEFAULT_MAX_BYTES)
        self._clock = clock if callable(clock) else time.time
        self._entries: "OrderedDict[tuple[str, str, str, str], CacheEntry]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.RLock()

    def configure(self, *, ttl_seconds: int | None = None,
                  max_entries: int | None = None,
                  max_bytes: int | None = None) -> None:
        with self._lock:
            if ttl_seconds is not None:
                self.ttl_seconds = max(0, _int(ttl_seconds))
                for entry in list(self._entries.values()):
                    self._expire_locked(entry)
            if max_entries is not None:
                self.max_entries = max(1, _int(max_entries) or DEFAULT_MAX_ENTRIES)
            if max_bytes is not None:
                self.max_bytes = max(1, _int(max_bytes) or DEFAULT_MAX_BYTES)
            self._trim_locked()

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception as exc:
            logger.debug("sutra: cache ledger clock failed open: %s",
                         type(exc).__name__)
            return time.time()

    @staticmethod
    def _key(namespace: Any, provider: Any, model: Any,
             session_id: Any) -> tuple[str, str, str, str]:
        return (str(namespace or ""), str(provider or ""), str(model or ""),
                str(session_id or ""))

    def _find_locked(self, namespace: str, provider: str, model: str,
                     session_id: str) -> CacheEntry | None:
        if not session_id:
            return None
        exact_key = (namespace, provider, model, session_id)
        exact = self._entries.get(exact_key)
        if exact is not None:
            self._entries.move_to_end(exact_key)
            return exact
        # A response hook may name the provider/model that the request hook
        # could not see (or vice versa). Match the missing parts only within
        # the same namespace and session; never cross profiles or sessions.
        matches: list[CacheEntry] = []
        for entry in self._entries.values():
            if entry.namespace != namespace or entry.session_id != session_id:
                continue
            if provider and entry.provider and entry.provider != provider:
                continue
            if model and entry.model and entry.model != model:
                continue
            matches.append(entry)
        if len(matches) == 1:
            return matches[0]
        return None

    def _is_expired_locked(self, entry: CacheEntry) -> bool:
        if self.ttl_seconds <= 0:
            return True
        return self._now() - entry.updated_at >= self.ttl_seconds

    def _expire_locked(self, entry: CacheEntry) -> None:
        if self._is_expired_locked(entry):
            self._clear_entry_locked(entry)

    def _purge_expired_locked(self) -> None:
        for key, entry in list(self._entries.items()):
            if self._is_expired_locked(entry):
                self._entries.pop(key, None)
                self._bytes = max(0, self._bytes - self._entry_bytes(entry))

    def _clear_entry_locked(self, entry: CacheEntry) -> None:
        self._bytes = max(0, self._bytes - self._entry_bytes(entry))
        entry.frozen = None
        entry.warm = False
        entry.cached_tokens = 0
        entry.last_raw_prefix_hash = ""
        entry.last_raw_shape = ""
        entry.last_raw_count = 0
        entry.last_sent_replayed = False

    def _entry_bytes(self, entry: CacheEntry) -> int:
        frozen = entry.frozen
        return frozen.snapshot_bytes() if frozen is not None else 0

    def _trim_locked(self) -> None:
        self._purge_expired_locked()
        while len(self._entries) > self.max_entries:
            key, entry = self._entries.popitem(last=False)
            self._bytes = max(0, self._bytes - self._entry_bytes(entry))
            del key
        while len(self._entries) > 1 and self._bytes > self.max_bytes:
            _key, entry = self._entries.popitem(last=False)
            self._bytes = max(0, self._bytes - self._entry_bytes(entry))

    def request_state(self, provider: Any, model: Any, session_id: Any,
                      request: Any, *, scope: str = "",
                      namespace: str = "") -> RequestCacheState:
        """Return the state for one outbound request; fail open to cold."""
        try:
            ns, p, m, s = self._key(namespace, provider, model, session_id)
            scope = str(scope or "")
            if not s or self.ttl_seconds <= 0:
                return RequestCacheState(provider=p, model=m, session_id=s,
                                         scope=scope, namespace=ns)
            with self._lock:
                entry = self._find_locked(ns, p, m, s)
                if entry is None:
                    return RequestCacheState(provider=p, model=m, session_id=s,
                                             scope=scope, namespace=ns)
                self._expire_locked(entry)
                if entry.provider == "" and p:
                    entry.provider = p
                if entry.model == "" and m:
                    entry.model = m
                if entry.scope != scope:
                    return RequestCacheState(
                        provider=entry.provider or p, model=entry.model or m,
                        session_id=entry.session_id, matched=False, warm=False,
                        cached_prefix_tokens=0, frozen_prefix=None,
                        epoch=entry.epoch, scope=scope, namespace=ns)
                if entry.frozen is not None and frozen_matches_request(
                        request, RequestCacheState(
                            provider=entry.provider, model=entry.model,
                            session_id=entry.session_id,
                            matched=True, warm=entry.warm,
                            cached_prefix_tokens=entry.cached_tokens,
                            frozen_prefix=entry.frozen, epoch=entry.epoch,
                            scope=scope, namespace=ns)):
                    return RequestCacheState(
                        provider=entry.provider, model=entry.model,
                        session_id=entry.session_id, matched=True,
                        warm=entry.warm,
                        cached_prefix_tokens=entry.cached_tokens,
                        frozen_prefix=copy.deepcopy(entry.frozen),
                        epoch=entry.epoch, scope=scope, namespace=ns,
                    )
                # Without a matching frozen snapshot, the previous cached
                # prefix is not the current prefix. A warm observation for a
                # different prefix must not be charged against this request.
                matches_last = False
                if entry.last_raw_shape in ("messages", "input") and entry.last_raw_prefix_hash:
                    digest = raw_prefix_hash(
                        request, entry.last_raw_shape, entry.last_raw_count)
                    matches_last = bool(digest and digest == entry.last_raw_prefix_hash)
                return RequestCacheState(
                    provider=entry.provider or p,
                    model=entry.model or m,
                    session_id=entry.session_id,
                    matched=False,
                    warm=bool(entry.warm and matches_last),
                    cached_prefix_tokens=(entry.cached_tokens if matches_last else 0),
                    frozen_prefix=None,
                    epoch=entry.epoch, scope=scope, namespace=ns,
                )
        except Exception as exc:
            logger.debug("sutra: cache ledger request lookup failed open: %s",
                         type(exc).__name__)
            ns, p, m, s = self._key(namespace, provider, model, session_id)
            return RequestCacheState(provider=p, model=m, session_id=s,
                                     scope=str(scope or ""), namespace=ns)

    def record_sent(self, provider: Any, model: Any, session_id: Any,
                    raw_request: Any, outbound_request: Any, *,
                    replayed: bool = False, scope: str = "",
                    namespace: str = "") -> CacheEntry | None:
        """Remember the raw prefix and transformed outbound snapshot just sent."""
        try:
            ns, p, m, s = self._key(namespace, provider, model, session_id)
            scope = str(scope or "")
            if not s or self.ttl_seconds <= 0:
                return None
            if not isinstance(raw_request, Mapping) or not isinstance(outbound_request, Mapping):
                return None
            shape = _shape_of(raw_request)
            if shape is None:
                return None
            raw_items = raw_request.get(shape)
            outbound_items = outbound_request.get(shape)
            if not isinstance(raw_items, list) or not isinstance(outbound_items, list):
                return None
            raw_count = len(raw_items)
            digest = raw_prefix_hash(raw_request, shape, raw_count)
            if not digest:
                return None
            prefix_fields = frozen_fields(outbound_request)
            message_prefix = copy.deepcopy(outbound_items)
            frozen_raw = FrozenPrefix(
                shape=shape,
                raw_message_count=raw_count,
                raw_prefix_hash=digest,
                prefix_fields=prefix_fields,
                message_prefix=message_prefix,
                epoch=0,
            )
            snapshot_bytes = frozen_raw.snapshot_bytes()
            now = self._now()
            with self._lock:
                entry = self._find_locked(ns, p, m, s)
                new_key = (ns, p, m, s)
                if entry is None:
                    entry = CacheEntry(provider=p, model=m, session_id=s,
                                       created_at=now, updated_at=now,
                                       namespace=ns)
                    self._entries[new_key] = entry
                else:
                    # Re-key a wildcard entry now that the host named it.
                    for old_key, value in list(self._entries.items()):
                        if value is entry and old_key != new_key:
                            del self._entries[old_key]
                            self._entries[new_key] = entry
                            break
                    if p:
                        entry.provider = p
                    if m:
                        entry.model = m
                    entry.namespace = ns
                old_frozen = entry.frozen
                old_matched = bool(
                    old_frozen is not None and entry.scope == scope
                    and frozen_matches_request(raw_request, RequestCacheState(
                        frozen_prefix=old_frozen, matched=True)))
                self._bytes = max(0, self._bytes - self._entry_bytes(entry))
                if old_frozen is None or not old_matched:
                    entry.epoch += 1
                entry.scope = scope
                if snapshot_bytes <= self.max_bytes:
                    frozen_raw.epoch = entry.epoch
                    entry.frozen = frozen_raw
                else:
                    entry.frozen = None
                entry.last_raw_prefix_hash = digest
                entry.last_raw_shape = shape
                entry.last_raw_count = raw_count
                entry.last_sent_replayed = bool(replayed)
                entry.last_sent_at = now
                entry.updated_at = now
                self._bytes += self._entry_bytes(entry)
                self._entries.move_to_end(new_key)
                self._trim_locked()
                return entry
        except Exception as exc:
            logger.debug("sutra: cache ledger record failed open: %s",
                         type(exc).__name__)
            return None

    def observe_usage(self, provider: Any, model: Any, session_id: Any,
                      usage: Any, *, namespace: str = "") -> CacheUsage | None:
        """Apply one provider-reported usage summary to the matching session."""
        try:
            normalized = normalize_usage(usage)
            if normalized is None:
                return None
            ns, p, m, s = self._key(namespace, provider, model, session_id)
            if not s:
                return normalized
            now = self._now()
            new_key = (ns, p, m, s)
            with self._lock:
                entry = self._find_locked(ns, p, m, s)
                if entry is None:
                    entry = CacheEntry(provider=p, model=m, session_id=s,
                                       created_at=now, updated_at=now,
                                       namespace=ns)
                    self._entries[new_key] = entry
                else:
                    if entry.provider == "" and p:
                        entry.provider = p
                    if entry.model == "" and m:
                        entry.model = m
                    entry.namespace = ns
                    # Re-key a wildcard row now that the caller named it.
                    for old_key, value in list(self._entries.items()):
                        if value is entry and old_key != new_key:
                            del self._entries[old_key]
                            self._entries[new_key] = entry
                            break
                self._expire_locked(entry)
                entry.usage = normalized
                if normalized.reported_cache:
                    if normalized.cached_input_tokens > 0:
                        entry.cached_tokens = normalized.cached_input_tokens
                        entry.warm = True
                    else:
                        if entry.last_sent_replayed:
                            # A prefix we replayed came back with zero cached
                            # tokens: refresh the freeze epoch so the next
                            # request runs one full optimization pass.
                            self._clear_entry_locked(entry)
                        else:
                            entry.cached_tokens = 0
                            entry.warm = False
                entry.updated_at = now
                self._entries.move_to_end(new_key)
                self._trim_locked()
                return normalized
        except Exception as exc:
            logger.debug("sutra: cache ledger usage observation failed open: %s",
                         type(exc).__name__)
            return None

    def get(self, provider: Any, model: Any, session_id: Any, *,
            namespace: str = "") -> CacheEntry | None:
        try:
            ns, p, m, s = self._key(namespace, provider, model, session_id)
            if not s:
                return None
            with self._lock:
                entry = self._find_locked(ns, p, m, s)
                if entry is None:
                    return None
                self._expire_locked(entry)
                return copy.deepcopy(entry)
        except Exception as exc:
            logger.debug("sutra: cache ledger get failed open: %s",
                         type(exc).__name__)
            return None

    def invalidate(self, provider: Any, model: Any, session_id: Any, *,
                   namespace: str = "") -> bool:
        try:
            ns, p, m, s = self._key(namespace, provider, model, session_id)
            if not s:
                return False
            with self._lock:
                entry = self._find_locked(ns, p, m, s)
                if entry is None:
                    return False
                self._clear_entry_locked(entry)
                entry.updated_at = self._now()
                return True
        except Exception as exc:
            logger.debug("sutra: cache ledger invalidation failed open: %s",
                         type(exc).__name__)
            return False

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._purge_expired_locked()
            return {
                "entries": len(self._entries),
                "bytes": self._bytes,
                "ttl_seconds": self.ttl_seconds,
                "max_entries": self.max_entries,
                "max_bytes": self.max_bytes,
            }

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked()
            return len(self._entries)


_DEFAULT_LEDGER: CacheLedger | None = None
_DEFAULT_LOCK = threading.Lock()


def default_ledger(*, ttl_seconds: int = DEFAULT_TTL_SECONDS,
                   max_entries: int = DEFAULT_MAX_ENTRIES,
                   max_bytes: int = DEFAULT_MAX_BYTES) -> CacheLedger:
    """Process-wide ledger for host middleware, re-configured per call."""
    global _DEFAULT_LEDGER
    with _DEFAULT_LOCK:
        if _DEFAULT_LEDGER is None:
            _DEFAULT_LEDGER = CacheLedger(
                ttl_seconds=ttl_seconds, max_entries=max_entries,
                max_bytes=max_bytes)
        else:
            _DEFAULT_LEDGER.configure(
                ttl_seconds=ttl_seconds, max_entries=max_entries,
                max_bytes=max_bytes)
        return _DEFAULT_LEDGER


def reset_default_ledger() -> None:
    """Drop the process-wide ledger; used by tests and explicit resets."""
    global _DEFAULT_LEDGER
    with _DEFAULT_LOCK:
        if _DEFAULT_LEDGER is not None:
            _DEFAULT_LEDGER.clear()
        _DEFAULT_LEDGER = None


__all__ = [
    "CacheEntry",
    "CacheLedger",
    "CacheUsage",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_ENTRIES",
    "DEFAULT_TTL_SECONDS",
    "FROZEN_FIELD_KEYS",
    "FrozenPrefix",
    "RequestCacheState",
    "SESSION_HEADERS",
    "coerce_request_state",
    "config_signature",
    "default_ledger",
    "frozen_fields",
    "frozen_matches_request",
    "ledger_namespace",
    "normalize_usage",
    "raw_prefix_hash",
    "reset_default_ledger",
    "session_from_headers",
]
