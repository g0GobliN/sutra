"""Classification and deterministic compression policies.

Pure functions: no storage, no Hermes imports, no model calls. The plugin
adapter in ``__init__`` adds the original-output store, metrics and wiring.

Design rules, in priority order:

1. Never invent content. Only remove, collapse or elide, and always leave a
   marker saying what was removed, how much, and how to get it back.
2. Never change a payload's own format: a JSON array stays an array, a diff is
   returned byte-identical, a traceback keeps its error end.
3. Fail open. Any unexpected shape, parse error or exception returns the
   original text.
4. Be measurable. Every decision reports bytes in, bytes out, and the rule.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Iterator

from . import config, failure, orchestrator, utf8
from .parsers import (JSON_REPORT_PARSER_NAMES, PARSER_REGISTRY,
                      Limits as ParserLimits)
from .telemetry import get_telemetry

logger = logging.getLogger(__name__)

# --- kinds of payload the classifier can name ------------------------------

KIND_EMPTY = "empty"
KIND_PATCH = "patch"
KIND_JSON = "json"
KIND_TRACEBACK = "traceback"
KIND_TEXT = "text"

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# Any of these anywhere means "this payload contains a patch": protect all of it.
_DIFF_RE = re.compile(r"^(diff --git |--- a/|\+\+\+ b/|@@ )", re.M)
# Hermes' read_file result prefixes every line with ``N|``. A line-numbered
# diff is still a diff and must remain byte-identical.
_LINE_NUMBER_PREFIX_RE = re.compile(r"^\d+\|", re.M)
_TRACEBACK_RE = re.compile(r"^Traceback \(most recent call last\):", re.M)
#: The literal `_TRACEBACK_RE` requires at a line start. `(?m)^` makes the regex
#: try every line, and a 57 kB build log has 1,400 of them with no traceback: 0.883 ms
#: to answer what one substring search answers in 0.018 ms. The regex still decides;
#: this only skips it when the literal cannot be present.
_TRACEBACK_LITERAL = "Traceback (most recent call last):"
# `diff a b` (non-unified) writes change commands like "2c2" plus < / > rows.
_CHANGE_CMD_RE = re.compile(r"^[0-9]+(?:,[0-9]+)?[acd][0-9]+(?:,[0-9]+)?$", re.M)
_LT_RE = re.compile(r"^< ", re.M)
_GT_RE = re.compile(r"^> ", re.M)

_DEFAULT_MAX_BYTES = config.DEFAULT_MAX_BYTES
_DEFAULT_HEAD_BYTES = config.DEFAULT_HEAD_BYTES
_DEFAULT_TAIL_BYTES = config.DEFAULT_TAIL_BYTES
_JSON_MAX_DEPTH = 12
# The largest payload this module will hand to the JSON parser. Nesting is only
# measurable on the parsed value, so a pathological document costs a tree
# proportional to its input before it can be refused; capping the input bounds
# that tree. 1 MiB of `[` is ~524k nested lists — about 34 MB once allocated
# (56 bytes per list object plus its pointer array), measured, not estimated. The
# cap is far above any real tool result (the default budget is 24 KB) and it is a
# deliberate routing change, not an accident: a multi-megabyte document is not
# worth a tree that size, and the text path compresses it without building one.
_JSON_PARSE_MAX_BYTES = 1 << 20
_MAX_INPUT_BYTES = 64 * 1024 * 1024  # refuse to rewrite anything larger
_TRACEBACK_TAIL_MIN = 8_192
_TRACEBACK_HEAD_MAX = 2_048
_MARKER_BUDGET = 1_024  # bytes reserved for markers inside max_bytes
# Lines from an elided middle that are kept because their shape occurs nowhere
# else: a 600-frame traceback differs from itself in exactly one frame, and the
# head and the tail alone cannot show it.
_SALIENT_MAX_BYTES = 1_024
_SALIENT_LINE_BYTES = 400
_SALIENT_LABEL = "[sutra: lines from the elided middle that differ from their neighbours]"
# Appended when a quoted line is too long to show whole. The request-stage
# preview writes the same mark; it is duplicated rather than imported because
# `engine` and `prompt` are sibling stages that import neither each other, and
# the engine runs in hosts that never load the request stage, so it must not
# grow a dependency on it. The mark carries no id= on purpose: it is not
# recoverable, only a statement that the line continues.
CUT_MARK = " [sutra: line cut]"
_SHAPE_RE = re.compile(r"\d+")
# Inside a traceback only a frame is quotable: the first cause of a chained
# traceback is deliberately elided, so arbitrary prose must not leak back in.
# What counts as a failure-locating line outside a traceback: a quoted line is
# only worth the bytes when it tells the caller something broke. The legacy
# pattern is kept for `off` mode so its existing payloads stay byte-identical;
# the wider pattern adds bracketed log levels and Maven's build failure line for
# the optimization modes. Timestamp-prefixed failure levels and `--- FAIL:` name
# a failure directly, so both patterns recognize them.
#: A log timestamp prefix: ISO date/time (with optional zone), time-of-day or
#: syslog month/day time, optionally bracketed, followed by up to three common
#: fields (host, process, pid) before the failure level.
_TIMESTAMP_PREFIX = (
    r"\[?(?:"
    r"[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:[.,][0-9]+)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?"
    r"|[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.,][0-9]+)?"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    r"[ \t]+[0-9]{1,2}[ \t]+[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r")\]?"
)
_LOG_FIELD = r"(?:\[[^\]\n]{1,64}\]|[^ \t\r\n:]{1,64}:?)"
_TIMESTAMP_FAILURE = (
    _TIMESTAMP_PREFIX + r"[ \t]+(?:" + _LOG_FIELD + r"[ \t]+){0,3}"
    r"(?:\[(?:ERROR|FATAL|CRITICAL|PANIC)\](?:\s|:|$)"
    r"|(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b)"
)
_LEGACY_FAILURE_LINE_RE = re.compile(
    r"^\s*(?:(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b"
    r"|(?:E\s{1,4})?AssertionError\b"
    r"|Traceback \(most recent call last\)"
    r"|\S+::\S+\s+FAILED\b"
    r"|--- FAIL:"
    r"|(?:[A-Za-z]:)?[^\s:]{1,256}:[0-9]{1,8}(?::[0-9]{1,6})?: (?:fatal )?error: \S"
    r"|" + _TIMESTAMP_FAILURE + r")",
    re.MULTILINE)
_FAILURE_LINE_RE = re.compile(
    r"^\s*(?:(?:FAILED|ERROR|FATAL|CRITICAL|PANIC)\b"
    r"|\[(?:ERROR|FATAL|CRITICAL|PANIC)\](?:\s|:|$)"
    r"|BUILD FAILURE\b"
    r"|(?:E\s{1,4})?AssertionError\b"
    r"|Traceback \(most recent call last\)"
    r"|\S+::\S+\s+FAILED\b"
    r"|--- FAIL:"
    r"|(?:[A-Za-z]:)?[^\s:]{1,256}:[0-9]{1,8}(?::[0-9]{1,6})?: (?:fatal )?error: \S"
    r"|" + _TIMESTAMP_FAILURE + r")",
    re.MULTILINE)
_TRACEBACK_LINE_RE = re.compile(
    r'(?:File "[^"\n]{1,256}", line \d{1,7}|^\s*at .*\(.*:\d+\)$)',

)

# Lines that identify test-runner or log output without guessing at prose.
# The deeper modes may lower the effective result cap for a payload built from
# these lines, so the check is deliberately line-shaped and requires at least
# two matches: one sentence that happens to mention an error level is not a log.
_TEST_LOG_LINE_RE = re.compile(
    r"""^(?:
        \s*\[?(?:TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|CRITICAL|FATAL)\]?(?:\s|:|$)
      | \s*\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}
      | \s*\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s
      | \s*\[?\d+/\d+\]?\s+\w
      | \s*(?:PASS|FAIL|FAILED|PASSED)\b
      | .*\b\d+\s+(?:passed|failed|skipped)\b.*
      | \s*(?:Test Files|Tests|Test Suites):
      | \s*(?:✓|✕|×|●)\s
      | \s*[.FEsx]{4,}\s*\[\s*\d+%\]
      | .*(?:level|severity)=(?:trace|debug|info|warn|warning|error|critical|fatal)\b
    )""",
    re.MULTILINE | re.VERBOSE,
)
_MAX_FIELD_PATH = config.MAX_FIELD_POINTER  # UTF-8 bytes, shared with recovery
# Characters that cannot be quoted in a marker attribute or the suggested call
# without changing its meaning (quote/backslash), breaking the line or the
# bracketed wrapper (newline, carriage return, right bracket), truncating the
# hint when a caller extracts it (right parenthesis), or confusing a shell
# (NUL). A field with one of these in its pointer is left uncompressed.
_UNQUOTABLE_FIELD_CHARS = frozenset('"\\\n\r])\x00')

_json_items_warned = False


@dataclass(frozen=True)
class Ref:
    """A retained original, as quoted in an elision marker.

    ``field`` is set when the elision happened inside one JSON string field of
    the payload: the byte offsets then belong to that field, not the payload,
    so the marker must not quote them.
    """

    id: str
    ttl_hours: int = 0
    field: str | None = None


@dataclass(frozen=True)
class Classification:
    kind: str
    document: Any = None


@dataclass(frozen=True)
class Limits:
    max_bytes: int
    head_bytes: int
    tail_bytes: int


@dataclass(frozen=True)
class CompressionStats:
    """The typed record of one compression decision.

    What ``engine.compress`` returns: bytes in, bytes out, the rule that
    decided, and the budget verdicts. Dict-style reads (``stats["rule"]``)
    keep working; ``as_dict()`` is the plain-dict view the seam and telemetry
    write.
    """

    original_bytes: int
    compressed_bytes: int
    changed: bool
    rule: str
    omitted_bytes: int
    partial: bool
    fail_open: bool = False
    token_estimate: int | None = None
    budget_exceeded: bool = False
    search_applied: str = ""
    search_saved_bytes: int = 0
    search_mode: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    # --- mapping protocol: dict-style reads keep working ------------------
    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError:
            raise KeyError(key) from None

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return getattr(self, key)
        except AttributeError:
            return default

    def keys(self) -> list[str]:
        return [field.name for field in fields(self)]

    def items(self) -> list[tuple[str, Any]]:
        return [(field.name, getattr(self, field.name)) for field in fields(self)]

    def __iter__(self) -> Iterator[str]:
        return iter(self.keys())

    def __len__(self) -> int:
        return len(self.keys())

    def __contains__(self, key: object) -> bool:
        return key in self.keys()


def config_from_env() -> Limits:
    """The engine's view of the one resolved configuration."""
    cfg = config.resolve()
    return Limits(cfg.max_bytes, cfg.head_bytes, cfg.tail_bytes)


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _load_rust_patch_detector():
    """Import the optional compiled patch detector, or ``None``.

    Prefer checkout builds, then the matching optional native wheel.
    ``SUTRA_RUST_PATCH=0`` forces that path to A/B the implementations.
    """
    if os.environ.get("SUTRA_RUST_PATCH", "1") == "0":
        return None
    init = (
        Path(__file__).resolve().parent
        / "rust"
        / "engine-rs"
        / "python"
        / "engine_rs"
        / "__init__.py"
    )
    if not init.is_file() and __package__:
        from ._native_bindings import installed_init

        init = installed_init("engine")
    if init is None or not init.is_file():
        return None
    artifacts = tuple(init.parent.glob("_native*.so")) + tuple(
        init.parent.glob("_native*.pyd")
    )
    if not artifacts:
        logger.debug("sutra: engine_rs source present but not built; using Python")
        return None
    # A previous load can leave the extension registered under the package
    # name; drop both entries so a rebuilt artifact is the one imported.
    for stale in ("_sutra_engine_rs", "_sutra_engine_rs._native"):
        sys.modules.pop(stale, None)
    spec = importlib.util.spec_from_file_location(
        "_sutra_engine_rs", init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        return None
    sys.modules.pop(spec.name, None)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:  # pragma: no cover - optional accelerator
        sys.modules.pop(spec.name, None)
        logger.debug("sutra: engine_rs unavailable", exc_info=True)
        return None
    return module


_RUST_PATCH = _load_rust_patch_detector()


def _looks_like_patch(text: str) -> bool:
    """True when the payload *is* a patch (or contains one) and must not move."""
    detector = _RUST_PATCH
    if detector is not None:
        try:
            return bool(detector.looks_like_patch(text))
        except BaseException:  # pragma: no cover - optional accelerator
            logger.debug("sutra: engine_rs patch check failed; using Python",
                         exc_info=True)
    return _looks_like_patch_python(text)


def _looks_like_patch_python(text: str) -> bool:
    """Reference implementation of :func:`_looks_like_patch`."""
    candidates = [text]
    unprefixed = _LINE_NUMBER_PREFIX_RE.sub("", text)
    if unprefixed != text:
        candidates.append(unprefixed)
    for candidate in candidates:
        if _DIFF_RE.search(candidate):
            return True
        # Unified diff without git prefixes: the first two non-blank lines are
        # the file headers. `git diff --no-prefix` and plain `diff -u` land here.
        lines = [line for line in candidate.splitlines() if line.strip()][:2]
        if (len(lines) == 2 and lines[0].startswith("--- ")
                and lines[1].startswith("+++ ")):
            return True
        # Plain `diff a b`: a change command plus removed and added rows.
        if (_CHANGE_CMD_RE.search(candidate) and _LT_RE.search(candidate)
                and _GT_RE.search(candidate)):
            return True
    return False


def _json_depth(value: Any, limit: int = _JSON_MAX_DEPTH) -> int:
    """Nesting depth of a parsed document.

    Returns 0 for a scalar, 1 for a container root, and the first depth found
    ``> limit`` when the document nests too deeply — so a caller comparing
    ``> _JSON_MAX_DEPTH`` gets the right answer either way. Uses an explicit
    stack so the check cannot hit the recursion limit a pathological document
    would trigger, and only container children are pushed, so cost tracks
    containers rather than elements. Siblings already on the stack may be
    visited before a deep branch, so this bounds work without promising to stop
    at the first deep node.
    """
    if not isinstance(value, (dict, list)):
        return 0
    stack: list[tuple[Any, int]] = [(value, 1)]
    deepest = 0
    while stack:
        current, depth = stack.pop()
        if depth > deepest:
            deepest = depth
            if deepest > limit:
                return deepest
        child = depth + 1
        # Only containers are pushed: a leaf cannot nest, and pushing every
        # element of a wide document makes this O(elements) instead of
        # O(containers). A 20,000-element array of scalars costs one step.
        source = current.values() if isinstance(current, dict) else current
        stack.extend((item, child) for item in source
                     if isinstance(item, (dict, list)))
    return deepest


def _parse_json_document(text: str) -> Any | None:
    """Return the parsed document if ``text`` is one JSON object/array, else None.

    ``json.loads`` answers: a C parser that rejects a non-JSON payload in
    microseconds. A build log starting with ``[00001/08000]`` is that case — not
    JSON, large, frequent — and it used to cost a Python-level walk over every
    byte before the parser was even tried.

    There is no pre-parse depth scan. Four versions of one were tried and each was
    wrong in a different way: counting brackets inside strings, a regex tokeniser
    that desynchronised on unterminated strings, a filter that dropped the letter
    after a backslash, and a filter that treated a backslash before any dropped
    character as an escape. Deciding nesting from raw bytes means re-implementing
    JSON's string and escape rules exactly, and "nearly exact" is worse than absent:
    it refuses legal documents and misses illegal ones, silently.

    So the parse answers, and `_json_depth` then measures the parsed value — the
    only place nesting can be counted without disagreement. The cost of a
    pathological payload is bounded by `_MAX_INPUT_BYTES` and by the input itself:
    a tree proportional to its input before it can be refused. So the input this
    function will parse is capped at `_JSON_PARSE_MAX_BYTES` (1 MiB): far above any
    real tool result, and small enough that the worst-case tree is tens of
    megabytes.

    That cap is a deliberate routing change: a document between 1 MiB and
    `_MAX_INPUT_BYTES` no longer takes the JSON path. It is not refused — the text
    path compresses it and builds no tree — but a multi-megabyte document is not
    worth the tree, and `test_a_document_between_the_cap_and_64_MiB_takes_the_text_path`
    pins the behaviour rather than leaving it implied.
    """
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    # One cheap prefix check, which is exact by construction: thirteen consecutive
    # openers before any other character mean depth > 12, because no string
    # literal can begin before the first non-opener. It costs at most thirteen
    # characters and cannot misread an escape. It only short-circuits the
    # canonical `[[[[...` shape; everything else is measured after the parse.
    for index, char in enumerate(stripped[: _JSON_MAX_DEPTH + 1]):
        if char not in "{[":
            break
        if index == _JSON_MAX_DEPTH:
            return None
    # A UTF-8 character is at most 4 bytes, so a payload no longer than cap//4
    # characters cannot exceed the byte cap: that answers the common case without
    # encoding. Anything longer is measured exactly, because the constant is a
    # byte bound and a CJK or emoji payload can be short in characters and several
    # megabytes in bytes.
    if len(stripped) > _JSON_PARSE_MAX_BYTES // 4 and len(
            stripped.encode("utf-8", "surrogatepass")) > _JSON_PARSE_MAX_BYTES:
        return None
    try:
        document = json.loads(stripped)
    except (ValueError, TypeError, RecursionError):
        return None
    if _json_depth(document) > _JSON_MAX_DEPTH:
        return None
    return document


def _parses_as_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except (ValueError, TypeError, RecursionError):
        return False


def _looks_like_test_or_log(work: str) -> bool:
    """True when a text payload is shaped like test-runner or log output."""
    detector = _RUST_PATCH
    check = getattr(detector, "looks_like_test_or_log", None) if detector is not None else None
    if check is not None:
        try:
            verdict = check(work)
            if verdict is not None:
                return bool(verdict)
        except Exception:  # pragma: no cover - optional accelerator
            logger.debug("sutra: engine_rs test/log check failed; using Python",
                         exc_info=True)
    return _looks_like_test_or_log_python(work)


def _looks_like_test_or_log_python(work: str) -> bool:
    seen = 0
    for _ in _TEST_LOG_LINE_RE.finditer(work):
        seen += 1
        if seen >= 2:
            return True
    return False


# Parser families whose input is test or build/log output. The CLI table
# parsers (helm, argocd, kubebuilder, ...) are structured documents, not logs;
# a prose payload can falsely match one of their loose detectors, so only
# these families let the adaptive result cap apply.
_ADAPTIVE_PARSER_NAMES = frozenset({
    "tsc", "jest", "vitest", "pytest", "cargo-test", "go-test", "mypy",
    "cargo-check", "go-compiler", "eslint", "npm", "pnpm", "yarn", "docker",
    "node-stack-trace", "junit-xml", "pytest-json", "jest-json",
})


def _is_test_log_parser(parser: Any) -> bool:
    return parser is not None and getattr(parser, "name", "") in _ADAPTIVE_PARSER_NAMES


def utf8_byte_length(text: str) -> int | None:
    """The exact UTF-8 length, or None when ``text`` is not UTF-8 encodable.

    A Python ``str`` can contain a lone surrogate (for example, a JSON client
    can send ``\\ud800``). Encoding that with ``errors="replace"`` invents a
    ``?`` and silently changes the payload. Callers treat ``None`` as a reason
    to return the text untouched.
    """
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return None


def classify(text: str) -> Classification:
    """Name the payload's kind. Conservative: unknown text is ``text``."""
    return _classify_work(strip_ansi(text))


def _classify_work(work: str) -> Classification:
    if not work or not work.strip():
        return Classification(KIND_EMPTY)
    if _looks_like_patch(work):
        return Classification(KIND_PATCH)
    document = _parse_json_document(work)
    if document is not None:
        return Classification(KIND_JSON, document)
    if _TRACEBACK_LITERAL in work and _TRACEBACK_RE.search(work):
        return Classification(KIND_TRACEBACK)
    return Classification(KIND_TEXT)


# --- markers ---------------------------------------------------------------

#: The literal start of every partial marker. Public: `docs/recovery.md`
#: documents the grammar, and a test that pins the marker builds its pattern
#: from this constant rather than re-typing the punctuation.
MARKER_PREFIX = "[sutra: partial · "

def marker_id(ref: Ref | None) -> str | None:
    """The id a marker quotes: exactly the caller's ``Ref`` id.

    Markers name the id they were handed; the engine never mints an id of its
    own for a retained original. ``core._compress_and_store`` relies on that:
    it derives a content-addressed id, compresses once with that ``Ref``, and
    refuses a rewrite whose marker does not quote it.
    """
    return ref.id if ref is not None else None


def _marker_line(omitted: int, reason: str, ref: Ref | None, *, total: int,
                 start: int | None = None, end: int | None = None) -> str:
    """One line the model can act on: what is missing, whether it is stored, how to get it."""
    head = f"{MARKER_PREFIX}{omitted:,} bytes elided ({reason})"
    if ref is None:
        return (head + " · original not retained · re-run the tool with a narrower "
                "query (grep/head/offset) to see the middle]")
    kept = f"original {total:,} B retained"
    if ref.ttl_hours:
        kept += f" {ref.ttl_hours}h"
    # Reads like the documented grammar: "(reason) · field=… · id=…". The
    # scope carries its own separator because it is optional; a missing field
    # must not leave an empty segment behind ("· · id=").
    scope = f' · field="{ref.field}"' if ref.field else ""
    call_scope = f', field="{ref.field}"' if ref.field else ""
    return (head + f"{scope} · id={ref.id} · {kept}"
            f' · retrieve: sutra_restore(id="{ref.id}"{call_scope}, mode="bytes", '
            f"start={start}, end={end})]")


def _limits(max_bytes: int, head_bytes: int, tail_bytes: int,
            reserve: int = _MARKER_BUDGET) -> tuple[int, int]:
    """Clamp head/tail so the whole rewrite, marker included, fits max_bytes.

    When the configured head and tail together exceed the budget they are scaled
    down proportionally rather than letting the head consume all of it: the end
    of a log is usually the part that says what happened.

    ``reserve`` is the room left for the marker. One document splits its budget
    between several fields, so each field passes the share its own marker gets.
    """
    budget = max_bytes - max(0, reserve)
    if budget < 64:
        return 0, 0
    head = max(0, int(head_bytes))
    tail = max(0, int(tail_bytes))
    if head + tail <= budget:
        return head, tail
    configured = head + tail
    scaled_head = int(budget * head / configured)
    scaled_tail = budget - scaled_head
    return scaled_head, scaled_tail


def _traceback_limits(max_bytes: int, head_bytes: int, tail_bytes: int,
                      reserve: int = _MARKER_BUDGET) -> tuple[int, int]:
    """The error end is the point of a traceback: keep at least 1 KiB of it."""
    budget = max_bytes - max(0, reserve)
    if budget < 64:
        return 0, 0
    # Leave a slice for the head: the lines quoted from the elided middle are
    # paid out of it, and a traceback whose head is empty has nowhere to show
    # the frame that differs from its neighbours.
    reserve_head = min(512, budget // 4)
    tail = min(max(tail_bytes, _TRACEBACK_TAIL_MIN), budget - reserve_head)
    if tail < 1_024:
        tail = min(1_024, max(0, budget - reserve_head))
    head = max(0, min(head_bytes, _TRACEBACK_HEAD_MAX, budget - tail))
    return head, tail


# --- plain text ------------------------------------------------------------

# `str.splitlines()` (what sutra_restore uses) breaks on these; `io.StringIO`
# (what collapse_repeats iterates) breaks only on "\n". A line number is only
# quoted when the two views agree.
_EXOTIC_LINE_BREAKS = frozenset("\v\f\x1c\x1d\x1e\x85\u2028\u2029")
_LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
_LONE_CR_RE = re.compile(r"\r(?!\n)")
# Bytes that split lines for `str.splitlines()` but not for `io.StringIO`.
# The fast path needs none of them before the fragment, or it must decode.
_BYTES_NOT_ONLY_NEWLINE_RE = re.compile(
    rb"[\x0b\x0c\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]|\r(?!\n)")


def _line_numbers_addressable(text: str) -> bool:
    """True when a line number in ``text`` means the same line to restore."""
    if _EXOTIC_LINE_BREAKS.intersection(text):
        return False
    return _LONE_CR_RE.search(text) is None


def _line_base(raw: bytes, offset: int) -> int:
    """0-based line number of the line containing byte ``offset``.

    With only LF/CRLF breaks, each byte of ``\n`` before the offset is one
    complete line, so no decode of the omitted middle is needed. Exotic breaks
    (form feed, NEL, U+2028, a lone CR) make the prefix's `splitlines()` count
    the only correct one, and are rare enough to pay for.
    """
    if offset <= 0:
        return 0
    if _BYTES_NOT_ONLY_NEWLINE_RE.search(raw, 0, offset) is None:
        return raw.count(b"\n", 0, offset)
    prefix = raw[:offset].decode("utf-8", "replace")
    count = len(prefix.splitlines())
    return count if prefix[-1] in _LINE_BREAKS else count - 1


def _parser_summary_marker(omitted: int, ref: Ref, *, total: int) -> str:
    """Marker for a structure-aware parser summary.

    A parser keeps the operationally important lines and drops the rest, so it
    has no byte range to quote. The whole original is still retained under
    ``ref.id``; ``mode="full"`` is the useful first request, and recovery asks
    for ranges when the original is above the response cap.
    """
    kept = f"original {total:,} B retained"
    if ref.ttl_hours:
        kept += f" {ref.ttl_hours}h"
    scope = f' · field="{ref.field}"' if ref.field else ""
    call_scope = f', field="{ref.field}"' if ref.field else ""
    return (f"[sutra: partial · {omitted:,} bytes summarised (parser){scope}"
            f" · id={ref.id} · {kept}"
            f' · retrieve: sutra_restore(id="{ref.id}"{call_scope}, mode="full")]')


def _dedupe_marker(count: int, ref: Ref | None, line_no: int | None = None) -> str:
    """One marker for a run of removed identical lines.

    ``line_no`` is the first omitted line in the retained scope (1-based), so
    the hint asks for exactly the omitted range in ``mode=lines``; ``end`` is
    inclusive, matching that mode. Line numbers are the one locator that
    survives ANSI stripping and does not need an offset into a re-encoded
    document.

    When the scope's line breaks are not addressable, the marker says so and
    quotes no call: a hint that cannot point at the omitted bytes is worse than
    a plain statement that they cannot be paged by line.
    """
    if ref is None:
        return f"[sutra: {count:,} more identical line(s) omitted]"
    field = f' · field="{ref.field}"' if ref.field else ""
    if line_no is not None:
        call_scope = f', field="{ref.field}"' if ref.field else ""
        return (f"[sutra: {count:,} identical line(s) omitted{field} · id={ref.id}"
                f' · retrieve: sutra_restore(id="{ref.id}"{call_scope}, '
                f'mode="lines", start={line_no}, end={line_no + count - 1})]')
    return (f"[sutra: {count:,} identical line(s) omitted{field} · id={ref.id}"
            f" · the omitted lines cannot be addressed by line number in this "
            f"result]")


def collapse_repeats(text: str, keep: int = 2, ref: Ref | None = None,
                     line_base: int = 0, line_numbers: bool = True) -> str:
    """Collapse runs of identical consecutive lines, keeping ``keep`` of them.

    Line terminators (LF, CRLF, or none on the last line) are preserved: only
    whole lines are removed and the marker is inserted on its own line.

    ``line_base`` is the 0-based line number at which ``text`` starts in the
    scope the marker's id refers to: 0 for a whole result or a JSON field, the
    preceding line count for a tail fragment. It only affects the hint.
    """
    keep = max(1, keep)
    if not text:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    out: list[str] = []
    run_line: str | None = None
    run_len = 0
    run_term = nl
    run_start = 0
    line_no = 0
    addressable = (ref is not None and line_numbers
                   and _line_numbers_addressable(text))
    for line in io.StringIO(text):
        line_no += 1
        body = line.rstrip("\r\n")
        term = line[len(body):]
        if body == run_line:
            run_len += 1
            run_term = term or run_term
            if run_len <= keep:
                out.append(line)
            continue
        if run_line is not None and run_len > keep:
            first = line_base + run_start + keep if addressable else None
            out.append(_dedupe_marker(run_len - keep, ref, first) + run_term)
        run_line, run_len = body, 1
        run_start = line_no
        run_term = term or nl
        out.append(line)
    if run_line is not None and run_len > keep:
        first = line_base + run_start + keep if addressable else None
        out.append(_dedupe_marker(run_len - keep, ref, first) + run_term)
    return "".join(out)


def _shape(line: str) -> str:
    """The line with its numbers blanked, so repeated frames share one key."""
    return _SHAPE_RE.sub("#", line.strip())[:160]


def _cut_line(line: str) -> str:
    """``line`` whole, or as much of it as fits followed by :data:`CUT_MARK`.

    Rarity is decided on ``line[:_SALIENT_LINE_BYTES]`` and the mark is appended
    after that fragment, so marking a line cannot change its shape key: the
    quoted bytes before the mark are exactly the ones the key was computed on.
    """
    if len(line) <= _SALIENT_LINE_BYTES:
        return line
    head = line[:_SALIENT_LINE_BYTES]
    if head.endswith(CUT_MARK):
        # Content that already ends with the mark would read as two cuts.
        return head
    return head + CUT_MARK


def _salient_middle(body: str, *, limit: int,
        pattern: re.Pattern[str] | None = None,
        suppressed: bool = False) -> str:
    """Lines from an elided middle whose shape occurs nowhere else, best first.

    Outside a traceback only failure-shaped lines are candidates. ``suppressed``
    says the visible tail already ends in a failure line, the terminal error a
    reader would look for; quoting a second one would spend head bytes on what
    is already on screen, and the elided copy stays recoverable through the
    marker. A tail that merely mentions a failure somewhere inside it is not
    that case. The caller pays for these bytes out of the head, so the rewrite
    keeps its size and charges each line's emitted length, mark included.

    A line longer than :data:`_SALIENT_LINE_BYTES` is quoted up to that bound
    and then marked with :data:`CUT_MARK`, so a short quote never reads as a
    whole line. Rarity is judged on the same bounded fragment as before the
    mark existed, so the mark cannot move a line into or out of the rare set.
    """
    if limit <= 0 or not body or suppressed:
        return ""
    if pattern is None:
        pattern = _FAILURE_LINE_RE
    matched = [(line, line[:_SALIENT_LINE_BYTES])
               for line in body.splitlines()
               if line.strip() and pattern.search(line)]
    if not matched:
        return ""
    counts: dict[str, int] = {}
    for _, head in matched:
        key = _shape(head)
        counts[key] = counts.get(key, 0) + 1
    rare = [line for line, head in matched if counts[_shape(head)] == 1]
    if not rare:
        return ""
    kept: list[str] = []
    total = 0
    for line in rare:
        shown = _cut_line(line)
        cost = len(shown.encode("utf-8", "replace")) + 1
        if total + cost > limit:
            break
        kept.append(shown)
        total += cost
    return "\n".join(kept)


def _load_rust_elide():
    """Import the optional compiled elision helpers, or ``None``.

    Prefer checkout builds, then the matching optional native wheel.
    ``SUTRA_RUST_ELIDE=0`` forces that path to A/B the implementations. The
    compiled helper declines any payload it cannot reproduce byte for byte and
    the caller then falls through to the Python implementation.
    """
    if os.environ.get("SUTRA_RUST_ELIDE", "1") == "0":
        return None
    init = (
        Path(__file__).resolve().parent
        / "rust"
        / "core-rs"
        / "python"
        / "core_rs"
        / "__init__.py"
    )
    if not init.is_file() and __package__:
        from ._native_bindings import installed_init

        init = installed_init("core")
    if init is None or not init.is_file():
        return None
    artifacts = tuple(init.parent.glob("_native*.so")) + tuple(
        init.parent.glob("_native*.pyd")
    )
    if not artifacts:
        logger.debug("sutra: core_rs source present but not built; using Python")
        return None
    spec = importlib.util.spec_from_file_location(
        "_sutra_core_rs", init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        return None
    sys.modules.pop(spec.name, None)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:  # pragma: no cover - a broken build must not break sutra
        sys.modules.pop(spec.name, None)
        logger.debug("sutra: core_rs present but unusable; using Python",
                     exc_info=True)
        return None
    # The package needs its own entry only while it imports `_native`; after
    # that the reference lives in `_RUST_ELIDE`, and keeping it registered
    # would let a stale module shadow a rebuilt extension in the next process
    # or in tests that reload `engine`.
    sys.modules.pop(spec.name, None)
    return module


_RUST_ELIDE = _load_rust_elide()

def _failure_line_re(widen_failures: bool) -> re.Pattern[str]:
    return _FAILURE_LINE_RE if widen_failures else _LEGACY_FAILURE_LINE_RE


def _elide_middle(text: str, head_bytes: int, tail_bytes: int, reason: str,
        ref: Ref | None = None, *,
        pattern: re.Pattern[str] | None = None,
        widen_failures: bool = True) -> tuple[str, int, bool]:
    """Keep the start and the end, replacing the middle with a marker.

    Uses the compiled helper for the plain case and the Python implementation
    for everything else: a traceback passes ``pattern`` (salient lines), and
    the helper itself declines repeated neighbour lines and exotic breaks.
    ``widen_failures`` is false in `off` mode so its output stays identical to
    the historical pattern.
    """
    if pattern is None and _RUST_ELIDE is not None:
        try:
            result = _RUST_ELIDE.elide_middle(
                text, head_bytes, tail_bytes, reason,
                ref.id if ref is not None else None,
                ref.field if ref is not None else None,
                ref.ttl_hours if ref is not None else 0,
                widen_failures=widen_failures,
            )
        except Exception:  # pragma: no cover - fail open to the Python path
            logger.debug("sutra: core_rs elision failed; using Python",
                         exc_info=True)
            result = None
        if result is not None:
            return result[0], result[1], result[2]
    return _elide_middle_python(
        text, head_bytes, tail_bytes, reason, ref, pattern=pattern,
        widen_failures=widen_failures)


def _elide_middle_python(text: str, head_bytes: int, tail_bytes: int, reason: str,
        ref: Ref | None = None, *,
        pattern: re.Pattern[str] | None = None,
        widen_failures: bool = True) -> tuple[str, int, bool]:
    """Keep the start and the end, replace the middle with an explicit marker.

    The slicing happens on ``text`` itself, so the byte offsets in the marker
    always address the bytes that were stored — never a normalised copy.
    ANSI stripping and repeat collapsing are applied to the kept head and tail
    only, after the offsets are fixed.

    Returns ``(new_text, omitted_bytes, deduped)``; ``(text, 0, False)`` when
    there is nothing to elide. Cuts prefer a line boundary and are moved to the
    nearest UTF-8 boundary, so the visible head is exactly the bytes before
    ``start`` and the visible tail is exactly the bytes from ``end`` on.
    """
    raw = text.encode("utf-8", "replace")
    head_bytes = max(0, head_bytes)
    tail_bytes = max(0, tail_bytes)
    if head_bytes + tail_bytes <= 0 or len(raw) <= head_bytes + tail_bytes:
        return text, 0, False
    head_raw = raw[:utf8.end_at_or_before(raw, head_bytes)]
    tail_start = (utf8.start_at_or_after(raw, len(raw) - tail_bytes)
                  if tail_bytes else len(raw))
    tail_raw = raw[tail_start:]
    cut = head_raw.rfind(b"\n")
    if cut >= len(head_raw) // 2:
        head_raw = head_raw[:cut + 1]
    if tail_raw:
        first_newline = tail_raw.find(b"\n")
        if 0 < first_newline <= len(tail_raw) // 2:
            tail_raw = tail_raw[first_newline + 1:]
    middle_text = raw[len(head_raw):len(raw) - len(tail_raw)
        if tail_raw else len(raw)].decode("utf-8", "replace")
    failure_re = _failure_line_re(widen_failures)
    suppressed = False
    if pattern is None and tail_raw:
        tail_lines = [line for line in strip_ansi(
            tail_raw.decode("utf-8", "replace")).splitlines() if line.strip()]
        last = tail_lines[-1].strip() if tail_lines else ""
        # A one-line tail may be the fragment of a longer line cut by the byte
        # budget, not a complete terminal error, so it never suppresses.
        suppressed = len(tail_lines) >= 2 and bool(last) and bool(
            failure_re.search(last)) and not (
            last.startswith("Traceback (most recent call last)"))
    salient = _salient_middle(
        middle_text,
        limit=min(_SALIENT_MAX_BYTES, max(0, len(head_raw) // 2)),
        pattern=pattern if pattern is not None else failure_re,
        suppressed=suppressed,
    )
    salient_part = ""
    if salient:
        paid = len(salient.encode("utf-8", "replace")) + len(_SALIENT_LABEL) + 1
        shrunk = head_raw[:utf8.end_at_or_before(head_raw, max(0, len(head_raw) - paid))]
        line_cut = shrunk.rfind(b"\n")
        if line_cut > 0:
            shrunk = shrunk[:line_cut + 1]
        if shrunk:
            head_raw = shrunk
            salient_part = f"{_SALIENT_LABEL}\n{salient}\n"
        else:
            salient = ""
    omitted = len(raw) - len(head_raw) - len(tail_raw)
    if omitted <= 0:
        return text, 0, False
    start = len(head_raw)
    end = len(raw) - len(tail_raw)
    # Both sides are character-aligned, so this decode drops nothing. It is
    # strict on purpose: silently ignoring bytes is the bug being prevented.
    head = head_raw.decode("utf-8")
    tail = tail_raw.decode("utf-8")
    clean_head_text = strip_ansi(head)
    clean_head = collapse_repeats(clean_head_text, ref=ref, line_base=0)
    # A tail fragment can start inside a line, or between the two bytes of a
    # CRLF. Line numbers inside it are offset by the lines already complete in
    # the original; a fragment that starts with a break would add a line that
    # restore does not count, so it still collapses but quotes no line hint.
    clean_tail_text = strip_ansi(tail)
    tail_ok = bool(clean_tail_text) and clean_tail_text[0] not in _LINE_BREAKS
    clean_tail = collapse_repeats(clean_tail_text, ref=ref,
                                  line_base=_line_base(raw, end),
                                  line_numbers=tail_ok)
    deduped = clean_head != head or clean_tail != tail
    nl = "\r\n" if head_raw.endswith(b"\r\n") else "\n"
    line = _marker_line(omitted, reason, ref, total=len(raw), start=start, end=end)
    sep_before = "" if not clean_head or clean_head.endswith("\n") else nl
    sep_after = "" if not clean_tail or clean_tail.startswith("\n") else nl
    return (f"{clean_head}{sep_before}{line}{sep_after}{salient_part}{clean_tail}",
            omitted, deduped)


# --- JSON documents --------------------------------------------------------

def _field_path(path: str, key: Any, index: int | None = None) -> str | None:
    """The JSON pointer for one string field, e.g. ``/items/3/log``.

    Returns None when that pointer cannot be quoted faithfully in a marker:
    it would exceed the pointer budget, or a key contains a character that
    would change what the marker says. Callers leave such a field alone rather
    than emit a pointer recovery cannot resolve.
    """
    segment = str(index) if index is not None else str(key)
    segment = segment.replace("~", "~0").replace("/", "~1")
    new = f"{path}/{segment}"
    if len(new.encode("utf-8")) > _MAX_FIELD_PATH:
        return None
    if any(char in _UNQUOTABLE_FIELD_CHARS for char in new):
        return None
    return new


def _compact_json(value: Any, text: str, ref: Ref | None, max_bytes: int
        ) -> tuple[str | None, dict[str, Any]]:
    """Render one document without its pretty-print whitespace.

    A pretty-printed document spends a third of its bytes on indentation and
    newlines that no JSON reader needs. Dropping them is a representation
    change, not an information loss: the decoded value is identical, the
    top-level type is unchanged, and the result re-parses.

    Returns ``(rewritten, stats)``; ``(None, {})`` means "leave it alone",
    which is what a caller gets when the compact form is not smaller, cannot be
    encoded, or does not fit the cap. A document that already is compact never
    reaches here with a win, so the `json-kept` rule keeps meaning "nothing safe
    was available".

    The budget is a refusal condition after all: this runs only after the field
    path declined, but a compact form that is still over `max_bytes` is declined
    like any other rewrite that does not fit. A document that is mostly
    indentation and small enough after compaction is the case this exists for; a
    document whose strings alone exceed the cap keeps its original bytes.
    """
    # No recovery entry is needed or offered: the decoded document is
    # unchanged, so nothing is lost and the caller can re-serialize itself.
    # ``ref`` is deliberately ignored — a rewrite that omits nothing must not
    # quote an id, and quoting one would promise a recovery it does not need.
    del ref
    try:
        # The separators are Python's own: a reader that greps the text for
        # ``"id": 4`` still finds it, which is what keeps this a whitespace
        # change and not a spelling change.
        # ``allow_nan=False`` is the difference between a document and an
        # almost-document: Python writes ``Infinity`` for a float that overflowed
        # the parse, and its own reader accepts that back while every other JSON
        # reader rejects it. Refusing here leaves such a document alone.
        encoded = json.dumps(
            value, ensure_ascii=False, separators=(", ", ": "), allow_nan=False)
        # A decoded document can carry a lone surrogate, which ``json.dumps``
        # wrote into ``encoded`` happily and this module then cannot measure.
        # Declining keeps a half-written, unmeasurable rewrite from becoming the
        # output; the caller keeps the original bytes instead.
        compact_bytes = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, UnicodeEncodeError):
        return None, {}
    # Same basis on both sides: the input is a str, so ``replace`` would be a
    # no-op that only makes the comparison look safer than it is. An input that
    # cannot be measured is not one this rewrite can be shown to shorten.
    try:
        original_bytes = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return None, {}
    if compact_bytes >= original_bytes:
        return None, {}
    # The cap binds here as it does on every other branch of `compress`: a
    # document that is still over it keeps its original bytes.
    if compact_bytes > max_bytes:
        return None, {}
    return encoded, {
        "compressed_bytes": compact_bytes,
        "changed": True,
        "rule": "json-compact",
        "omitted_bytes": 0,
        "partial": False,
    }



def _count_json_strings(value: Any, depth: int = 0) -> int:
    """How many string fields are big enough to be worth compressing.

    Used to share one document budget between the fields, so a document with
    five large fields cannot spend the whole allowance on each of them.
    """
    if depth > _JSON_MAX_DEPTH:
        return 0
    if isinstance(value, str):
        return 1 if len(value) > 256 else 0
    if isinstance(value, list):
        return sum(_count_json_strings(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return sum(_count_json_strings(item, depth + 1) for item in value.values())
    return 0


def _json_field_marker_floors(ref: Ref | None) -> tuple[int, int]:
    """Smallest markers a rewritten field can carry, in bytes.

    Returns ``(without_repeats, with_repeats)`` for the precheck below: a
    field rewrite can never be shorter than its marker, and the shortest
    pointer is one byte (``/`` for an empty object key). Dedupe markers are
    shorter but need line breaks in the field, so they only lower the bound
    for text that has one. A ref-scoped marker is longer than an unscoped one,
    so accounting for the supplied ref stays safe either way.
    """
    field_ref = Ref(ref.id, ref.ttl_hours, field="/") if ref else None
    markers = [
        len(_marker_line(
            0, "large output", field_ref, total=0, start=0, end=0)),
    ]
    if field_ref is not None:
        markers.append(len(_parser_summary_marker(1, field_ref, total=1)))
    without_repeats = min(markers)
    with_repeats = min(without_repeats, len(_dedupe_marker(1, field_ref)))
    return without_repeats, with_repeats


def _json_fields_lower_bound(value: Any, *, share: int, max_bytes: int,
                             relaxed: bool, marker_floors: tuple[int, int],
                             depth: int = 0) -> tuple[int, int] | None:
    """Lower bound on one encoded document's bytes after a field rewrite.

    Returns ``(original_string_token_bytes, lower_bound_string_bytes)`` for
    the JSON string values in ``value``, or ``None`` when the subtree cannot
    be measured and the caller should not skip the field path. Every string
    keeps its encoded token bytes unless it is eligible for the field path, in
    which case a rewrite can shrink it no further than the shortest possible
    marker. The caller subtracts the original tokens from the compact document
    size to get the unchanged skeleton and adds the lower-bound tokens; if
    that sum still exceeds the cap, no field rewrite can fit and the recursive
    compressor can be skipped altogether.
    """
    if depth > _JSON_MAX_DEPTH:
        try:
            encoded = json.dumps(value, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError):
            return None
        return len(encoded), len(encoded)
    if isinstance(value, str):
        try:
            token = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            byte_len = len(value.encode("utf-8"))
        except (TypeError, ValueError, UnicodeEncodeError):
            return None
        if relaxed:
            # The smallest share the retry loop can reach is 256, so a field
            # that could become eligible in a later attempt counts here too.
            eligible = len(value) * 4 > min(share, 256)
        else:
            eligible = len(value) > max_bytes // 4
        if not eligible:
            return token, token
        # A field at or below the share can be rewritten by the lossless search
        # pass without a marker, and a JSON-shaped field can be compacted
        # without one; both lower its possible output to zero here.
        if byte_len <= share or value.lstrip()[:1] in "{[":
            return token, 0
        floor = (marker_floors[1] if "\n" in value or "\r" in value
                 else marker_floors[0])
        return token, min(token, floor)
    if isinstance(value, list):
        tokens = lower = 0
        for item in value:
            found = _json_fields_lower_bound(
                item, share=share, max_bytes=max_bytes, relaxed=relaxed,
                marker_floors=marker_floors, depth=depth + 1)
            if found is None:
                return None
            tokens += found[0]
            lower += found[1]
        return tokens, lower
    if isinstance(value, dict):
        tokens = lower = 0
        for item in value.values():
            found = _json_fields_lower_bound(
                item, share=share, max_bytes=max_bytes, relaxed=relaxed,
                marker_floors=marker_floors, depth=depth + 1)
            if found is None:
                return None
            tokens += found[0]
            lower += found[1]
        return tokens, lower
    return 0, 0


def _json_field_path_can_fit(document: Any, *, share: int, max_bytes: int,
                             relaxed: bool, ref: Ref | None) -> bool:
    """False when even an ideal field rewrite would still exceed ``max_bytes``."""
    try:
        compact = len(json.dumps(document, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, UnicodeEncodeError):
        return True
    found = _json_fields_lower_bound(
        document, share=share, max_bytes=max_bytes, relaxed=relaxed,
        marker_floors=_json_field_marker_floors(ref))
    if found is None:
        return True
    tokens, lower_tokens = found
    skeleton = compact - tokens
    return skeleton + lower_tokens <= max_bytes


def _compress_json_values(value: Any, depth: int = 0, path: str = "",
                          ref: Ref | None = None,
                          max_bytes: int = _DEFAULT_MAX_BYTES,
                          field_budget: int | None = None,
                          marker_reserve: int = _MARKER_BUDGET,
                          relaxed: bool = False) -> tuple[
                              Any, int, int, bool, tuple[str, ...], int]:
    """Compress the string fields of a decoded document, preserving its shape.

    Returns ``(new_value, original_bytes, compressed_bytes, changed,
    search_applied, search_saved_bytes)``. Only strings are rewritten; every
    other type comes back untouched. Strings that cannot exceed the threshold
    are skipped without a second classification pass, which keeps a 10,000-field
    document cheap to inspect.

    The search layer runs on each decoded field, where prose is visible as
    prose; its names and savings are collected here so the outer document
    record does not lose them.

    ``field_budget`` caps each individual field. It is the document's
    ``max_bytes`` share for one field, not the whole budget: compressing every
    field to the full limit would blow the limit on a multi-field document.

    In active modes the skip threshold compares the field's worst-case UTF-8
    length (four bytes per character) against that field budget. Off mode
    keeps the historical whole-document threshold so its output is unchanged.
    """
    budget = max_bytes if field_budget is None else max(64, int(field_budget))
    if depth > _JSON_MAX_DEPTH:
        return value, 0, 0, False, (), 0
    if isinstance(value, str):
        if relaxed:
            # Four bytes per character is the worst case, so a field whose
            # worst-case length fits its own budget cannot be shortened.
            if len(value) * 4 <= budget:
                return value, 0, 0, False, (), 0
        elif len(value) <= max_bytes // 4:
            return value, 0, 0, False, (), 0
        if ref and not path:  # the document root itself: nothing to scope to
            return value, 0, 0, False, (), 0
        field_ref = Ref(ref.id, ref.ttl_hours, field=path) if ref else None
        out, stats = compress(value, max_bytes=budget, head_bytes=budget // 2,
                              tail_bytes=budget // 4, ref=field_ref,
                              marker_reserve=marker_reserve)
        applied = (stats["search_applied"],) if stats.get("search_applied") else ()
        saved = int(stats.get("search_saved_bytes") or 0)
        if stats["changed"]:
            return (out, stats["original_bytes"], stats["compressed_bytes"],
                    True, applied, saved)
        return value, 0, 0, False, applied, saved
    if isinstance(value, list):
        items: list[Any] = []
        original = compressed = 0
        changed = False
        names: list[str] = []
        search_saved = 0
        for index, item in enumerate(value):
            # Paths are computed on both passes (ref present or not), so the
            # fields skipped as unrepresentable are the same fields both times.
            child = _field_path(path, None, index)
            if child is None:  # pointer not representable: leave this field alone
                items.append(item)
                continue
            new, orig, comp, did, applied, saved = _compress_json_values(
                item, depth + 1, child, ref, max_bytes, field_budget,
                marker_reserve, relaxed)
            items.append(new)
            original += orig
            compressed += comp
            changed = changed or did
            names.extend(applied)
            search_saved += saved
        return (items if changed else value), original, compressed, changed, tuple(names), search_saved
    if isinstance(value, dict):
        out_map: dict[Any, Any] = {}
        original = compressed = 0
        changed = False
        names: list[str] = []
        search_saved = 0
        for key, item in value.items():
            child = _field_path(path, key)
            if child is None:  # pointer not representable: leave this field alone
                out_map[key] = item
                continue
            new, orig, comp, did, applied, saved = _compress_json_values(
                item, depth + 1, child, ref, max_bytes, field_budget,
                marker_reserve, relaxed)
            out_map[key] = new
            original += orig
            compressed += comp
            changed = changed or did
            names.extend(applied)
            search_saved += saved
        return (out_map if changed else value), original, compressed, changed, tuple(names), search_saved
    return value, 0, 0, False, (), 0


# --- policies --------------------------------------------------------------

def _run_parser(parser: Any, text: str, *, max_bytes: int, head_bytes: int,
                tail_bytes: int, widen_failures: bool, ref: Ref | None,
                original_bytes: int) -> tuple[str, dict[str, Any]] | None:
    """Run one parser and apply the marker/cap rules; ``None`` falls through."""
    legacy_off = not widen_failures
    work_limit = max_bytes
    for attempt in range(3):
        try:
            result = parser.compress(text, ParserLimits(
                max_bytes=max(64, work_limit), head_bytes=head_bytes,
                tail_bytes=tail_bytes, widen_failures=widen_failures,
                ref_id=ref.id if ref is not None else None,
                ttl_hours=ref.ttl_hours if ref is not None else 0))
        except Exception:  # fail open: parser trouble never breaks output
            logger.exception("sutra: parser %r failed; falling through",
                             parser.name)
            result = None
        if result is None or result.text == text:
            return None
        out = result.text
        # Format preservation: an original JSON document must stay JSON unless
        # a structured test-report parser is deliberately summarising it.
        if (_parses_as_json(text) and not _parses_as_json(out)
                and not getattr(parser, "handles_json_reports", False)):
            logger.debug("sutra: parser %r changed JSON shape; "
                         "keeping original", parser.name)
            return None
        ob = len(out.encode("utf-8", "replace"))
        marker_added = False
        if getattr(result, "marker_embedded", False):
            if not legacy_off and ob > max_bytes:
                return None
            marker_added = True
        elif ref is not None and not _parses_as_json(text):
            marker = _parser_summary_marker(
                max(0, original_bytes - ob), ref, total=original_bytes)
            candidate = out.rstrip("\r\n") + "\n" + marker + "\n"
            candidate_bytes = len(candidate.encode("utf-8"))
            if legacy_off:
                if candidate_bytes < original_bytes:
                    out, ob = candidate, candidate_bytes
                    marker_added = True
            elif candidate_bytes > max_bytes:
                if attempt < 2 and work_limit > 256:
                    overflow = candidate_bytes - max_bytes
                    next_limit = max(64, work_limit - overflow - 16)
                    if next_limit < work_limit:
                        work_limit = next_limit
                        continue
                return None
            elif candidate_bytes < original_bytes:
                out, ob = candidate, candidate_bytes
                marker_added = True
        if legacy_off or marker_added or ref is None or _parses_as_json(text):
            return out, {
                "compressed_bytes": ob,
                "changed": True,
                "rule": f"parser:{parser.name}",
                "omitted_bytes": max(0, original_bytes - ob),
                "partial": True,
            }
        return None
    return None


def _allows_json_summary(rule: str) -> bool:
    return (rule.startswith("parser:")
            and rule[len("parser:"):] in JSON_REPORT_PARSER_NAMES)


def _compress_impl(text: str, *, max_bytes: int | None = None, head_bytes: int | None = None,
                   tail_bytes: int | None = None, json_items: int | None = None,
                   ref: Ref | None = None, marker_reserve: int | None = None,
                   cfg: config.Config | None = None) -> tuple[str, dict[str, Any]]:
    """Compress one tool result. Returns ``(possibly new text, stats)``."""
    cfg = cfg or config.resolve()
    if max_bytes is None:
        max_bytes = cfg.max_bytes
    if head_bytes is None:
        head_bytes = cfg.head_bytes
    if tail_bytes is None:
        tail_bytes = cfg.tail_bytes
    max_bytes = max(1, int(max_bytes))
    head_bytes = max(0, int(head_bytes))
    tail_bytes = max(0, int(tail_bytes))
    reserve = _MARKER_BUDGET if marker_reserve is None else max(0, int(marker_reserve))
    if json_items or cfg.json_items:
        _warn_json_items_retired()

    # A token budget is an advisory ceiling on estimated tokens: convert it
    # to bytes conservatively and let the normal head/tail split honour it.
    token_estimate = config.estimated_tokens(text, cfg.tokenizer)
    token_budget = cfg.max_tokens
    if token_budget is not None:
        max_bytes = min(max_bytes, token_budget * config.BYTES_PER_TOKEN_ESTIMATE)

    original_bytes = len(text.encode("utf-8", "replace"))
    stats: dict[str, Any] = {
        "original_bytes": original_bytes,
        "compressed_bytes": original_bytes,
        "changed": False,
        "rule": "none",
        "omitted_bytes": 0,
        "partial": False,
        "token_estimate": token_estimate,
        "budget_exceeded": token_budget is not None and token_estimate > token_budget,
    }
    mode_policy = cfg.mode_policy
    adaptive_cap = mode_policy.adaptive_result_cap
    widen_failures = mode_policy.enhanced_parsers
    adaptive_used = False
    work: str | None = None
    cls: Classification | None = None
    parser = None
    parser_checked = False

    if original_bytes <= max_bytes:
        # In a deeper mode, a test/log payload between the mode's adaptive cap
        # and the configured cap is still eligible for recoverable trimming.
        # JSON, patches, tracebacks and ordinary prose keep the old inclusive
        # threshold untouched.
        if adaptive_cap is None or original_bytes <= adaptive_cap:
            return text, stats
        work = strip_ansi(text)
        cls = _classify_work(work)
        if cls.kind != KIND_TEXT:
            return text, stats
        parser = PARSER_REGISTRY.find(text, mode_active=widen_failures)
        parser_checked = True
        if not _is_test_log_parser(parser) and not _looks_like_test_or_log(work):
            return text, stats
        max_bytes = min(max_bytes, adaptive_cap)
        adaptive_used = True
        if original_bytes <= max_bytes:
            return text, stats
    if original_bytes > _MAX_INPUT_BYTES:
        stats["rule"] = "too-large-kept"
        return text, stats

    if work is None:
        work = strip_ansi(text)
        cls = _classify_work(work)
    if (adaptive_cap is not None and adaptive_cap < max_bytes
            and cls.kind == KIND_TEXT):
        if not parser_checked:
            parser = PARSER_REGISTRY.find(text, mode_active=widen_failures)
            parser_checked = True
        if _is_test_log_parser(parser) or _looks_like_test_or_log(work):
            max_bytes = adaptive_cap
            adaptive_used = True

    if adaptive_used:
        # The default 1 KiB marker reserve is as large as the beast cap; leave
        # room for the preview beside a real recovery marker instead.
        reserve = min(reserve, max(256, max_bytes // 2))

    if cls.kind in {KIND_EMPTY, KIND_PATCH}:
        stats["rule"] = "diff-kept" if cls.kind == KIND_PATCH else "empty-kept"
        return text, stats

    if cls.kind == KIND_JSON and widen_failures:
        report_parser = PARSER_REGISTRY.find_json_report(text)
        if report_parser is not None:
            already = _run_parser(
                report_parser, text, max_bytes=max_bytes,
                head_bytes=head_bytes, tail_bytes=tail_bytes,
                widen_failures=widen_failures, ref=ref,
                original_bytes=original_bytes)
            if already is not None:
                out, parsed = already
                stats.update(parsed)
                return out, stats

    if cls.kind == KIND_JSON:
        # One document, one budget: split it across the fields that qualify, and
        # let each field reserve only its own share for the marker. If escaping
        # or marker text pushes the document over the cap, shrink the shares and
        # try again rather than handing back an oversized document.
        fields = max(1, _count_json_strings(cls.document))
        skeleton = min(64, max_bytes // 8)
        share = max(256, (max_bytes - skeleton) // fields)
        relaxed = cfg.enabled and cfg.mode in ("balanced", "aggressive", "beast")
        for _attempt in range(4):
            field_reserve = min(_MARKER_BUDGET, max(64, share // 2))
            if not _json_field_path_can_fit(
                    cls.document, share=share, max_bytes=max_bytes,
                    relaxed=relaxed, ref=ref):
                break
            new_doc, _, _, changed, applied, search_saved = _compress_json_values(
                cls.document, ref=ref, max_bytes=max_bytes,
                field_budget=share, marker_reserve=field_reserve,
                relaxed=relaxed)
            # A document in must be a document out, of the same top-level type.
            if not changed or type(new_doc) is not type(cls.document):
                break
            encoded = json.dumps(new_doc, ensure_ascii=False)
            encoded_bytes = len(encoded.encode("utf-8"))
            if not _parses_as_json(encoded) or encoded_bytes >= original_bytes:
                break
            if encoded_bytes <= max_bytes:
                # Same basis on both sides: `compressed_bytes` is the whole
                # re-encoded document, so `omitted_bytes` is that document's
                # size delta — otherwise the two numbers a caller compares
                # contradict each other. `partial` stays true for a field
                # rewrite, which is the `json-fields` contract.
                stats.update(
                    compressed_bytes=encoded_bytes, changed=True,
                    rule="json-fields",
                    omitted_bytes=max(0, original_bytes - encoded_bytes),
                    partial=True,
                    search_applied="+".join(dict.fromkeys(applied)),
                    search_saved_bytes=search_saved)
                return encoded, stats
            if share <= 256:
                break
            share = max(256, int(share * 0.75))
        # Compaction applies only when the field path produced nothing. It
        # cannot improve on a field rewrite: `json.dumps` here already emits the
        # compact separators the rewrite uses, so re-rendering the rewritten
        # document would return identical bytes — which is also why an
        # over-budget rewrite is returned as the original text instead.
        # `_compact_json` declines a form over the cap, so no caller ever gets a
        # rewrite that exceeds the budget it asked for.
        compact, compact_stats = _compact_json(
            cls.document, text, ref, max_bytes)
        if compact is not None:
            stats.update(**compact_stats)
            return compact, stats
        stats["rule"] = "json-kept"
        return text, stats

    # Structured parsers keep first refusal for ordinary text. Tracebacks
    # have their own tail budget and never enter the CLI parser registry.
    traceback = cls.kind == KIND_TRACEBACK
    if traceback:
        parser = None
    elif not parser_checked:
        parser = PARSER_REGISTRY.find(text, mode_active=widen_failures)
    if parser is None and reserve == _MARKER_BUDGET and _RUST_ELIDE is not None:
        name = "compress_traceback" if traceback else "compress_plain"
        planner = getattr(_RUST_ELIDE, name, None)
        if planner is not None:
            try:
                args = (
                    text, max_bytes, head_bytes, tail_bytes,
                    ref.id if ref else None, ref.field if ref else None,
                    ref.ttl_hours if ref else 0,
                )
                if name == "compress_plain":
                    plan = planner(*args, widen_failures=widen_failures)
                else:
                    plan = planner(*args)
            except Exception:
                logger.debug("sutra: native %s unavailable", name, exc_info=True)
                plan = None
            if plan is not None:
                out, rule, omitted, deduped = plan
                stats.update(compressed_bytes=len(out.encode("utf-8")), changed=out != text,
                             rule=rule, omitted_bytes=omitted, partial=bool(omitted) or deduped)
                return out, stats

    if traceback:
        tb_head, tb_tail = _traceback_limits(max_bytes, head_bytes, tail_bytes, reserve)
        if tb_head + tb_tail <= 0:
            stats["rule"] = "budget-too-small"
            return text, stats
        out, omitted, deduped = _elide_middle(
            text, tb_head, tb_tail, "traceback: error end kept", ref,
            pattern=_TRACEBACK_LINE_RE)
        if out == text:
            return text, stats
        stats.update(compressed_bytes=len(out.encode("utf-8")), changed=True,
                     rule="traceback" if omitted else "ansi", omitted_bytes=omitted,
                     partial=bool(omitted) or deduped)
        return out, stats

    # --- structured CLI parsers (TEXT kind only) ---------------------------
    # After classification, before the head-tail fallback: empty, patch, JSON
    # and traceback payloads have all returned above, so reaching here means
    # cls.kind == KIND_TEXT. Git diffs are already rejected by the KIND_PATCH
    # check above, so they never reach a parser.
    if parser is not None:
        rewritten = _run_parser(
            parser, text, max_bytes=max_bytes, head_bytes=head_bytes,
            tail_bytes=tail_bytes, widen_failures=widen_failures, ref=ref,
            original_bytes=original_bytes)
        if rewritten is not None:
            out, parsed = rewritten
            stats.update(parsed)
            return out, stats

    head, tail = _limits(max_bytes, head_bytes, tail_bytes, reserve)
    if head + tail <= 0:
        stats["rule"] = "budget-too-small"
        return text, stats
    out, omitted, deduped = _elide_middle(
        text, head, tail, "large output", ref, widen_failures=widen_failures)
    if out == text:
        return text, stats
    if adaptive_used and len(out.encode("utf-8")) > max_bytes:
        # A dedupe marker inside the preview can rarely outweigh a very small
        # adaptive cap; keep the original rather than overshoot the budget.
        return text, stats
    if omitted and deduped:
        rule = "head-tail+dedupe"
    elif omitted:
        rule = "head-tail"
    elif deduped:
        rule = "dedupe"
    else:
        rule = "ansi"
    stats.update(compressed_bytes=len(out.encode("utf-8")), changed=True,
                 rule=rule, omitted_bytes=omitted, partial=bool(omitted) or deduped)
    return out, stats


def _warn_json_items_retired() -> None:
    global _json_items_warned
    if _json_items_warned:
        return
    _json_items_warned = True
    logger.warning(
        "sutra: SUTRA_JSON_ITEMS is retired and ignored. Eliding items from a JSON "
        "array changed the payload's top-level type (array in, object out); document "
        "string fields are still compressed and the original is kept for recovery.")


_LEDGERS: dict[str, failure.Ledger] = {}


def _ledger(cfg: config.Config) -> failure.Ledger:
    """The process-wide failure ledger, keyed by its durable sink."""
    path = cfg.ledger_path
    ledger = _LEDGERS.get(path)
    if ledger is None:
        ledger = failure.Ledger(path=path or None)
        _LEDGERS[path] = ledger
    return ledger


def _apply_search(out: str, stats: CompressionStats,
                  cfg: config.Config, *,
                  structured: bool = False,
                  patch: bool = False) -> tuple[str, CompressionStats]:
    """Run the orchestrated mode over the compressed result.

    The orchestrator owns mode policy, candidate ranking and the SPC
    validation; this function only translates its report into the engine's
    stats. A structured payload (JSON) and a patch never reach an engine: their
    byte representation is the contract, and changing it without a recovery
    map would violate the preserve-or-recover rule.
    """
    try:
        report = orchestrator.optimize_text(
            out, cfg=cfg, ledger=_ledger(cfg),
            structured=structured, patch=patch)
    except Exception:  # fail open: the deterministic result is still correct
        logger.exception("sutra: search layer failed; keeping the compressed result")
        return out, stats
    if not report.chosen or report.saved_bytes <= 0 or report.text == out:
        return out, stats
    chosen_plan = next(
        (item for item in report.plans if item.plan == report.chosen), None)
    applied = "+".join(chosen_plan.applied) if chosen_plan else report.chosen
    stats = replace(
        stats,
        compressed_bytes=len(report.text.encode("utf-8")),
        changed=stats.changed or bool(report.chosen),
        rule=stats.rule if stats.rule != "none" else "search",
        search_applied=applied,
        search_saved_bytes=report.saved_bytes,
    )
    return report.text, stats


def compress(text: str, *, max_bytes: int | None = None, head_bytes: int | None = None,
             tail_bytes: int | None = None, json_items: int | None = None,
             ref: Ref | None = None, marker_reserve: int | None = None,
             cfg: config.Config | None = None) -> tuple[str, CompressionStats]:
    """Compress one result, with the format invariant enforced last.

    If the input was a JSON document and the output no longer parses, the
    original text is returned untouched. A broken payload is never worth the
    bytes saved. Text that is not UTF-8 encodable (a lone surrogate) is also
    returned untouched: replacing it would silently change the visible copy.

    Every marker rendered here names the id from ``ref`` (``_marker_line``),
    never an id the engine mints itself: that is what lets ``core`` derive a
    content-addressed id, compress once, and store under the id the marker
    quotes.
    """
    cfg = cfg or config.resolve()
    original_bytes = utf8_byte_length(text)
    if original_bytes is None:
        return text, CompressionStats(
            original_bytes=0, compressed_bytes=0, changed=False,
            rule="invalid-utf8-kept", omitted_bytes=0, partial=False,
        )
    if not cfg.enabled:
        return text, CompressionStats(
            original_bytes=original_bytes, compressed_bytes=original_bytes,
            changed=False, rule="disabled", omitted_bytes=0, partial=False,
        )
    telemetry = get_telemetry(cfg)
    start_time = time.perf_counter()
    try:
        out, stats = _compress_impl(text, cfg=cfg, max_bytes=max_bytes, head_bytes=head_bytes,
                                    tail_bytes=tail_bytes, json_items=json_items, ref=ref,
                                    marker_reserve=marker_reserve)
    except Exception:  # fail open: never let a compressor break a tool result
        logger.exception("sutra: compression failed; returning the original")
        stats = {"original_bytes": original_bytes, "compressed_bytes": original_bytes,
                 "changed": False, "rule": "fail-open", "omitted_bytes": 0,
                 "partial": False, "fail_open": True}
        return text, CompressionStats(**stats)
    stats = CompressionStats(**stats)
    if (out != text and not _parses_as_json(out)
            and _parse_json_document(text) is not None
            and not _allows_json_summary(stats.rule)):
        return text, CompressionStats(
            original_bytes=original_bytes, compressed_bytes=original_bytes,
            changed=False, rule="json-kept", omitted_bytes=0, partial=False,
            token_estimate=stats.token_estimate,
            budget_exceeded=stats.budget_exceeded,
        )

    # Search runs only on prose-shaped text. A JSON document and a patch are
    # byte contracts: the optimizer's formatting strategies would rewrite
    # significant whitespace inside them (or a JSON string's unicode spaces)
    # with no recovery map, which the preserve-or-recover rule forbids.
    policy = orchestrator.policy_for(cfg)
    if policy.passes > 0 and not stats.search_applied:
        is_json = _parse_json_document(text) is not None
        kind = KIND_JSON if is_json else _classify_work(strip_ansi(text)).kind
        before = out
        out, stats = _apply_search(
            out, stats, cfg,
            structured=is_json, patch=kind == KIND_PATCH)
        if (out is not before and not _parses_as_json(out)
                and _parse_json_document(text) is not None
                and not _allows_json_summary(stats.rule)):
            # The optimizer must not turn a valid document into a broken one.
            out = before
            stats = replace(stats, compressed_bytes=len(before.encode("utf-8")),
                            search_applied="", search_saved_bytes=0)
    effective_mode = cfg.mode if cfg.mode_explicit else cfg.search_mode
    stats = replace(stats, search_mode=effective_mode)

    # Record telemetry
    latency_ms = (time.perf_counter() - start_time) * 1000
    tokens_saved = 0
    if stats.changed and stats.token_estimate:
        # Rough estimate: tokens proportional to bytes saved
        bytes_saved = stats.original_bytes - stats.compressed_bytes
        tokens_saved = max(0, int((bytes_saved / max(1, stats.original_bytes)) * stats.token_estimate))
    telemetry.record_compression(
        original_bytes=stats.original_bytes,
        compressed_bytes=stats.compressed_bytes,
        rule=stats.rule,
        latency_ms=latency_ms,
        tokens_saved=tokens_saved,
    )
    telemetry.record_strategy(stats.rule)

    return out, stats
