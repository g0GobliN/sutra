"""Trim an outbound model request where the bytes are already recoverable.

The ``tool_execution`` middleware shrinks a result once, on the way in. Every
later turn re-sends that result, and on a long agent session the oldest ones are
mostly dead weight. This module is the other half: it runs on the
``llm_request`` frame, which Hermes calls with the assembled provider request,
and it reduces *older* tool results in the outbound copy only. The stored
conversation is never touched.

The rule that makes it safe is narrow on purpose: **a result is trimmed only
when its bytes are recoverable.** Two shapes qualify, and nothing else does:

1. *Already recoverable.* The content carries a SUTRA recovery marker with an
   id in it — the marker is written exactly when an original was retained in
   the store.
2. *Made recoverable here.* A host-produced tool result with no marker is
   retained in the store first, in the same call that shortens it, and the
   shortened copy quotes the new id. If the store declines the write (disabled,
   quota, oversized entry, I/O error) the message is left byte-identical,
   because trimming it would destroy the only copy the session has.

The two paths differ only in where the original comes from; the safety
property is the same one: **no byte leaves the request unless an id can bring it
back.** Host retention is what turns ``llm_request`` from "re-trim what SUTRA
already compressed" into real access to the whole conversation — the frame
carries every message the host assembled, including results SUTRA never saw.

On top of that rule the policy is deliberately conservative:

- only tool results are candidates; system, user and assistant text is never
  rewritten, so the instructions and the model's own words are never altered.
  A conversation may arrive as ``messages`` — where a result is either a
  ``role: tool`` message (chat) or a ``tool_result`` block inside a user
  message (Anthropic) — or as ``input`` (Responses and Codex shapes, where a
  result is a ``function_call_output`` item). All three are handled, and a
  top-level system prompt (``system``, ``instructions``) is never read or
  modified;
- the most recent ``keep_last`` messages are never touched, so the turn the
  model is answering is intact;
- a request smaller than ``min_request_bytes`` is left alone, because trimming
  three kilobytes from a short conversation is not worth any risk;
- a message smaller than ``min_message_bytes`` is left alone;
- at most ``max_messages`` results are shortened or collapsed per request, so
  one request never changes more than a bounded number of messages;
- every trimmed message keeps its marker, its first ``head_bytes`` and its last
  ``tail_bytes``, plus one line saying what happened. Content that would end up
  larger than the original is not rewritten;
- which older results go first is decided by the context formula
  ``V = w_r R + w_i I + w_d D + w_u U + w_t T`` (``context.values``), not by
  age alone: the lowest-value result is trimmed first, and a result that a later
  message cites by its recovery id is marked mandatory and never trimmed;
- any unexpected shape (a non-dict request, a non-list ``messages``, a content
  type this module does not model, a marker that cannot be located) returns the
  request unchanged.

The whole thing is off unless ``SUTRA_PROMPT=1`` and the mode is not ``off``.
"""

from __future__ import annotations

import copy
import hashlib
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


def _native_engine_helper(name: str):
    """The optional compiled helper on engine-rs, or None to use Python."""
    try:
        from . import engine
    except Exception:
        return None
    binding = getattr(engine, "_RUST_PATCH", None)
    return getattr(binding, name, None) if binding is not None else None


DEFAULT_KEEP_LAST = 6
DEFAULT_MIN_MESSAGE_BYTES = 8_192
DEFAULT_MIN_REQUEST_BYTES = 65_536
DEFAULT_MAX_MESSAGES = 8
DEFAULT_STORE_HOST_RESULTS = True
HEAD_BYTES = 1_536
TAIL_BYTES = 768
MAX_MARKER_BYTES = 1_024
MAX_RETAINED = 256

# The notice written at the top of every shortened copy. Its presence is also
# how the module recognises a copy it already shortened, so a second pass over
# the same request cannot shrink it again.
NOTICE_PREFIX = "[sutra: request copy ·"

# A marker is the bracketed line the engine appends when it retains an original.
# The character bound prefilters for _markers, which enforces MAX_MARKER_BYTES
# in UTF-8; a valid marker with a max-length field pointer runs past 700 bytes.
_MARKER = re.compile(rf"\[sutra:[^\]\n]{{0,{MAX_MARKER_BYTES - 8}}}\]")
_ID = re.compile(r"\bid=[\"']?([A-Za-z0-9_-]{4,})")
_HOST_MARKER = re.compile(
    r'^\[sutra: elided id="([A-Za-z0-9_-]{4,})" sutra_restore\]$')

# Process-wide memo: (store directory, sha256 of the payload) -> entry id. It
# is keyed by directory so a test or an operator who points SUTRA at another
# store never reuses an id that belongs to the old one. A host may call the
# request frame from more than one session at a time, so the table is guarded:
# the store write happens outside the lock, and only the short lookups and the
# bounded eviction take it.
_RETAINED: dict[tuple[str, str, str], str] = {}
_RETAINED_LOCK = threading.Lock()


@dataclass
class Decision:
    """What the request middleware decided, and why."""

    request: dict[str, Any] | None = None
    elided: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    reason: str = ""
    messages: list[int] = field(default_factory=list)
    tokens_before: int = 0
    tokens_after: int = 0
    weighted_before: float = 0.0
    weighted_after: float = 0.0
    layers: list[dict[str, object]] = field(default_factory=list)
    tokenizer: str = ""
    weights: dict[str, float] = field(default_factory=dict)
    baseline_sha256: str = ""
    output_benefit: float = 0.0
    cache_penalty: float = 0.0
    restores: int = 0
    retries: int = 0

    @property
    def changed(self) -> bool:
        return self.request is not None

    @property
    def saved_tokens(self) -> int:
        return max(0, self.tokens_before - self.tokens_after)

    @property
    def saved_weighted(self) -> float:
        return self.weighted_before - self.weighted_after

    @property
    def net_weighted_saving(self) -> float:
        return (self.weighted_before - self.weighted_after
                + self.output_benefit - self.cache_penalty)

    @property
    def saved_bytes(self) -> int:
        return max(0, self.bytes_before - self.bytes_after)


def _size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def _texts(content: Any) -> list[str]:
    """Every text fragment of a message payload, whatever container it uses."""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block.get("type") == "tool_result":
            texts.extend(_texts(block.get("content")))
    return texts


def _has_marker(content: Any) -> bool:
    """True when any fragment of this payload can be restored by id."""
    return any(_markers(text) for text in _texts(content))


def _markers(text: str) -> list[str]:
    """The recoverable markers inside a payload, bounded and id-bearing."""
    if not isinstance(text, str) or "sutra:" not in text:
        return []
    found = []
    total = 0
    for match in _MARKER.finditer(text):
        marker = match.group(0)
        if not _ID.search(marker):
            continue
        if total + _size(marker) > MAX_MARKER_BYTES:
            break
        found.append(marker)
        total += _size(marker)
    return found


def _host_marker(entry_id: str) -> str:
    """The marker that makes a host-produced original recoverable by id."""
    return f'[sutra: elided id="{entry_id}" sutra_restore]'


def _combined_preview_marker(marker: str, *, instructions: bool = False
                             ) -> str | None:
    """Fold a fresh host marker into the preview notice line.

    Keeps the notice prefix, id grammar and ``sutra_restore`` pointer in one
    line so a preview does not pay for a separate notice and marker.
    """
    if not isinstance(marker, str):
        return None
    match = _HOST_MARKER.match(marker.strip())
    if not match:
        return None
    label = "instructions; " if instructions else ""
    return f'{NOTICE_PREFIX} {label}id="{match.group(1)}" sutra_restore]'


def _duplicate_marker(entry_id: str, size: int) -> str:
    """The pointer left where the same result appeared again in one request."""
    return (
        f'[sutra: repeated result {size:,} bytes · id="{entry_id}" · '
        f'sutra_restore]'
    )


class _HostRetainer:
    """Callable retainer bound to one optional session id and store handle."""

    def __init__(self, *, session_id: str | None = None,
                 store: Any = None) -> None:
        self.session_id = str(session_id or "")
        self.store = store
        self._memo: dict[str, str] = {}

    def for_session(self, session_id: str | None) -> "_HostRetainer":
        """Return a retainer bound to ``session_id`` (same store handle)."""
        bound = str(session_id or "")
        if bound == self.session_id:
            return self
        return _HostRetainer(session_id=session_id, store=self.store)

    def __call__(self, text: str) -> str | None:
        try:
            handle = self.store
            if handle is None:
                from .store import store_from_env

                handle = store_from_env()
            directory = str(getattr(handle, "dir", ""))
            digest = hashlib.sha256(
                text.encode("utf-8", "surrogatepass")).hexdigest()
            # The session is part of the memo key: a payload reused by a
            # second session must go through the store so that session is
            # recorded as an owner, without changing the content-derived id.
            key = (directory, digest, self.session_id)
            # Single flight per payload: two sessions retaining the same body
            # at the same moment must agree on one id, or the two conversations
            # would carry markers that name different copies of the same bytes.
            with _RETAINED_LOCK:
                cached = self._memo.get(digest) or _RETAINED.get(key)
                if cached and getattr(handle.get(cached), "status", "") == "ok":
                    self._memo[digest] = cached
                    return _host_marker(cached)
                _RETAINED.pop(key, None)
                derive = getattr(handle, "host_entry_id", None)
                entry_id = derive(text) if callable(derive) else None
                if not entry_id:
                    return None
                entry = handle.put(
                    text, tool_name="request", session_id=self.session_id,
                    entry_id=entry_id)
                if entry is None:
                    return None
                self._memo[digest] = entry.id
                _RETAINED[key] = entry.id
                while len(_RETAINED) > MAX_RETAINED:
                    _RETAINED.pop(next(iter(_RETAINED)))
                return _host_marker(entry.id)
        except Exception:  # fail open: no store, no retention, no trim
            return None


def host_retainer(*, session_id: str | None = None, store: Any = None):
    """Return ``retain(text) -> marker | None`` backed by the local store.

    The store is resolved on first use, so a request with nothing to shorten
    pays nothing. Entry ids are keyed with a per-store local secret so they stay
    stable across requests and processes on this install while not exposing a
    raw content fingerprint. Every failure — store disabled, missing or corrupt
    key, quota exceeded, entry too large, I/O error — returns ``None``, and the
    caller then leaves that message byte-identical. Retention is never allowed
    to cost the request.
    """
    return _HostRetainer(session_id=session_id, store=store)


#: Lines that answer "what failed". A preview that drops the failing test's name
#: or the ``File "…", line N`` pointer makes the agent read the file again, and
#: a second read costs more than the bytes the preview saved. These lines sit in
#: the middle of a long result, where neither the head nor the tail reaches.
SALIENT_MARKERS = (
    "Traceback (most recent call last)",
    "FAILED",
    "ERROR",
    "CRITICAL",
    "FATAL",
    "PANIC",
    "--- FAIL:",
    "Error:",
    "assert ",
)

#: ``File "…", line N`` — bounded so a hostile body cannot make the scan slow.
_FILE_LINE = re.compile(r'File "[^"\n]{1,256}", line \d{1,7}')

#: How many bytes of those lines a shortened result keeps, at most.
SALIENT_BYTES = 2_048


#: A line is kept whole up to this many characters; a longer one is cut, because
#: one enormous line would otherwise consume the whole preview budget.
SALIENT_LINE_BYTES = 400

#: Written at the end of a line the preview had to cut, so a line that stops
#: early reads as cut rather than as short. It is a few bytes because every cut
#: pays for it out of the same budget, and it carries no ``id=``, so the marker
#: scan on :func:`_markers` passes over it.
#:
#: This is wire text an agent reads, and the engine's own line cut writes the
#: same words. The two live apart because neither module imports the other, so
#: :func:`tests.test_prompt.test_the_cut_mark_is_the_documented_wire_text` pins
#: the exact string on this side: changing one of the two without the other
#: fails a test rather than showing an agent two different marks for one thing.
CUT_MARK = " [sutra: line cut]"


def _cut_line(line: str) -> str:
    """``line`` whole, or as much of it as fits followed by :data:`CUT_MARK`.

    Every line this module emits has to come through here. The bound exists so
    one enormous line cannot spend the whole preview budget, and a caller that
    slices on :data:`SALIENT_LINE_BYTES` itself keeps the budget but drops the
    mark, which is the state this helper exists to end.
    """
    if len(line) <= SALIENT_LINE_BYTES:
        return line
    return line[:SALIENT_LINE_BYTES] + CUT_MARK


_SHAPE = re.compile(r"\d+")


def _shape(line: str) -> str:
    """The line with its numbers blanked, so repeated frames share one key."""
    return _SHAPE.sub("#", line.strip())[:160]


def _salient(body: str, *, limit: int) -> str:
    """Lines from the dropped middle that carry information, rare ones first.

    A traceback names one interesting frame among hundreds of identical ones, and
    a preview that spends its budget on the first matches shows only the pattern.
    Lines whose shape appears once in the middle are kept before the rest, so the
    frame that differs survives even when it sits deep in the body. A kept line
    longer than :data:`SALIENT_LINE_BYTES` is cut and marked, so the preview never
    stops inside a line without saying so.
    """
    if limit <= 0 or not body:
        return ""
    matched: list[str] = []
    for line in body.splitlines():
        if not line:
            continue
        if not any(marker in line for marker in SALIENT_MARKERS) and not _FILE_LINE.search(line):
            continue
        matched.append(_cut_line(line))
    if not matched:
        return ""
    counts: dict[str, int] = {}
    for line in matched:
        key = _shape(line)
        counts[key] = counts.get(key, 0) + 1
    ordered = [line for line in matched if counts[_shape(line)] == 1]
    ordered += [line for line in matched if counts[_shape(line)] > 1]
    kept: list[str] = []
    total = 0
    for line in ordered:
        cost = _size(line) + 1
        if total + cost > limit:
            break
        kept.append(line)
        total += cost
    return "\n".join(kept)


#: A run of at least this many same-shape lines is collapsed where it stands.
RUN_MIN = 8


def _collapse_runs(text: str) -> str:
    """Collapse long runs of lines that share a shape, keeping the ones that differ.

    A six hundred frame traceback is one line repeated, and a preview that must
    choose between its start, its end and one middle line buries the frame that
    matters. A collapsed run leaves the line that opened it and a count in its
    place, so the reading agent still sees where the anomaly sits among its
    neighbours. The lines the count stands for are not in the copy: they matched
    the kept line by shape with their numbers blanked, so a run that differs only
    in a frame number or a byte offset loses those numbers too, and only
    ``sutra_restore`` returns them. A line too long for the preview is cut and
    marked rather than cut silently.
    """
    native = _native_engine_helper("collapse_runs")
    if native is not None:
        try:
            collapsed = native(text)
        except Exception:
            logger.debug("sutra: native run collapse failed; using Python",
                         exc_info=True)
        else:
            if collapsed is not None:
                return collapsed
    return _collapse_runs_python(text)


def _collapse_runs_python(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            out.append(line)
            index += 1
            continue
        shape = _shape(line)
        end = index + 1
        while end < len(lines) and _shape(lines[end]) == shape:
            end += 1
        run = end - index
        if run >= RUN_MIN:
            out.append(_cut_line(line))
            out.append(f"[sutra: {run - 1} more line(s) shaped the same omitted in place]")
        else:
            out.extend(_cut_line(item) for item in lines[index:end])
        index = end
    return "\n".join(out)


def _shorten(
    text: str,
    *,
    head: int,
    tail: int,
    retain: Any = None,
) -> str | None:
    """A recoverable shortened copy of ``text``, or ``None`` when it is not one."""
    if not text or NOTICE_PREFIX in text:
        return None
    original = _size(text)
    if original <= head + tail + 128:
        return None
    markers = _markers(text)
    fresh_marker = None
    if not markers:
        if retain is None:
            return None
        marker = retain(text)
        if not marker:
            return None
        markers = [marker]
        fresh_marker = marker
    if original <= head + tail + sum(_size(m) for m in markers) + 128:
        return None
    head_part = text[:head]
    tail_part = text[-tail:] if tail else ""
    middle = text[len(head_part):len(text) - len(tail_part) if tail_part else len(text)]
    collapsed_middle = _collapse_runs(middle)
    excess = max(0, original - head - tail)
    if excess and _size(collapsed_middle) <= len(middle) - excess // 2:
        # The body repeats itself, so collapse the repeats where they stand: the
        # head and the tail still arrive verbatim, and a run of same-shape lines
        # becomes one line plus a count. The count stands for content the copy does
        # not carry, so the notice says exactly that and points at restore instead
        # of promising that every line which differed survived.
        removed = len(middle) - _size(collapsed_middle)
        collapsed_notice = (
            f"{NOTICE_PREFIX} {removed:,} bytes of repeated lines collapsed; "
            "restore id below]"
        )
        combined = (_combined_preview_marker(fresh_marker)
                    if fresh_marker else None)
        ids = _recovery_ids(fresh_marker) if combined is not None else set()
        if combined is not None and ids:
            collapsed = (
                f"{NOTICE_PREFIX} {removed:,} bytes of repeated lines "
                f'collapsed; id="{sorted(ids)[0]}" sutra_restore]'
            )
            parts = [collapsed, head_part, collapsed_middle]
        else:
            combined = None
            parts = [collapsed_notice, head_part, collapsed_middle]
        if tail_part:
            parts.append(tail_part)
        if combined is None:
            parts.extend(markers)
        flattened = "\n".join(parts)
        return flattened if _size(flattened) < original else None
    middle = text[len(head_part):len(text) - len(tail_part) if tail_part else len(text)]
    # The failure lines are paid for out of the head's own budget rather than
    # added to it: the preview the request carries keeps the same size, and a
    # line that says what failed replaces a line that says nothing.
    salient = _salient(middle, limit=min(SALIENT_BYTES, head // 2))
    if salient:
        head_part = text[:max(0, head - len(salient) - 1)]
    kept = sum(_size(part) for part in (head_part, salient, *markers, tail_part))
    trimmed = max(0, original - kept)
    combined = _combined_preview_marker(fresh_marker) if fresh_marker else None
    if combined is not None:
        parts = [combined, *(part for part in (salient,) if part), head_part]
        if tail_part:
            parts.append(tail_part)
    else:
        notice = (
            f"{NOTICE_PREFIX} {trimmed:,} bytes removed; restore id below]"
        )
        parts = [notice, *(part for part in (salient,) if part), head_part, *markers]
        if tail_part:
            parts.append(tail_part)
    candidate = "\n".join(parts)
    if _size(candidate) >= original:
        return None
    return candidate


def shorten_result(
    text: str,
    *,
    head: int = HEAD_BYTES,
    tail: int = TAIL_BYTES,
    retain: Any = None,
) -> str | None:
    """Shorten one tool result for a host that hands results over one by one.

    Some hosts expose a request hook that carries the assembled conversation
    (OpenCode's ``chat.messages.transform`` does), but let a plugin rewrite a
    result only where that result already sits. This is the same policy as
    :func:`prepare` for one body: the text changes only when a marker can
    restore it, and ``None`` means "leave the text exactly as it is".
    """
    return _shorten(text, head=head, tail=tail, retain=retain)


def _content_size(content: Any) -> int:
    if isinstance(content, str):
        return _size(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                total += _size(block["text"])
            elif isinstance(block, dict) and block.get("type") == "tool_result":
                total += _content_size(block.get("content"))
            elif isinstance(block, str):
                total += _size(block)
        return total
    return 0


MESSAGES_KEY = "messages"
INPUT_KEY = "input"


def _conversation(request: dict[str, Any]) -> tuple[str, list[Any]] | None:
    """The conversation list this policy may touch, and the key it lives under.

    Chat and Anthropic requests carry ``messages``; Responses and Codex requests
    carry ``input`` items. The first usable list wins, and a request carrying
    neither is left alone.
    """
    for key in (MESSAGES_KEY, INPUT_KEY):
        items = request.get(key)
        if isinstance(items, list) and items:
            return key, items
    return None


def _tool_result_blocks(item: dict[str, Any]) -> list[dict[str, Any]]:
    """The Anthropic ``tool_result`` blocks of one message, if it has any.

    The Messages API delivers a tool result inside a user message's content
    list, unlike the chat shape's dedicated ``role: tool`` message, so a policy
    that only looked at roles would leave every Claude Code request untouched.
    """
    content = item.get("content")
    if not isinstance(content, list):
        return []
    return [
        block
        for block in content
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]


def _is_result(shape: str, item: Any) -> bool:
    """Whether one request item is a tool result, in this request shape."""
    if not isinstance(item, dict):
        return False
    if shape == MESSAGES_KEY:
        if item.get("role") == "tool":
            return True
        return item.get("role") == "user" and bool(_tool_result_blocks(item))
    return item.get("type") == "function_call_output"


def _payload(shape: str, item: dict[str, Any]) -> Any:
    """The value that holds the text of one item."""
    return item.get("content") if shape == MESSAGES_KEY else item.get("output")


def _with_payload(shape: str, item: dict[str, Any], value: Any) -> dict[str, Any]:
    field = "content" if shape == MESSAGES_KEY else "output"
    return {**item, field: value}


def _spoken(shape: str, item: Any) -> str:
    """Text one item adds to the conversation, never a result payload."""
    if not isinstance(item, dict) or _is_result(shape, item):
        return ""
    if shape == MESSAGES_KEY:
        return "\n".join(_texts(item.get("content")))
    if item.get("type") == "message":
        return "\n".join(_texts(item.get("content")))
    return ""


def _last_user_text(shape: str, items: list[Any]) -> str:
    """What the model was most recently asked, in either shape."""
    for item in reversed(items):
        if not isinstance(item, dict):
            continue
        if shape == MESSAGES_KEY:
            if item.get("role") == "user":
                return "\n".join(_texts(item.get("content")))
            continue
        if item.get("type") == "message" and item.get("role") == "user":
            return "\n".join(_texts(item.get("content")))
    return ""


def _rewrite_tool_result(
    block: dict[str, Any], *, head: int, tail: int, retain: Any = None
) -> tuple[dict[str, Any] | None, int]:
    """Shorten the content of one ``tool_result`` block, keeping every other key.

    ``tool_use_id``, ``is_error`` and ``cache_control`` describe the block, not
    its text, so they travel unchanged; only the payload the block carries is
    replaced.
    """
    content = block.get("content")
    if isinstance(content, str):
        trimmed = _shorten(content, head=head, tail=tail, retain=retain)
        if trimmed is None:
            return None, 0
        return {**block, "content": trimmed}, _size(content) - _size(trimmed)
    if not isinstance(content, list):
        return None, 0
    saved = 0
    parts: list[Any] = []
    changed = False
    for part in content:
        if not isinstance(part, dict) or not isinstance(part.get("text"), str):
            parts.append(part)
            continue
        trimmed = _shorten(part["text"], head=head, tail=tail, retain=retain)
        if trimmed is None:
            parts.append(part)
            continue
        saved += _size(part["text"]) - _size(trimmed)
        parts.append({**part, "text": trimmed})
        changed = True
    if not changed:
        return None, 0
    return {**block, "content": parts}, saved


def _rewrite_content(
    content: Any, *, head: int, tail: int, retain: Any = None,
    mixed_user_text: bool = False,
) -> tuple[Any, int] | None:
    """Rewrite one message's content if it is recoverable; else ``None``.

    ``mixed_user_text`` names the one payload that is not wholly a result: a
    user message whose content list carries a ``tool_result`` block beside
    ordinary text. The result blocks are rewritten there; the text is not.
    """
    if isinstance(content, str):
        if mixed_user_text:
            return None
        trimmed = _shorten(content, head=head, tail=tail, retain=retain)
        if trimmed is None:
            return None
        return trimmed, _size(content) - _size(trimmed)
    if not isinstance(content, list):
        return None
    saved = 0
    blocks: list[Any] = []
    changed = False
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_result":
            rewritten, block_saved = _rewrite_tool_result(
                block, head=head, tail=tail, retain=retain
            )
            if rewritten is None:
                blocks.append(block)
                continue
            blocks.append(rewritten)
            saved += block_saved
            changed = True
            continue
        # A plain text block is payload only when the whole item is a result.
        # A user message may carry a tool_result block *and* the words the user
        # typed; rewriting those would change the request instead of the
        # result, so a mixed payload authorizes the result blocks only.
        if mixed_user_text:
            blocks.append(block)
            continue
        if not isinstance(block, dict) or not isinstance(block.get("text"), str):
            blocks.append(block)
            continue
        trimmed = _shorten(block["text"], head=head, tail=tail, retain=retain)
        if trimmed is None:
            blocks.append(block)
            continue
        saved += _size(block["text"]) - _size(trimmed)
        blocks.append({**block, "text": trimmed})
        changed = True
    if not changed:
        return None
    return blocks, saved


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{3,}")


def _identifiers(text: str) -> set[str]:
    """The name-like tokens of a payload, used only as an overlap signal."""
    return set(_WORD.findall(text))


def _distinctive(token: str) -> bool:
    """True for a token that names something, not for an ordinary English word.

    A path separator, an underscore, a dot, a digit or an inner capital all mark
    a name a later message would have to quote to refer to this payload; ``error``
    or ``output`` carry none of them and are therefore not dependencies.
    """
    if "_" in token or "/" in token or "." in token:
        return True
    if any(char.isdigit() for char in token):
        return True
    return any(char.isupper() for char in token[1:])


def _later_tokens(shape: str, items: list[Any]) -> list[set[str]]:
    """For every position, the name-like tokens the messages after it quote.

    Only assistant and user text counts, for the same reason a marker inside
    another tool result is not a citation: a tool result that happens to print a
    path — a ``grep`` hit, a test listing — mentions the name without depending
    on the payload that produced it, and treating it as a dependency would make
    almost every result in a real session mandatory.

    The suffix is built once per request. Testing a candidate against it is a
    membership test plus, for dependency protection, a substring test over the
    tokens — never a fresh scan of a possibly very large result body. That is
    what keeps the policy linear in request size instead of linear in
    ``results × body_size``.
    """
    suffix: list[set[str]] = [set() for _ in range(len(items) + 1)]
    for index in range(len(items) - 1, -1, -1):
        item = items[index]
        spoken = "" if _is_result(shape, item) else _spoken(shape, item)
        suffix[index] = suffix[index + 1] | _identifiers(spoken)
    return suffix


def _recovery_ids(text: str) -> set[str]:
    ids = set()
    for marker in _markers(text):
        match = _ID.search(marker)
        if match:
            ids.add(match.group(1))
    return ids


def _candidates(
    shape: str,
    items: list[Any],
    *,
    first_candidate: int,
    min_message_bytes: int,
    retain: Any = None,
    fingerprints: dict[int, str] | None = None,
) -> tuple[list[tuple[float, int]], dict[int, float]]:
    """Rank the trimmable older tool results by context value, lowest first.

    The score is ``context.values`` over components this module can actually
    observe in a request: relevance is "a later assistant or user message cites
    this result's recovery id", importance is the identifier overlap with the
    most recent user message, usefulness is "this payload is restorable",
    recency is the item position. A cited result is mandatory and never
    trimmed, and so is a result a later message depends on: one that contains a
    distinctive name — a file path, a symbol, an id-like token — quoted after
    it, because shortening it would remove the text that message refers to. A
    marker inside another tool result never counts as a citation, because every
    compressed result carries its own.

    An unmarked result is a candidate only when ``retain`` is supplied — that is
    the only case in which the original can be kept before the copy is cut.
    """
    asked = _identifiers(_last_user_text(shape, items))
    later_tokens = _later_tokens(shape, items)

    prepared: list[tuple[int, str, bool]] = []
    for index in range(first_candidate):
        item = items[index]
        if not _is_result(shape, item):
            continue
        text = "\n".join(_texts(_payload(shape, item)))
        if _size(text) < max(0, min_message_bytes) or NOTICE_PREFIX in text:
            continue
        ids = _recovery_ids(text)
        if not ids and retain is None:
            continue
        after = later_tokens[index + 1]
        cited = bool(ids & after)
        depended_on = any(
            _distinctive(token) and token in text for token in after)
        prepared.append((index, text, cited or depended_on))

    if not prepared:
        return [], {}

    try:
        from . import context as _context
    except Exception:  # a packaging problem must not change what gets sent
        return sorted(((0.0, index) for index, _, _ in prepared)), {}

    total = max(1, len(items) - 1)
    scored = [
        _context.Item(
            id=f"m{index}",
            content=text,
            recency=min(1.0, index / total),
            relevance=1.0 if cited else 0.0,
            importance=(
                min(1.0, sum(1 for token in asked if token in text) / len(asked))
                if asked else 0.0
            ),
            usefulness=1.0,
            mandatory=cited,
            source="request",
            hash=(fingerprints or {}).get(index, ""),
        )
        for index, text, cited in prepared
    ]
    scores = _context.values(scored)
    ordered = [
        (scores[item.id], int(item.id[1:]))
        for item in scored
        if not item.mandatory
    ]
    ordered.sort(key=lambda pair: (pair[0], pair[1]))
    return ordered, scores


def _duplicates(
    shape: str,
    items: list[Any],
    *,
    first_candidate: int,
    min_message_bytes: int,
    fingerprints: dict[int, str] | None = None,
) -> dict[int, int]:
    """Map each repeated payload in the older window onto its first occurrence.

    ``first_candidate`` is the exclusive end of the window the policy may touch,
    matching ``_candidates``. When a result carries one text fragment its
    digest is also the ``context.Item`` fingerprint, so ``fingerprints`` can
    reuse it instead of hashing the same bytes again during candidate ranking.
    """
    first: dict[bytes, int] = {}
    duplicates: dict[int, int] = {}
    for index in range(max(0, first_candidate)):
        item = items[index]
        if not _is_result(shape, item):
            continue
        payload = _payload(shape, item)
        if _content_size(payload) < max(0, min_message_bytes):
            continue
        texts = _texts(payload)
        if not texts or any(NOTICE_PREFIX in text for text in texts):
            continue
        if any("[sutra: repeated result " in text for text in texts):
            continue
        digest = hashlib.sha256(
            "\x00".join(texts).encode("utf-8", "surrogatepass")
        ).digest()
        if fingerprints is not None and len(texts) == 1:
            fingerprints[index] = digest.hex()
        if digest in first:
            duplicates[index] = first[digest]
        else:
            first[digest] = index
    return duplicates


def _pointer_content(payload: Any, pointer: str) -> Any:
    """The pointer in the payload's own container, or ``None`` if it has none.

    A tool result is a string in the chat shapes and can be a list of content
    blocks in the block shapes. Replacing a block list with a bare string would
    change the payload's type, which the request may reject, so the pointer goes
    into the first text block and the remaining text leaves with it; non-text
    blocks (an image, say) are kept where they were.
    """
    if isinstance(payload, str):
        return pointer
    if not isinstance(payload, list):
        return None
    results = [block for block in payload
               if isinstance(block, dict) and block.get("type") == "tool_result"]
    if results:
        # Every tool_use in the previous assistant turn needs its result, so a
        # message is collapsed only when it carries exactly one result and no
        # other content: replacing it with a pointer must not drop a reference.
        if len(results) != 1 or len(payload) != 1:
            return None
        return [{**results[0], "content": pointer}]
    blocks: list[Any] = []
    placed = False
    for block in payload:
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            if placed:
                continue
            blocks.append({**block, "text": pointer})
            placed = True
        elif isinstance(block, str):
            if placed:
                continue
            blocks.append(pointer)
            placed = True
        else:
            blocks.append(block)
    return blocks if placed else None


def _collapse_duplicates(
    shape: str,
    items: list[Any],
    updated: list[Any],
    *,
    duplicates: dict[int, int],
    limit: int,
) -> tuple[list[int], int]:
    """Point later repeats of one payload at an id already in this request.

    A repeated payload is pure redundancy: the same bytes are already in the
    request once. When that first copy carries a recovery id — because it was
    already marked, or because this call shortened it — the repeat is replaced
    by a pointer to the same id. A repeat whose first copy has no id is left
    alone: inventing one would mean a store write nothing asked for, and so is a
    repeat whose payload is not a container this module can put a pointer into.
    """
    collapsed: list[int] = []
    saved = 0
    if max(0, limit) <= 0:
        return collapsed, saved
    for index, source in sorted(duplicates.items()):
        ids = sorted(
            id_
            for id_ in _recovery_ids(
                "\n".join(_texts(_payload(shape, updated[source])))
            )
        )
        if not ids:
            continue
        payload = _payload(shape, updated[index])
        size = _content_size(payload)
        pointer = _duplicate_marker(ids[0], size)
        replacement = _pointer_content(payload, pointer)
        if replacement is None:
            continue
        pointer_size = _content_size(replacement)
        if pointer_size >= size:
            continue
        updated[index] = _with_payload(shape, updated[index], replacement)
        collapsed.append(index)
        saved += size - pointer_size
        if len(collapsed) >= max(1, limit):
            break
    return collapsed, saved


def prepare(
    request: Any,
    *,
    keep_last: int = DEFAULT_KEEP_LAST,
    min_message_bytes: int = DEFAULT_MIN_MESSAGE_BYTES,
    min_request_bytes: int = DEFAULT_MIN_REQUEST_BYTES,
    max_messages: int = DEFAULT_MAX_MESSAGES,
    head_bytes: int = HEAD_BYTES,
    tail_bytes: int = TAIL_BYTES,
    min_saving_percent: int = 0,
    retain: Any = None,
    _message_groups: list[int] | None = None,
    _message_count: int | None = None,
) -> Decision:
    """Trim recoverable older tool results in one request; never raise.

    ``min_saving_percent`` refuses a rewrite that would remove less than that
    share of the request. A short preview saves bytes on paper while costing a
    cache-miss every time the prefix moves, so a host that pays for prompt
    tokens can ask for a floor instead of accepting every small win.

    ``_message_groups`` and ``_message_count`` are adapter-internal: a host whose
    one protocol message can carry several parts uses them so ``keep_last``
    counts host messages rather than synthetic result entries.
    """
    reason = _refusal(request, keep_last=keep_last,
                      min_request_bytes=min_request_bytes, retain=retain,
                      message_count=_message_count)
    if reason:
        return Decision(reason=reason)

    shape, items = _conversation(request)
    total_before = sum(_content_size(_payload(shape, item)) for item in items)
    if _message_groups is not None:
        count = _message_count if _message_count is not None else len(items)
        cutoff = count - max(0, keep_last)
        first_candidate = len(items)
        if cutoff > 0:
            for position, group in enumerate(_message_groups):
                if group >= cutoff:
                    first_candidate = position
                    break
    else:
        first_candidate = max(0, len(items) - max(0, keep_last))

    fingerprints: dict[int, str] = {}
    duplicates = _duplicates(
        shape,
        items,
        first_candidate=first_candidate,
        min_message_bytes=min_message_bytes,
        fingerprints=fingerprints,
    )

    order, scores = _candidates(
        shape,
        items,
        first_candidate=first_candidate,
        min_message_bytes=min_message_bytes,
        retain=retain,
        fingerprints=fingerprints,
    )

    updated = copy.deepcopy(items)
    elided_at: list[int] = []
    trimmed_scores: list[float] = []
    saved_total = 0
    for value, index in order:
        if index in duplicates:
            continue
        item = updated[index]
        if not _is_result(shape, item):
            continue
        payload = _payload(shape, item)
        if _content_size(payload) < max(0, min_message_bytes):
            continue
        outcome = _rewrite_content(
            payload, head=max(0, head_bytes),
            tail=max(0, tail_bytes), retain=retain,
            # Only a messages-shape user item can mix a result with the text a
            # human typed. Everywhere else the payload is entirely tool output,
            # so its text blocks are payload and stay eligible for trimming.
            mixed_user_text=(
                shape == MESSAGES_KEY and item.get("role") == "user"
            ),
        )
        if outcome is None:
            continue
        updated[index] = _with_payload(shape, item, outcome[0])
        saved_total += outcome[1]
        elided_at.append(index)
        trimmed_scores.append(value)
        if len(elided_at) >= max(1, max_messages):
            break

    collapsed, collapsed_saved = _collapse_duplicates(
        shape,
        items,
        updated,
        duplicates=duplicates,
        limit=max(0, max_messages) - len(elided_at),
    )
    saved_total += collapsed_saved
    touched = sorted(elided_at + collapsed)

    if not touched:
        if scores and not order:
            return Decision(reason="every recoverable result is cited by a later message")
        if retain is not None:
            return Decision(reason="no older tool result could be retained and shortened")
        return Decision(reason="no older tool result carried a recoverable marker")

    if min_saving_percent > 0:
        saved_percent = (100.0 * saved_total / total_before) if total_before else 0.0
        if saved_percent < min_saving_percent:
            return Decision(
                reason=(
                    f"only {saved_percent:.1f}% of this request could be removed, "
                    f"below the {min_saving_percent}% floor"
                )
            )

    new_request = dict(request)
    new_request[shape] = updated
    parts = []
    if elided_at:
        values = ", ".join(f"{value:.2f}" for value in trimmed_scores)
        parts.append(
            f"trimmed {len(elided_at)} older tool result(s) with the lowest "
            f"context value ({values})"
        )
    if collapsed:
        parts.append(
            f"collapsed {len(collapsed)} repeated result(s) onto an id already "
            f"in this request"
        )
    return Decision(
        request=new_request,
        elided=len(touched),
        bytes_before=total_before,
        bytes_after=max(0, total_before - saved_total),
        reason="; ".join(parts) + "; originals still in the session and in the store",
        messages=touched,
    )


def prepare_structured(
    texts: Any,
    messages: Any,
    *,
    keep_last: int = DEFAULT_KEEP_LAST,
    min_message_bytes: int = DEFAULT_MIN_MESSAGE_BYTES,
    min_request_bytes: int = DEFAULT_MIN_REQUEST_BYTES,
    max_messages: int = DEFAULT_MAX_MESSAGES,
    head_bytes: int = HEAD_BYTES,
    tail_bytes: int = TAIL_BYTES,
    min_saving_percent: int = 0,
    retain: Any = None,
) -> tuple[list[Any], Decision]:
    """Apply the request policy to results a host hands over part by part.

    ``texts`` is the positional batch the host will write back. ``messages``
    describes the protocol message order and each message's spoken text and
    tool-result indexes::

        [{"role": "assistant",
          "items": [{"type": "text", "text": "..."},
                    {"type": "result", "index": 0}]}]

    A message may instead carry ``text`` plus ``results`` indexes. The helper
    builds an equivalent ``messages`` conversation and delegates to
    :func:`prepare`, so keep-last, byte floors, the savings floor, citation and
    dependency protection, duplicate collapse and retention limits are the same
    policy the Hermes ``llm_request`` stage applies. The rewritten texts are
    returned in the host's original order and container.
    """
    if not isinstance(texts, list):
        return ([], Decision(reason="texts is not a list"))
    if not isinstance(messages, list) or not messages:
        # Backward-compatible payload with no message descriptors: one synthetic
        # protocol message carries every result, and the normal policy applies.
        messages = [{
            "role": "assistant",
            "items": [
                {"type": "result", "index": index}
                for index, value in enumerate(texts) if isinstance(value, str)
            ],
        }]
    synthetic: list[dict[str, Any]] = []
    groups: list[int] = []
    for message_index, message in enumerate(messages):
        if not isinstance(message, dict):
            return (list(texts), Decision(reason="a message is not a mapping"))
        role = message.get("role")
        if not isinstance(role, str) or not role:
            role = "assistant"
        spoken_role = "user" if role == "user" else (
            "system" if role == "system" else "assistant")
        items = message.get("items")
        if not isinstance(items, list):
            items = []
            text = message.get("text")
            if isinstance(text, str) and text:
                items.append({"type": "text", "text": text})
            results = message.get("results")
            if isinstance(results, list):
                items.extend({"type": "result", "index": index}
                             for index in results)
        for entry in items:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == "result":
                index = entry.get("index")
                if (not isinstance(index, int) or isinstance(index, bool)
                        or index < 0 or index >= len(texts)):
                    continue
                value = texts[index]
                if not isinstance(value, str):
                    continue
                synthetic.append({
                    "role": "tool",
                    "content": value,
                    "_group": message_index,
                    "_ref": index,
                })
                groups.append(message_index)
            else:
                text = entry.get("text")
                if isinstance(text, str) and text:
                    synthetic.append({
                        "role": spoken_role,
                        "content": text,
                        "_group": message_index,
                    })
                    groups.append(message_index)
    decision = prepare(
        {"messages": synthetic},
        keep_last=keep_last,
        min_message_bytes=min_message_bytes,
        min_request_bytes=min_request_bytes,
        max_messages=max_messages,
        head_bytes=head_bytes,
        tail_bytes=tail_bytes,
        min_saving_percent=min_saving_percent,
        retain=retain,
        _message_groups=groups,
        _message_count=len(messages),
    )
    rewritten = list(texts)
    if decision.changed and isinstance(decision.request, dict):
        for item in decision.request.get("messages", []):
            if not isinstance(item, dict):
                continue
            index = item.get("_ref")
            value = item.get("content")
            if (isinstance(index, int) and not isinstance(index, bool)
                    and 0 <= index < len(rewritten)
                    and isinstance(value, str)):
                rewritten[index] = value
    return rewritten, decision


def _refusal(request: Any, *, keep_last: int, min_request_bytes: int,
             retain: Any = None, message_count: int | None = None) -> str:
    if not isinstance(request, dict):
        return "the request is not a mapping"
    conversation = _conversation(request)
    if conversation is None:
        return "the request has no message list this adapter models"
    shape, items = conversation
    if any(not isinstance(item, dict) for item in items):
        return "a message is not a mapping"
    count = message_count if message_count is not None else len(items)
    if count <= max(0, keep_last):
        return "the request is short enough that every message is recent"
    total = sum(_content_size(_payload(shape, item)) for item in items)
    if total < max(0, min_request_bytes):
        return f"the request carries {total:,} bytes, under the floor"
    if retain is None and not any(
        _is_result(shape, item) and _has_marker(_payload(shape, item))
        for item in items
    ):
        return "no tool result in this request carries a recoverable marker"
    return ""


def summarise(request: Any, **options: Any) -> dict[str, Any]:
    """A JSON-safe description of what ``prepare`` would do, for a dry run."""
    decision = prepare(request, **options)
    return {
        "changed": decision.changed,
        "elided": decision.elided,
        "bytes_before": decision.bytes_before,
        "bytes_after": decision.bytes_after,
        "saved_bytes": decision.saved_bytes,
        "messages": list(decision.messages),
        "reason": decision.reason,
    }
