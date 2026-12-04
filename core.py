"""The host-agnostic adapter seam.

Every host integration — the Hermes middleware, the Claude Code hook, the CLI
and the MCP server — calls this module and nothing below it. A host adapter's
only job is to turn its native tool result into ``process_result`` and write
the returned value back into the field the host uses. Eligibility, size limits,
format protection, retention, metrics and recovery stay here and in the
engine/store/recovery modules they own.

One operation, one outcome: ``process_text`` returns an ``Outcome`` carrying the
rewritten text, whether it changed, whether a marker is present, and the
recovery id when one was actually retained. Adapters serialize that outcome;
none of them re-parse the marker text to reconstruct it.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from . import calls as _calls
from . import config as _config
from . import engine, metrics, recovery, reuse as _reuse
from . import store as _store
from .engine import CompressionStats, Limits, Ref

logger = logging.getLogger(__name__)

# Every recovery id an engine may quote. The marker is prose around this token,
# so the token — not a substring of the whole line — is what must be compared.
_QUOTED_ID_RE = re.compile(r"su_[0-9a-f]{32}")

# Only named string fields of a dict result are candidates. A nested structure
# or an unknown key is never rewritten.
TEXT_KEYS = ("output", "stdout", "stderr", "content", "text", "result", "data")
# A Claude Code `Read` result carries its text one level down, as
# ``{"file": {"filePath": …, "content": …}}``. The response shape has to come
# back unchanged, so only that slot is rewritten and the nested dict is copied
# before it is edited.
NESTED_TEXT_KEYS = {"file": "content"}
# Reading or producing SUTRA evidence must never be compressed again: a second
# pass would hide the bytes the agent just asked for and mint a new id.
NO_COMPRESS_TOOLS = frozenset({recovery.TOOL_NAME, "sutra_compress"})


@dataclass(frozen=True)
class Outcome:
    """What one compression decision produced, in the shared contract shape."""

    changed: bool
    output: str
    marker: bool
    id: str | None
    original_bytes: int
    compressed_bytes: int
    rule: str = ""
    reason: str = ""
    saved_bytes: int = 0
    duration_ms: float = 0.0


def should_bypass(tool_name: str | None) -> bool:
    """True for the evidence tools a host must pass through untouched.

    MCP clients namespace tools as ``mcp__<server>__<tool>``; a suffix match
    keeps the bypass working without every adapter hard-coding its own names.
    """
    name = str(tool_name or "").strip()
    if not name:
        return False
    return name in NO_COMPRESS_TOOLS or any(
        name.endswith("__" + tool) for tool in NO_COMPRESS_TOOLS)


@dataclass(frozen=True)
class Contract:
    """Whether one compressed result fits its budget, stated explicitly.

    ``satisfied`` is False when the compressed text still exceeds the byte
    budget, or when the estimated tokens exceed the token budget.
    ``exceeded_by`` is how many bytes over the byte budget it is (zero when
    it fits). Hosts call ``budget_contract`` to explain *why* a result was
    kept or elided; it never changes the result.
    """

    limits: Limits
    satisfied: bool
    exceeded_by: int = 0
    token_estimate: int | None = None
    token_budget: int | None = None
    tokens_exceeded: bool = False


def budget_contract(*, original_bytes: int, compressed_bytes: int,
                    limits: Limits, token_estimate: int | None = None,
                    token_budget: int | None = None) -> Contract:
    """Report whether a result fits its budget, explicitly.

    A host passes the engine's stats and the resolved limits; the result is
    the contract verdict, not a new transformation.
    """
    byte_ok = compressed_bytes <= limits.max_bytes
    exceeded_by = max(0, compressed_bytes - limits.max_bytes)
    tokens_exceeded = (token_budget is not None
                       and token_estimate is not None
                       and token_estimate > token_budget)
    return Contract(
        limits=limits,
        satisfied=byte_ok and not tokens_exceeded,
        exceeded_by=exceeded_by,
        token_estimate=token_estimate,
        token_budget=token_budget,
        tokens_exceeded=tokens_exceeded,
    )


def _record_compression(stats: dict[str, Any], cfg: _config.Config) -> None:
    """Best-effort hand-off to the one telemetry owner."""
    try:
        metrics.record_compression(stats, cfg)
    except Exception:  # a metric must never change the tool result
        logger.debug("sutra: compression metric failed", exc_info=True)


def _marker_bytes(text: str) -> int:
    """Bytes the sutra marker adds to a rewritten result.

    The marker is a single line that starts with ``[sutra:``. Measuring it lets
    the seam refuse a rewrite whose marker would cost more than the bytes it
    removed: that rewrite is a larger request with an id attached, not a saving.
    """
    for line in text.splitlines():
        if line.startswith("[sutra:"):
            return len(line.encode("utf-8")) + 1
    return 0


def _rewrite_grows_bytes(original: int, kept: int) -> bool:
    """True when a rewrite did not shrink the bytes it was measured on.

    ``kept`` is the rewritten text with its marker already in place, so it is
    the number the host would bill. A rewrite only has to beat that; it does
    not have to beat the marker's own size.
    """
    return kept >= original


def _reverted(stats: dict[str, Any], text: str, rule: str) -> dict[str, Any]:
    """Record a decision to keep the original because recovery is unavailable.

    The preserve-or-recover rule is binary: a rewrite that the caller cannot
    reverse exactly is not an optimization, it is data loss. Every field that
    claimed a saving is reset, so telemetry and accounting cannot report a
    saving that was never delivered.
    """
    original = int(stats.get("original_bytes") or len(text.encode("utf-8")))
    return {
        **stats,
        "changed": False,
        "compressed_bytes": original,
        "omitted_bytes": 0,
        "partial": False,
        "rule": rule,
        "fail_open": True,
        "stored": False,
        "id": None,
        "search_applied": "",
        "search_saved_bytes": 0,
    }


# A recovery id is derived before compression, so the marker can name it
# while the single pass runs: the store then commits exactly this id.
#
# The id covers the caller as well as the bytes. An id that named only the
# bytes would make two hosts collide on one entry, which would tie their
# metadata and TTL to whoever wrote first and let one caller reach an entry
# it never created. Scoping it to ``tool_name`` and ``session_id`` keeps
# dedupe where it is useful (the same caller re-sending the same bytes) and
# keeps every entry's provenance and lifetime its own. 32 hex digits keeps
# the historical id width (``"su_" + token_hex(16)``).
def _recovery_id(tool_name: str, session_id: str, text: str) -> str | None:
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    scope = f"{len(tool_name)}:{tool_name}{len(session_id)}:{session_id}".encode("utf-8")
    return "su_" + hashlib.sha256(scope + data).hexdigest()[:32]


def _compress_and_store(text: str, *, cfg: _config.Config, tool_name: str = "",
                        session_id: str = "") -> tuple[str, dict[str, Any]]:
    """Compress one string, retaining the original first when it is rewritten.

    A rewrite is accepted only when the store actually holds a recoverable
    original and the marker quotes that id. A disabled store, an entry above
    the store's size limit, a failed write and a failed marker pass all keep
    the original text: the caller can always reverse what it was given.
    """
    started = time.perf_counter()
    # Content addressing instead of a random id: the prospective id is known
    # before compression, so one pass can put it in the marker and the entry
    # is committed only when the rewrite quotes that id.
    # The id is scoped to the caller, so two hosts sending identical bytes do
    # not collide on one entry. A re-send from the same caller reuses the entry
    # by id; ``Store._record_caller`` then refreshes its lifetime, so the reused
    # entry does not inherit the first write's expiry.
    prospective_id = _recovery_id(tool_name, session_id, text)
    ref = Ref(prospective_id, cfg.store_ttl_hours) if prospective_id else None
    out, stats = engine.compress(text, ref=ref, cfg=cfg)
    # engine.compress returns the typed record; the seam mutates a plain dict
    # (stored / id / duration_ms / tool) before telemetry sees it.
    stats = dict(stats)
    stats.setdefault("stored", False)
    stats.setdefault("id", None)
    if stats.get("changed") and not int(stats.get("omitted_bytes") or 0) \
        and not stats.get("partial"):
        # A lossless rewrite (formatting, Caveman wording) removed no content,
        # so there is nothing to recover and no marker is needed. Requiring a
        # marker here would silently disable the optimization layer for every
        # payload below ``max_bytes``.
        stats = dict(stats)
        stats["stored"] = False
        stats["id"] = None
    elif stats.get("changed"):
        # The marker is already inside ``out``, so pricing the rewrite against
        # the bytes the host would bill is the whole cost check: a rewrite is
        # refused only when it does not shrink the request at all. Measure the
        # input directly: a report the engine did not fill in must not turn the
        # growth test into a stale comparison.
        try:
            original = len(text.encode("utf-8"))
        except UnicodeEncodeError:
            # No UTF-8 form means no recovery id and no marker, so the rewrite
            # cannot be reversed. Keep the original under the rule that already
            # describes this case; a lone surrogate must not surface as a
            # crash or as a marker failure.
            out, stats = text, _reverted(stats, text, "invalid-utf8-kept")
            original = None
        if original is not None:
            stats["original_bytes"] = original
        # Price the rewrite on the bytes the host would see (marker included).
        # The length is measured eagerly so the growth rule stays observable;
        # attribution still prefers the marker rule, because a rewrite that
        # cannot be reversed must say so whatever its size.
        grows = (original is not None
                 and _rewrite_grows_bytes(original, len(out.encode("utf-8"))))
        # Read the marker structurally: exactly the id this call derived must
        # be the one the rewrite quotes, or the marker and the entry diverge.
        # ``engine.compress`` renders that id from the ``Ref`` it is handed
        # (``engine._marker_line``), so the id derived here is the id in the
        # marker; ``test_engine_compress_quotes_the_reference_it_is_given``
        # pins the coupling and ``test_one_engine_pass_per_payload`` pins the
        # storing path, so a divergence fails a test instead of silently
        # refusing every rewrite.
        quoted_ids = set(_QUOTED_ID_RE.findall(out))
        marker_quoted = (prospective_id is not None
                         and "[sutra:" in out
                         and prospective_id in quoted_ids)
        if not cfg.store_enabled:
            out, stats = text, _reverted(
                stats, text, "recovery-unavailable-kept")
        elif original is not None and original > cfg.store_max_entry_bytes:
            out, stats = text, _reverted(stats, text, "recovery-over-limit-kept")
        elif out is text:
            # The non-UTF-8 branch above already selected the rule.
            pass
        elif prospective_id is None:
            # The payload has no UTF-8 form, so it can have no content-addressed
            # id and no marker can name it. Keep it under the rule that already
            # describes that case instead of letting the missing id read as a
            # marker failure.
            out, stats = text, _reverted(stats, text, "invalid-utf8-kept")
        elif not marker_quoted:
            # A rewrite that does not name its own recovery id cannot be
            # reversed, so it is not committed and nothing is retained.
            out, stats = text, _reverted(
                stats, text, "recovery-marker-failed-kept")
        elif grows:
            # The marker costs at least what the rewrite removed, so the host
            # would send more bytes than it started with. Keep the original: a
            # billed "saving" that grows the request is worse than no rewrite.
            out, stats = text, _reverted(
                stats, text, "recovery-marker-cost-kept")
        else:
            # Every refusal returned before this line, so the store write is
            # the last step: no entry can outlive a rewrite that is not
            # handed back to the caller. ``out`` is the payload the host
            # bills and it quotes ``prospective_id``; the bytes committed
            # below are ``text``, the payload that id addresses. The growth
            # check prices the first against the second on purpose.
            store_cfg = _store.StoreConfig.from_config(cfg)
            store = _store.Store(store_cfg, telemetry_config=cfg)
            entry = store.put(text, tool_name=tool_name, session_id=session_id,
                              entry_id=prospective_id)
            if entry is None:
                out, stats = text, _reverted(
                    stats, text, "recovery-store-failed-kept")
            else:
                out, stats = out, dict(stats)
                stats["stored"] = True
                stats["id"] = entry.id
    stats["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
    stats["tool"] = str(tool_name or "")[:64]
    return out, stats


# Why a result was kept, in the words an operator needs. The engine names
# the rule that declined to rewrite; that name alone does not say what the
# operator should do about it, so each one maps to a sentence.
_KEPT_REASONS = {
    "none": "no rule rewrote this result",
    "too-large-kept": "the payload is larger than the combination limit",
    "diff-kept": "the payload is a diff, and diffs are preserved byte for byte",
    "json-kept": "the payload is structured data and is preserved",
    "empty-kept": "nothing measurable was left to compress",
    "budget-too-small": "the caller gave less room than the marker needs",
    "invalid-utf8-kept": "the text has no valid UTF-8 representation",
    "failed-open": "the engine raised, so the original was returned",
    "recovery-unavailable-kept": "the original could not be stored, so it was kept",
    "recovery-over-limit-kept": "the original is over the store limit, so it was kept",
    "recovery-store-failed-kept": "storing the original failed, so it was kept",
    "recovery-marker-cost-kept": "the recovery marker would cost more than it removes",
    "recovery-marker-failed-kept": "the rewritten text would outgrow its marker budget",
}


def _failed(text: str, original_bytes: int, *,
            rule: str = "unavailable", reason: str = "") -> Outcome:
    """An unchanged result, with the rule that declined to rewrite it."""
    return Outcome(False, text, False, None, original_bytes, original_bytes,
                   rule=rule, reason=reason)


def _record_reuse(hit: _reuse.Hit, marker: str, *, cfg: _config.Config,
                  tool_name: str, started: float) -> Outcome:
    """Serialize one exact-duplicate hit through the compression contract."""
    marker_bytes = engine.utf8_byte_length(marker) or 0
    suppressed = max(0, hit.visible_bytes - marker_bytes)
    metrics.record_reuse("hit", suppressed_bytes=suppressed,
                         original_bytes=hit.original_bytes)
    stats = {
        "changed": True,
        "rule": "reuse",
        "original_bytes": hit.original_bytes,
        "compressed_bytes": marker_bytes,
        "omitted_bytes": max(0, hit.original_bytes - marker_bytes),
        "partial": False,
        "stored": True,
        "id": hit.id,
        "fail_open": False,
        "tool": tool_name,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    _record_compression(stats, cfg)
    return Outcome(True, marker, True, hit.id, hit.original_bytes, marker_bytes,
                   rule="reuse",
                   saved_bytes=max(0, hit.original_bytes - marker_bytes),
                   duration_ms=float(stats.get("duration_ms") or 0.0))


def process_text(text: str, *, cfg: _config.Config | None = None,
                 tool_name: str = "", session_id: str = "",
                 arguments: Any = None) -> Outcome:
    """Compress one string through the existing engine and store.

    The one entry point for text-shaped hosts (CLI, MCP). Never raises: an
    internal failure returns the original text as an unchanged outcome. A
    string that cannot be encoded as UTF-8 is returned untouched with zero
    byte counts: it has no UTF-8 representation to measure or store.

    Exact repeats within one session are served from the reuse index before
    any compression work: the earlier id is verified against the store first,
    and anything that fails verification takes the normal path.

    ``arguments``, when the host has them, records which call this text came
    from, so a pre-execution seam can avoid running that call again. It is
    never used to match text: a call is identified by its own arguments.
    """
    cfg = cfg or _config.resolve()
    original_bytes = engine.utf8_byte_length(text)
    if original_bytes is None:
        return Outcome(False, text, False, None, 0, 0, rule="invalid-utf8-kept",
                       reason=_KEPT_REASONS["invalid-utf8-kept"])
    if not cfg.enabled or should_bypass(tool_name):
        if not cfg.enabled:
            return _failed(text, original_bytes, rule="disabled",
                           reason="sutra is off for this session")
        return _failed(text, original_bytes, rule="bypassed",
                       reason=f"{tool_name} results are passed through unchanged")
    started = time.perf_counter()
    try:
        hit = _reuse.lookup(text, session_id=session_id, cfg=cfg)
        if hit is not None:
            marker = _reuse.marker(hit, cfg.store_ttl_hours)
            marker_bytes = engine.utf8_byte_length(marker) or 0
            if hit.visible_bytes > marker_bytes:
                return _record_reuse(hit, marker, cfg=cfg, tool_name=tool_name,
                                     started=started)
            # A marker that costs more than the repeat it replaces is not an
            # optimization; forget it so the digest is not considered again.
            metrics.record_reuse("skipped")
            _reuse.forget(session_id, text)
    except Exception:  # reuse is optional; compression must still run
        logger.debug("sutra: reuse failed; compressing normally", exc_info=True)
    try:
        out, stats = _compress_and_store(
            text, cfg=cfg, tool_name=tool_name, session_id=session_id)
    except Exception:  # fail open, and say so in the log rather than in the result
        logger.exception("sutra: compression failed; returning the original")
        return _failed(text, original_bytes, rule="failed-open",
                       reason=_KEPT_REASONS["failed-open"])
    _record_compression(stats, cfg)
    if (cfg.reuse_active and stats.get("stored") and stats.get("id")
            and stats.get("rule") in _reuse.REUSABLE_RULES):
        _reuse.remember(text, session_id=session_id, entry_id=str(stats["id"]),
                        visible_bytes=int(stats.get("compressed_bytes") or 0),
                        cfg=cfg)
    if arguments is not None and stats.get("stored") and stats.get("id"):
        # The call a host just ran produced stored bytes. Recording which call
        # it was lets the pre-execution seam avoid running it again; like the
        # reuse index this is a hint, so a failure only costs the next repeat.
        try:
            _calls.remember(session_id, tool_name, arguments, str(stats["id"]),
                            cfg=cfg)
        except Exception:  # never let a bookkeeping failure break the result
            logger.debug("sutra: could not record the call", exc_info=True)
    compressed_bytes = stats.get("compressed_bytes")
    if compressed_bytes is None:
        compressed_bytes = engine.utf8_byte_length(out)
        if compressed_bytes is None:
            # A host adapter must never turn a string it cannot measure into an
            # exception. This is defensive; the engine already refuses one.
            compressed_bytes = original_bytes
    rule = str(stats.get("rule") or "none")
    changed = bool(stats.get("changed"))
    original_total = int(stats.get("original_bytes", original_bytes))
    compressed_total = int(compressed_bytes)
    return Outcome(
        changed=changed,
        output=out,
        marker="[sutra:" in out,
        id=stats.get("id"),
        original_bytes=original_total,
        compressed_bytes=compressed_total,
        rule=rule,
        reason="" if changed else _KEPT_REASONS.get(rule, "the result was kept"),
        saved_bytes=max(0, original_total - compressed_total) if changed else 0,
        duration_ms=float(stats.get("duration_ms") or 0.0),
    )


def _text_slots(result: dict) -> list[tuple[dict, str]]:
    """Every ``(container, key)`` pair holding text this module may rewrite.

    The containers are already copies owned by the caller, so writing through
    them never touches the caller's object. A nested shape is only entered when
    its named key really holds a string.
    """
    slots = [(result, key) for key in TEXT_KEYS
             if isinstance(result.get(key), str)]
    for key, inner in NESTED_TEXT_KEYS.items():
        nested = result.get(key)
        if isinstance(nested, dict):
            copy = dict(nested)
            result[key] = copy
            if isinstance(copy.get(inner), str):
                slots.append((copy, inner))
    return slots


def process_entry(text: str, *, cfg: _config.Config | None = None,
                  tool_name: str = "", session_id: str = "",
                  arguments: Any = None) -> Outcome:
    """One string through the seam, together with the decision behind it.

    ``process_result`` is this same call for result-shaped hosts; it returns
    only the text. Keeping the string case here is what lets a host ask for
    the reason without risking a different text than the one it already gets.
    """
    return process_text(text, cfg=cfg, tool_name=tool_name,
                        session_id=session_id, arguments=arguments)


def process_result(result: Any, *, tool_name: str | None = None,
                   session_id: str | None = None,
                   arguments: Any = None) -> Any:
    """Compress a tool result of any common shape without changing its type.

    The one entry point for result-shaped hosts (Hermes middleware, Claude Code
    hook). Never raises; non-text shapes pass through by identity.
    """
    if should_bypass(tool_name):
        return result
    cfg = _config.resolve()
    if not cfg.enabled:
        return result
    try:
        if isinstance(result, str):
            return process_entry(
                result, cfg=cfg, tool_name=tool_name or "",
                session_id=session_id or "", arguments=arguments).output
        if isinstance(result, dict):
            changed = False
            new = dict(result)
            slots = _text_slots(new)
            # A call identity belongs to the whole result. One stored entry can
            # only stand for that result when there is a single text slot to
            # store, so a multi-slot result records nothing to avoid offering a
            # restore that would bring back one slot of several.
            arguments = arguments if len(slots) == 1 else None
            for container, key in slots:
                outcome = process_text(
                    container[key], cfg=cfg, tool_name=tool_name or "",
                    session_id=session_id or "", arguments=arguments)
                if outcome.changed:
                    container[key] = outcome.output
                    changed = True
            return new if changed else result
    except Exception:  # an exotic result shape is never worth a broken tool call
        logger.exception("sutra: compression failed; returning the original result")
        return result
    return result


def restore(args: dict | None, *, store: Any = None) -> str:
    """The recovery protocol through the same seam; adapters expose it as a tool."""
    return recovery.restore(args, store=store)


def outcome_json(outcome: Outcome) -> dict[str, Any]:
    """The one serialization of the compress contract shared by CLI and MCP."""
    return {
        "changed": outcome.changed,
        "output": outcome.output,
        "marker": outcome.marker,
        "id": outcome.id,
        "original_bytes": outcome.original_bytes,
        "compressed_bytes": outcome.compressed_bytes,
    }


__all__ = [
    "CompressionStats",
    "Contract",
    "Limits",
    "NO_COMPRESS_TOOLS",
    "Outcome",
    "TEXT_KEYS",
    "budget_contract",
    "outcome_json",
    "process_result",
    "process_text",
    "restore",
    "should_bypass",
]
