"""Deterministic structured CLI output parsers for SUTRA.

One parser per CLI output family: Jest, Vitest, pytest, cargo test, go test,
tsc, mypy, cargo check, Go compiler, Python tracebacks, Node.js stack traces,
ESLint, npm, pnpm, Yarn and docker build.

Each parser implements the :class:`Parser` contract::

    detect(text)                 -- does ``text`` look like this format?
    extract_evidence(text)       -- failures/errors worth preserving
    find_repetitive_sections(text)  -- identical passing lines to collapse
    compress(text, limits)       -- deterministic byte-bounded compression
    fallback(text)               -- the input, unchanged, when nothing is certain

All matching is line/regex based: no LLM, no new runtime dependencies. Every
parser fails open -- an exception inside a parser is treated as "not this
format" and the original text falls through to the existing head-tail
compressor (see ``engine._compress_impl``).

``PARSER_REGISTRY.find(text)`` returns the first parser whose ``detect`` is
true, so registration order is significance order: specific formats first.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import os
import json
import logging
import re
import sys
import threading
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import utf8

logger = logging.getLogger(__name__)


def _load_rust_scanner():
    """Import the optional Rust scanner package, or ``None`` when unavailable.

    Prefer checkout builds, then the matching optional native wheel.
    ``SUTRA_RUST_FIND=0``
    forces that path to A/B the two implementations.
    """
    if os.environ.get("SUTRA_RUST_FIND", "1") == "0":
        return None
    init = (
        Path(__file__).resolve().parent
        / "rust"
        / "parsers-rs"
        / "python"
        / "parsers_rs"
        / "__init__.py"
    )
    if not init.is_file() and __package__:
        from ._native_bindings import installed_init

        init = installed_init("parsers")
    if init is None or not init.is_file():
        return None
    artifacts = tuple(init.parent.glob("_native*.so")) + tuple(
        init.parent.glob("_native*.pyd")
    )
    if not artifacts:
        logger.debug("sutra: parsers_rs source present but not built; using Python")
        return None
    spec = importlib.util.spec_from_file_location(
        "_sutra_parsers_rs", init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        return None
    # The scanner is imported once, when this module is imported: the lock
    # keeps two concurrent first imports from popping each other's half-built
    # module out of ``sys.modules``, and the pop drops a module left by an
    # earlier load so a rebuilt extension is picked up instead of the stale
    # one. A reload is deliberately not supported; restart the process.
    with _LOAD_LOCK:
        sys.modules.pop(spec.name, None)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:  # pragma: no cover - optional accelerator
            sys.modules.pop(spec.name, None)
            logger.debug("sutra: parsers_rs scanner unavailable", exc_info=True)
            return None
    return module


_LOAD_LOCK = threading.Lock()

_RUST_SCANNER = _load_rust_scanner()

__all__ = [
    "Evidence",
    "Section",
    "CompressedResult",
    "Limits",
    "Parser",
    "ParserRegistry",
    "PARSER_REGISTRY",
    "register_parser",
    "CargoCheckParser",
    "CargoTestParser",
    "DockerBuildParser",
    "ESLintParser",
    "GoCompilerParser",
    "GoTestParser",
    "JestParser",
    "MypyParser",
    "NodeStackTraceParser",
    "NpmParser",
    "PnpmParser",
    "PythonTracebackParser",
    "PytestParser",
    "TscParser",
    "VitestParser",
    "YarnParser",
    "ParsedOutput",
    "AnsibleParser",
    "HelmParser",
    "ArgoCDParser",
    "FluxParser",
    "TalosctlParser",
    "CiliumParser",
    "IstioctlParser",
    "VeleroParser",
    "KubebuilderParser",
    "OperatorSdkParser",
    "TabularParser",
    "JUnitXmlParser",
    "PytestJsonParser",
    "JestJsonParser",
    "JSON_REPORT_PARSER_NAMES",
]


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Evidence:
    """Critical evidence extracted from one tool result.

    ``failures`` and ``errors`` are the lines worth keeping when output is
    compressed; ``summary`` is the run's final verdict line.
    """

    family: str
    failures: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    summary: str = ""
    passed: int = 0
    failed: int = 0
    total: int = 0


@dataclass(frozen=True)
class Section:
    """One contiguous run of lines within a text's line list.

    ``start`` is inclusive and ``end`` is exclusive, both zero-based indices
    into the result of ``text.splitlines(keepends=True)``.
    """

    start: int
    end: int
    kind: str  # "pass" | "failure" | "summary" | "error"
    body: str


@dataclass(frozen=True)
class CompressedResult:
    """The deterministic result of ``Parser.compress``."""

    text: str
    changed: bool = False
    rule: str = ""
    omitted_bytes: int = 0
    partial: bool = False
    marker_embedded: bool = False


@dataclass(frozen=True)
class Limits:
    """Byte budget handed to ``Parser.compress``.

    ``widen_failures`` enables failure-header patterns added for optimization
    modes; the engine passes ``ModePolicy.enhanced_parsers`` from
    ``mode_policy.py``, which is ``False`` in ``off`` mode so its historical
    output stays intact and the newer tabular and test-report parsers do not
    claim text.
    ``ref_id`` and ``ttl_hours`` let a parser embed the recovery id in a marker
    it emits in its own format; the engine still stores and verifies the
    original under that id.
    """

    max_bytes: int
    head_bytes: int
    tail_bytes: int
    widen_failures: bool = True
    ref_id: str | None = None
    ttl_hours: int = 0


@dataclass(frozen=True)
class ParsedOutput:
    """Structured result of parsing one CLI tool's output.

    ``rows`` holds table rows as ``{column: value}`` mappings (header names
    are normalised to lower case), ``key_values`` holds ``key: value`` /
    ``key=value`` fields, and ``raw`` is the original input text for
    reference. ``tool`` and ``subcommand`` identify the CLI family and the
    subcommand that produced the output.
    """

    tool: str
    command: str
    subcommand: str | None
    rows: list[dict[str, str]]
    key_values: dict[str, str]
    raw: str


# --------------------------------------------------------------------------- #
# Parser contract
# --------------------------------------------------------------------------- #


class Parser(ABC):
    name: str = ""

    @abstractmethod
    def detect(self, text: str) -> bool:
        """True when ``text`` looks like this parser's format."""

    @abstractmethod
    def extract_evidence(self, text: str) -> Evidence:
        """Critical evidence worth preserving: failures, errors, summary."""

    @abstractmethod
    def find_repetitive_sections(self, text: str) -> list[Section]:
        """Runs of identical passing lines that may be collapsed."""

    @abstractmethod
    def compress(self, text: str, limits: Limits) -> CompressedResult:
        """Deterministically compress ``text`` within ``limits``."""

    def fallback(self, text: str) -> str:
        """Safe return on uncertainty: the input unchanged."""
        return text


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #


class ParserRegistry:
    """Ordered list of parsers; ``find`` returns the first match."""

    def __init__(self) -> None:
        self._parsers: list[Parser] = []
        self._builtin: tuple[tuple[str, object], ...] | None = None
        self._rust_ok = False

    def register(self, parser: Parser) -> Parser:
        self._parsers.append(parser)
        return parser

    def __iter__(self):
        return iter(self._parsers)

    def _freeze(self) -> None:
        """Snapshot the built-in detectors and enable the Rust fast path.

        The snapshot keeps the compiled scanner in use only while the registry
        still holds the stock parser classes with their stock ``detect``
        functions, so a monkeypatched or user-registered parser transparently
        falls back to the pure-Python loop.
        """
        self._builtin = tuple(
            (parser.name, type(parser).detect) for parser in self._parsers
        )
        scanner = _RUST_SCANNER
        if scanner is None:
            self._rust_ok = False
            return
        try:
            order = tuple(scanner.parser_order())
        except Exception:  # pragma: no cover - optional accelerator
            logger.debug("sutra: parsers_rs order check failed", exc_info=True)
            self._rust_ok = False
            return
        self._rust_ok = order == tuple(parser.name for parser in self._parsers)
        if not self._rust_ok:
            logger.warning(
                "sutra: parsers_rs detection order does not match the registry; "
                "using the Python path"
            )

    def _is_builtin(self) -> bool:
        builtin = self._builtin
        if builtin is None or len(builtin) != len(self._parsers):
            return False
        return all(
            name == parser.name
            and detect is type(parser).detect
            and "detect" not in getattr(parser, "__dict__", {})
            for (name, detect), parser in zip(builtin, self._parsers)
        )

    def _parser_named(self, name: str) -> Parser | None:
        for parser in self._parsers:
            if parser.name == name:
                return parser
        return None

    def _find_python(self, text: str, *, mode_active: bool = True) -> Parser | None:
        # Used whenever the Rust scanner is unavailable or the registry no
        # longer matches ``_builtin``. Registering a parser at runtime is
        # supported, so the fast path stays disabled for the rest of the
        # process: re-freezing here would claim the new parser is built in
        # while the compiled scanner does not know it, which would return
        # the wrong parser instead of a slower correct one.
        for parser in self._parsers:
            if not mode_active and getattr(parser, "active_mode_only", False):
                continue
            try:
                if parser.detect(text):
                    return parser
            except Exception:  # pragma: no cover - defensive
                logger.exception("sutra: parser %r raised during detect",
                                 parser.name)
                continue
        return None

    def _find_python_report(self, text: str) -> Parser | None:
        """Find a structured test-report parser for a JSON payload."""
        for parser in self._parsers:
            if not getattr(parser, "handles_json_reports", False):
                continue
            try:
                if parser.detect(text):
                    return parser
            except Exception:  # pragma: no cover - defensive
                logger.exception("sutra: parser %r raised during detect",
                                 parser.name)
                continue
        return None

    def find_json_report(self, text: str) -> Parser | None:
        """Find a parser that consumes a JSON test report before JSON handling."""
        return self._find_python_report(text)

    def find(self, text: str, *, mode_active: bool = True) -> Parser | None:
        # In off mode the newer parsers must not claim a payload at all: the
        # historical parser set (and the head-tail fallback) answers exactly as
        # it did before they existed.
        if not mode_active:
            return self._find_python(text, mode_active=False)
        # The compiled scanner predates the tabular and test-report parsers.
        # Their candidate shapes are cheap to spot; for those the Python
        # registry is authoritative so the newer parser can be selected.
        if _might_be_new_parser_input(text):
            stripped = text.lstrip("\ufeff \t\r\n")
            # JSON/XML document shapes still delegate to the full Python
            # registry (test-report parsers and structured tables). For a
            # table-shaped plain-text payload, the compiled scanner settles
            # the legacy parsers first; only the tabular parser can precede a
            # legacy CLI parser, so it is the one Python detector consulted.
            if stripped[:1] in ("{", "<"):
                return self._find_python(text)
            if self._rust_ok and _RUST_SCANNER is not None and self._is_builtin():
                try:
                    matches = _RUST_SCANNER.find(text)
                except Exception:  # pragma: no cover - optional accelerator
                    logger.debug("sutra: parsers_rs scan failed; using Python",
                                 exc_info=True)
                    matches = None
                if matches is not None:
                    found = self._parser_named(matches[0][0]) if matches else None
                    if found is not None:
                        order = [parser.name for parser in self._parsers]
                        if ("tabular" not in order
                                or order.index(found.name) < order.index("tabular")):
                            return found
                    tabular = self._parser_named("tabular")
                    if tabular is not None:
                        try:
                            is_tabular = tabular.detect(text)
                        except Exception:  # pragma: no cover - defensive
                            logger.exception(
                                "sutra: parser %r raised during detect",
                                tabular.name)
                            is_tabular = False
                        if is_tabular:
                            return tabular
                    if found is not None:
                        return found
                    if not matches:
                        return None
                    # Unknown parser name from the extension: let Python decide
                    # and disable the fast path if the registry agrees it is
                    # not a built-in.
                    return self._find_python(text)
            return self._find_python(text)
        if self._rust_ok and _RUST_SCANNER is not None and self._is_builtin():
            try:
                matches = _RUST_SCANNER.find(text)
            except Exception:  # pragma: no cover - optional accelerator
                logger.debug("sutra: parsers_rs scan failed; using Python",
                             exc_info=True)
                matches = None
            if matches is not None:
                if not matches:
                    return None
                found = self._parser_named(matches[0][0])
                if found is not None:
                    return found
                # The extension and the Python registry disagree; stop
                # trusting the fast path for the rest of the process.
                logger.warning("sutra: parsers_rs returned unknown parser %r; "
                               "disabling it", matches[0][0])
                self._rust_ok = False
        return self._find_python(text)


PARSER_REGISTRY = ParserRegistry()


def register_parser(parser: Parser) -> Parser:
    """Register ``parser`` on the default registry and return it."""
    return PARSER_REGISTRY.register(parser)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# A passing line: a jest/vitest checkmark, a pytest PASSED, or a "… ok"
# cargo/go test result. Only identical consecutive pass lines collapse.
_PASS_RE = re.compile(r"(✓|\bPASSED\b|\bok\b)")
# Never-match regex used as a default for optional signals.
_NEVER_RE = re.compile(r"$^")


def _split_lines(text: str) -> list[str]:
    """Split ``text`` into lines, keeping terminators (LF-only semantics)."""
    return list(io.StringIO(text))


def _strip_ansi(line: str) -> str:
    return _ANSI_RE.sub("", line)


def _utf8_bytes(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


def _fit_under(text: str, max_bytes: int, marker: str) -> str:
    """Elide the middle of ``text`` so its UTF-8 size fits ``max_bytes``.

    Cuts move only to UTF-8 character boundaries so every piece decodes on its
    own. Returns ``text`` unchanged when it already fits.
    """
    data = text.encode("utf-8", "replace")
    if len(data) <= max_bytes:
        return text
    marker_bytes = marker.encode("utf-8", "replace")
    budget = max_bytes - len(marker_bytes)
    if budget <= 0:
        return marker_bytes.decode("utf-8", "replace")
    head_b = budget // 2
    tail_b = budget - head_b
    head_cut = utf8.end_at_or_before(data, head_b)
    tail_start = utf8.start_at_or_after(data, max(0, len(data) - tail_b))
    if tail_start <= head_cut:
        return marker_bytes.decode("utf-8", "replace")
    head = data[:head_cut].decode("utf-8", "replace")
    tail = data[tail_start:].decode("utf-8", "replace")
    return head + marker_bytes.decode("utf-8", "replace") + tail


# --------------------------------------------------------------------------- #
# Helpers for the newer tabular and test-report parsers
# --------------------------------------------------------------------------- #

#: Report families whose parser turns a JSON test report into a text summary.
JSON_REPORT_PARSER_NAMES = frozenset({"pytest-json", "jest-json"})

#: Upper bound on the input a single new parser will inspect. Far above any
#: real tabular/result payload, small enough that parsing stays bounded.
_PARSER_INPUT_MAX_BYTES = 8 * 1024 * 1024
_MAX_TABLE_ROWS = 50_000
_MAX_TABLE_COLUMNS = 128
_MAX_TABLE_SPECIAL_ROWS = 64
_TABLE_HEAD_ROWS = 3
_TABLE_TAIL_ROWS = 3

_NUMBER_CELL_RE = re.compile(
    r"^[+-]?(?:\d{1,30}(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?$")
_TABLE_ANOMALY_RE = re.compile(
    r"(?i)\b(?:error|errors|fail|failed|failure|failures|exception|fatal"
    r"|panic|critical|denied|refused|timeout|timed\s*out|invalid|corrupt"
    r"|corrupted|anomaly|anomalies|abort|aborted|broken|missing|unavailable"
    r"|unhealthy|crash|crashed|undefined|overflow|nan|null)\b")
_TABLE_SEPARATOR_RE = re.compile(r"^[\s|:+\-]+$")
_HEADER_CELL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9 _.,\-/()%#\[\]]*$")
_MARKER_PRESENT_LITERAL = "[sutra:"


def _might_be_new_parser_input(text: str) -> bool:
    """True for shapes the newer parsers may claim, so Python decides them.

    The compiled scanner only knows the original parser set. Calling the
    Python registry for XML, JSON and table-shaped inputs keeps the newer
    parsers authoritative without slowing the common plain-text path.
    """
    if not text:
        return False
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped:
        return False
    if stripped[0] in "{<":
        return True
    if len(text) < 64 or text.count("\n") < 8:
        return False
    head = text[:8192]
    lines = [line.strip() for line in head.splitlines() if line.strip()]
    if not lines:
        return False
    first = lines[0]
    # CSV/TSV need their delimiter on the first line. Pipe tables are matched
    # by their separator row below instead: a log whose rows merely contain a
    # pipe never reaches the tabular parser, so routing it through the full
    # Python registry costs milliseconds to learn nothing.
    for delimiter in ("\t", ","):
        if delimiter in first:
            # A header-like first line plus at least one row with the same
            # delimiter is enough to let the strict Python detector decide.
            if any(delimiter in line for line in lines[1:4]):
                return True
    # A pipe table may follow a short command echo and a blank line, so its
    # header is not the first line. A separator row with a pipe-bearing
    # neighbour is enough to route the payload to the strict Python detector.
    window = lines[:16]
    for index, line in enumerate(window):
        if _TABLE_SEPARATOR_RE.fullmatch(line) and (
                "|" in line or "+" in line):
            if ((index > 0 and "|" in window[index - 1])
                    or (index + 1 < len(window) and "|" in window[index + 1])):
                return True
    return False


def _within_parser_input_cap(text: str, cap: int = _PARSER_INPUT_MAX_BYTES) -> bool:
    if len(text) <= cap // 4:
        return True
    try:
        return len(text.encode("utf-8")) <= cap
    except UnicodeEncodeError:
        return False


def _line_count(text: str) -> int:
    return len(_split_lines(text))


def _sutra_bounds_marker(*, omitted: int, total_bytes: int, lines: int,
                         ref_id: str | None, ttl_hours: int = 0,
                         quote: str = '"') -> str:
    """A bounded marker that names the recovery id, byte span and line count."""
    if ref_id:
        kept = f"original {total_bytes:,} B ({lines:,} lines) retained"
        if ttl_hours:
            kept += f" {ttl_hours}h"
        return (f"[sutra: partial · {omitted:,} bytes summarised (parser) · "
                f"id={ref_id} · {kept} · retrieve: sutra_restore("
                f"id={quote}{ref_id}{quote}, mode={quote}bytes{quote}, "
                f"start=0, end={total_bytes})]")
    return (f"[sutra: partial · {omitted:,} bytes summarised (parser) · "
            f"original {total_bytes:,} B ({lines:,} lines) not retained · "
            f"re-run the tool with a narrower query]")


def _local_tag(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _json_report_load(text: str) -> dict | None:
    if not _within_parser_input_cap(text):
        return None
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped.startswith("{"):
        return None
    try:
        value = json.loads(stripped)
    except (ValueError, TypeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


@dataclass(frozen=True)
class _TabularRow:
    line_index: int
    cells: tuple[str, ...]
    raw: str


@dataclass(frozen=True)
class _TabularShape:
    format: str
    delimiter: str
    header_cells: tuple[str, ...]
    header_index: int
    separator_index: int | None
    data: tuple[_TabularRow, ...]
    lines: tuple[str, ...]
    newline: str
    ends_with_newline: bool


@dataclass(frozen=True)
class _ReportFailure:
    status: str
    name: str
    message: str
    details: str
    location: str = ""
    kind: str = ""


@dataclass(frozen=True)
class _ReportSummary:
    family: str
    passed: int
    failed: int
    errors: int
    skipped: int
    total: int
    failures: tuple[_ReportFailure, ...]


# --------------------------------------------------------------------------- #
# Shared machinery
# --------------------------------------------------------------------------- #


class _BaseParser(Parser):
    """Common machinery; subclasses set FAIL_RE / SUMMARY_RE / detect().

    ``compress`` keeps failure lines, their context and summary lines, drops
    everything else, and collapses identical consecutive pass lines into
    ``[N tests passed, omitted]``.
    """

    FAIL_RE = _NEVER_RE
    SUMMARY_RE = _NEVER_RE
    CONTEXT = 2

    def _clean(self, line: str) -> str:
        return _strip_ansi(line)

    def _failure_re(self, widen_failures: bool = True) -> re.Pattern[str]:
        return self.FAIL_RE

    def _keep_mask(self, lines: list[str],
                   widen_failures: bool = True) -> list[bool]:
        failure_re = self._failure_re(widen_failures)
        keep = [False] * len(lines)
        for i, line in enumerate(lines):
            cleaned = self._clean(line)
            if (failure_re.search(cleaned)
                    or self.SUMMARY_RE.search(cleaned)):
                lo = max(0, i - self.CONTEXT)
                hi = min(len(lines), i + self.CONTEXT + 1)
                for k in range(lo, hi):
                    keep[k] = True
        return keep

    def find_repetitive_sections(self, text: str) -> list[Section]:
        lines = _split_lines(text)
        sections: list[Section] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if _PASS_RE.search(self._clean(line)):
                j = i + 1
                while j < len(lines) and lines[j] == line:
                    j += 1
                if j - i > 1:
                    sections.append(Section(i, j, "pass",
                                            "".join(lines[i:j])))
                    i = j
                    continue
            i += 1
        return sections

    def extract_evidence(self, text: str) -> Evidence:
        failure_re = self._failure_re(True)
        lines = _split_lines(text)
        failures = [lines[i].rstrip("\n")
                    for i in range(len(lines))
                    if failure_re.search(self._clean(lines[i]))]
        summary = ""
        for i in range(len(lines) - 1, -1, -1):
            if self.SUMMARY_RE.search(self._clean(lines[i])):
                summary = lines[i].rstrip("\n")
                break
        failed = len(failures)
        passed = 0
        match = re.search(r"(\d+)\s+passed", summary, re.I)
        if match:
            passed = int(match.group(1))
        match = re.search(r"(\d+)\s+failed", summary, re.I)
        if match:
            failed = int(match.group(1))
        return Evidence(family=self.name, failures=tuple(failures),
                        errors=tuple(failures), summary=summary,
                        passed=passed, failed=failed,
                        total=passed + failed)

    def _compiler_summary(self, text: str, limits: Limits) -> CompressedResult:
        select = getattr(_RUST_SCANNER, "compiler_lines", None)
        if select is not None and type(self) in (TscParser, GoCompilerParser):
            try:
                kept = select(self.name, text)
            except Exception:
                logger.debug("sutra: compiler selection unavailable", exc_info=True)
            else:
                if kept is not None:
                    return self._emit([kept] if kept else [], text, limits)
        lines = _split_lines(text)
        return self._emit([ln for ln in lines if self.ERROR_RE.search(self._clean(ln))],
                          text, limits)

    def _emit(self, kept: list[str], text: str, limits: Limits
              ) -> CompressedResult:
        """Turn kept lines into a :class:`CompressedResult`, eliding if needed."""
        if not kept:
            return CompressedResult(text=text, changed=False)
        result = "".join(kept)
        if result == text:
            return CompressedResult(text=text, changed=False)
        if _utf8_bytes(result) <= limits.max_bytes:
            return CompressedResult(
                text=result, changed=True, rule=self.name,
                omitted_bytes=_utf8_bytes(text) - _utf8_bytes(result),
                partial=True)
        marker = (f"[sutra: {_utf8_bytes(text) - _utf8_bytes(result)} bytes "
                  f"omitted · parser: {self.name}]\n")
        fitted = _fit_under(result, limits.max_bytes, marker)
        return CompressedResult(
            text=fitted, changed=True, rule=self.name,
            omitted_bytes=_utf8_bytes(text) - _utf8_bytes(fitted),
            partial=True)

    def compress(self, text: str, limits: Limits) -> CompressedResult:
        if not self.detect(text):
            return CompressedResult(text=text, changed=False)
        lines = _split_lines(text)
        # Collapse every run of identical passing lines (PASS/PASSED/ok/checkmark)
        # into a single "[N tests passed, omitted]" marker *before* the
        # failure-aware keep mask runs, so long passing runs are summarized
        # wherever they appear instead of only inside failure context.
        collapsed: list[str] = []
        cursor = 0
        for section in self.find_repetitive_sections(text):
            collapsed.extend(lines[cursor : section.start])
            collapsed.append(
                f"[{section.end - section.start} tests passed, omitted]\n"
            )
            cursor = section.end
        collapsed.extend(lines[cursor:])
        keep = self._keep_mask(collapsed, limits.widen_failures)
        if not any(keep):
            return CompressedResult(text=text, changed=False)
        out_lines: list[str] = []
        i = 0
        while i < len(collapsed):
            if not keep[i]:
                i += 1
                continue
            line = collapsed[i]
            j = i + 1
            while (j < len(collapsed) and keep[j] and collapsed[j] == line
                   and _PASS_RE.search(self._clean(line))):
                j += 1
            if j - i > 1:
                out_lines.append(f"[{j - i} tests passed, omitted]\n")
                i = j
                continue
            out_lines.append(line)
            i += 1
        return self._emit(out_lines, text, limits)


class _CliParser(Parser):
    """Base for structured CLI output parsers (helm, argocd, flux, ...).

    Unlike the compression parsers above, these extract structured table and
    key-value data from a CLI tool's output. Their main entry point is
    :meth:`parse`, which returns a :class:`ParsedOutput`.

    The compression contract (``detect``, ``extract_evidence``,
    ``find_repetitive_sections``, ``compress``) is implemented as fail-open
    no-ops: these parsers are registered for discovery and structured
    ``parse()``, not for byte-bounded compression. ``detect`` must be
    overridden by each subclass and must be specific enough not to match
    unrelated output.
    """

    name = ""

    def detect(self, text: str) -> bool:
        raise NotImplementedError

    def extract_evidence(self, text: str) -> Evidence:
        return Evidence(family=self.name)

    def find_repetitive_sections(self, text: str) -> list[Section]:
        return []

    def compress(self, text: str, limits: Limits) -> CompressedResult:
        # Structured parsers do not compress; return input unchanged.
        return CompressedResult(text=text, changed=False)

    def fallback(self, text: str) -> str:
        return text

    def parse(self, text: str) -> ParsedOutput:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Shared helpers for structured CLI output parsing
# --------------------------------------------------------------------------- #

_WS_SPLIT = re.compile(r"\s{2,}|\t")
_SEPARATOR_RE = re.compile(r"^[\s\-:|+]+$")
_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*[:=]\s*(.*)\s*$")
_HOST_STATUS_RE = re.compile(r"^(\S+)\s*\|\s*(\S+)\s*=>\s*(.*)$", re.MULTILINE)


def _split_row(line: str) -> list[str]:
    """Split one table row into cells on runs of whitespace or tabs."""
    return [cell for cell in _WS_SPLIT.split(line.strip()) if cell]


def _parse_table(text: str) -> list[dict[str, str]]:
    """Parse whitespace-delimited table output into ``{column: value}`` rows.

    The first non-blank line is the header; a separator line (only dashes,
    colons, pipes and spaces) is skipped. Header names are normalised to
    lower case. Data rows are split on whitespace and zipped with the header;
    missing cells are blank and extra cells are dropped.
    """
    lines = [ln.rstrip("\n") for ln in text.splitlines() if ln.strip()]
    header: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in lines:
        if _SEPARATOR_RE.fullmatch(line.strip()):
            continue
        if header is None:
            header = [col.lower() for col in _split_row(line)]
            continue
        cells = _split_row(line)
        row: dict[str, str] = {}
        for idx, col in enumerate(header):
            row[col] = cells[idx] if idx < len(cells) else ""
        rows.append(row)
    if header is None:
        return []
    return rows


def _parse_key_values(text: str) -> dict[str, str]:
    """Extract ``key: value`` / ``key=value`` fields from ``text``."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = _KV_RE.match(line.strip())
        if match:
            values[match.group(1)] = match.group(2).strip()
    return values


def _has_structure(text: str) -> bool:
    """True when ``text`` looks like structured table / key-value output."""
    return bool(_parse_table(text)) or bool(_parse_key_values(text)) or any(
        "|" in line or "\t" in line for line in text.splitlines()
    )


def _word_in(text: str, word: str) -> bool:
    """True when ``word`` appears as a standalone token in ``text``.

    Avoids substring false positives (e.g. ``age`` matching ``storage``).
    """
    return re.search(
        r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", text
    ) is not None


def _detect_subcommand(text: str, known: tuple[str, ...]) -> str | None:
    """Return the first known subcommand token found in ``text``."""
    for token in text.split():
        candidate = token.lstrip("-")
        if candidate in known:
            return candidate
    return None


def _json_scalar(value) -> str:
    """Coerce one JSON value into a short string for key/value output."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


class AnsibleParser(_CliParser):
    """Ansible: ``ansible <host> -m <module>`` and ``ansible-inventory --list``."""

    name = "ansible"
    PRIMARY_SUBCOMMAND = "ansible"
    SUBCOMMANDS = ("inventory", "playbook", "ansible")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        if _HOST_STATUS_RE.search(clean):
            return True
        stripped = clean.strip()
        if stripped.startswith("{") and '"' in clean:
            return True
        return "ansible" in clean.lower() and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        key_values: dict[str, str] = _parse_key_values(text)
        rows: list[dict[str, str]] = []

        # ansible-inventory --list emits JSON.
        stripped = text.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                key_values = {k: _json_scalar(v) for k, v in data.items()}
            elif isinstance(data, list):
                rows = [{"item": _json_scalar(v)} for v in data]

        # ansible <host> -m ping style:  host | STATUS => {...}
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            match = _HOST_STATUS_RE.match(line.strip())
            if not match:
                continue
            host, status = match.group(1), match.group(2)
            payload_lines = [match.group(3).strip()]
            # Collect indented continuation lines (multi-line JSON payload),
            # including a lone closing bracket that ends the payload.
            j = idx + 1
            while j < len(lines) and lines[j]:
                stripped_j = lines[j].strip()
                if lines[j][0] not in " \t" and stripped_j not in ("}", "]"):
                    break
                payload_lines.append(stripped_j)
                j += 1
            payload = " ".join(payload_lines)
            inner: dict[str, str] = {}
            try:
                inner = json.loads(payload) if payload.startswith("{") else {}
            except json.JSONDecodeError:
                inner = {}
            rows.append({
                "host": host,
                "status": status,
                "payload": payload,
                **{k: _json_scalar(v) for k, v in inner.items()},
            })

        if not rows and not key_values:
            rows = _parse_table(text)
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class HelmParser(_CliParser):
    """Helm: ``helm list``, ``helm status <release>``, ``helm repo list``."""

    name = "helm"
    PRIMARY_SUBCOMMAND = "list"
    SUBCOMMANDS = ("list", "status", "repo", "get", "install", "uninstall",
                   "upgrade", "rollback")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "chart") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class ArgoCDParser(_CliParser):
    """Argo CD: ``argocd app list``, ``argocd app get <name>``."""

    name = "argocd"
    PRIMARY_SUBCOMMAND = "app"
    SUBCOMMANDS = ("app", "app list", "app get", "app sync", "login", "logout")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "syncpolicy") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class FluxParser(_CliParser):
    """Flux: ``flux get kustomizations``, ``flux get sources``."""

    name = "flux"
    PRIMARY_SUBCOMMAND = "get"
    SUBCOMMANDS = ("get", "source", "kustomization", "helmrelease", "notify")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "age") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class TalosctlParser(_CliParser):
    """Talosctl: ``talosctl get nodes``, ``talosctl get clusters``."""

    name = "talosctl"
    PRIMARY_SUBCOMMAND = "get"
    SUBCOMMANDS = ("get", "nodes", "clusters", "version", "dashboard")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "role") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class CiliumParser(_CliParser):
    """Cilium: ``cilium status``, ``cilium service list``, ``cilium endpoint list``."""

    name = "cilium"
    PRIMARY_SUBCOMMAND = "status"
    SUBCOMMANDS = ("status", "service", "endpoint", "config", "trace")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "controller") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class IstioctlParser(_CliParser):
    """Istioctl: ``istioctl version``, ``istioctl proxy-config``."""

    name = "istioctl"
    PRIMARY_SUBCOMMAND = "version"
    SUBCOMMANDS = ("version", "proxy-config", "analyze", "dashboard")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "mesh") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class VeleroParser(_CliParser):
    """Velero: ``velero get backups``, ``velero get restore``."""

    name = "velero"
    PRIMARY_SUBCOMMAND = "get"
    SUBCOMMANDS = ("get", "backup", "restore", "schedule", "delete")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "expires") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class KubebuilderParser(_CliParser):
    """Kubebuilder: ``kubebuilder version``, ``kubebuilder create api``."""

    name = "kubebuilder"
    PRIMARY_SUBCOMMAND = "version"
    SUBCOMMANDS = ("version", "create", "init", "edit")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "version") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


class OperatorSdkParser(_CliParser):
    """Operator SDK: ``operator-sdk version``, ``operator-sdk generate``."""

    name = "operator-sdk"
    PRIMARY_SUBCOMMAND = "version"
    SUBCOMMANDS = ("version", "generate", "run", "bundle")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        return _word_in(clean.lower(), "commit") and _has_structure(clean)

    def parse(self, text: str) -> ParsedOutput:
        subcommand = _detect_subcommand(text, self.SUBCOMMANDS) or self.PRIMARY_SUBCOMMAND
        rows = _parse_table(text)
        key_values = _parse_key_values(text)
        # Key/value output (e.g. ``version: 1.22.0``) is sometimes misread as a
        # degenerate single-column table.  Prefer the key/value interpretation
        # when that happens.
        if key_values and rows and all(len(row) <= 1 for row in rows):
            rows = []
        if not rows and not key_values and text.strip():
            rows = [{"output": line} for line in text.splitlines() if line.strip()]
        return ParsedOutput(tool=self.name, command=self.name,
                            subcommand=subcommand, rows=rows,
                            key_values=key_values, raw=text)


# --------------------------------------------------------------------------- #
# Concrete parsers (registration order = significance order)
# --------------------------------------------------------------------------- #


class TscParser(_BaseParser):
    """TypeScript compiler: ``error TS2451 file.ts(10,5): ...``"""

    name = "tsc"
    ERROR_RE = re.compile(r"error TS\d+")
    # A compiler diagnostic line is path-located or starts with the code; a
    # raw ``error TS`` substring in source prose/comment is not enough.
    DIAGNOSTIC_RE = re.compile(
        r"^\s*(?:"
        r"\S[^\n]*?\(\d{1,7},\d{1,7}\):\s*"
        r"|(?:[A-Za-z]:)?[^\s:]+:\d{1,7}:\d{1,7}:?\s*(?:-\s*)?"
        r"|[^\s:]+:\s*"
        r")error TS\d+",
        re.MULTILINE,
    )
    BARE_DIAGNOSTIC_RE = re.compile(r"^\s*error TS\d+", re.MULTILINE)
    FAIL_RE = ERROR_RE
    SUMMARY_RE = re.compile(r"Found \d+ errors?\b")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = (2 * len(self.DIAGNOSTIC_RE.findall(clean))
                 + len(self.BARE_DIAGNOSTIC_RE.findall(clean)))
        if score == 0:
            return False
        if self.SUMMARY_RE.search(clean):
            score += 1
        return score >= 2

    def compress(self, text: str, limits: Limits) -> CompressedResult:
        if not self.detect(text):
            return CompressedResult(text=text, changed=False)
        return self._compiler_summary(text, limits)

    def extract_evidence(self, text: str) -> Evidence:
        lines = _split_lines(text)
        errors = [ln.rstrip("\n") for ln in lines
                  if self.ERROR_RE.search(self._clean(ln))]
        return Evidence(family=self.name, failures=tuple(errors),
                        errors=tuple(errors), failed=len(errors),
                        total=len(errors))


class JestParser(_BaseParser):
    name = "jest"
    FAIL_RE = re.compile(r"[✕●]\s|Expected:|Received:|^\s+at\s")
    SUMMARY_RE = re.compile(r"Tests:")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if re.search(r"(?m)^\s*(?:PASS|FAIL)\s", clean):
            score += 1
        if "Test Suites:" in clean:
            score += 2
        if "Tests:" in clean:
            score += 1
        if re.search(r"\b●\s", clean):
            score += 1
        return score >= 2

    def extract_evidence(self, text: str) -> Evidence:
        ev = super().extract_evidence(text)
        lines = _split_lines(text)
        errors = [lines[i].rstrip("\n") for i in range(len(lines))
                  if re.search(r"Expected:|Received:",
                               self._clean(lines[i]))]
        return Evidence(family=ev.family, failures=ev.failures,
                        errors=tuple(errors), summary=ev.summary,
                        passed=ev.passed, failed=ev.failed, total=ev.total)


class VitestParser(_BaseParser):
    name = "vitest"
    FAIL_RE = re.compile(r"\b×\s|AssertionError:|Expected:|Received:|^\s+at\s")
    SUMMARY_RE = re.compile(r"Test Files|Tests ")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if "Test Files" in clean:
            score += 3
        if re.search(r"(?m)^\s*FAIL\s", clean):
            score += 1
        if re.search(r"\b×\s", clean):
            score += 1
        if re.search(r"Tests ", clean):
            score += 1
        return score >= 3


class PytestParser(_BaseParser):
    name = "pytest"
    FAIL_RE = re.compile(r"\bFAILED\b|^\s*E\s+|Error\b|Traceback"
                         r"|^\s*assert ")
    WIDE_FAIL_RE = re.compile(r"\bFAILED\b|^\s*E\s+|Error\b|Traceback"
                              r"|^\s*assert |^_{3,}.*_{3,}\s*$")
    SUMMARY_RE = re.compile(r"short test summary info| passed | failed,"
                            r"| passed in | failed in ")

    def _failure_re(self, widen_failures: bool = True) -> re.Pattern[str]:
        return self.WIDE_FAIL_RE if widen_failures else self.FAIL_RE

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if "test session starts" in clean:
            score += 2
        if re.search(r"\bPASSED\b", clean):
            score += 1
        if re.search(r"\bFAILED\b", clean):
            score += 1
        if "FAILURES" in clean:
            score += 2
        if "short test summary info" in clean:
            score += 2
        return score >= 3


class CargoTestParser(_BaseParser):
    name = "cargo-test"
    FAIL_RE = re.compile(r"\.\.\.\s+FAILED\s*$|panicked|panic:"
                         r"|^test result: FAILED")
    SUMMARY_RE = re.compile(r"test result:|failures:")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if "test result:" in clean:
            score += 3
        if re.search(r"(?m)^test .*\.\.\. (ok|FAILED)\s*$", clean):
            score += 2
        if "running " in clean:
            score += 1
        if "failures:" in clean:
            score += 2
        return score >= 3


class GoTestParser(_BaseParser):
    name = "go-test"
    FAIL_RE = re.compile(r"^--- FAIL:|panic:|expected |got |\bError\b")
    # Only the final package/summary lines belong here. ``--- PASS`` lines are
    # ordinary passing tests and must collapse instead of keeping the log whole.
    SUMMARY_RE = re.compile(
        r"^(?:ok\b|FAIL\b|PASS\s*$|\?\s+\S+\s+\[no test files\])")
    CONTEXT = 3

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if "--- FAIL:" in clean:
            score += 3
        if "--- PASS:" in clean:
            score += 1
        if re.search(r"^ok\s+\S+\s+\d", clean, re.M):
            score += 1
        if re.search(r"^PASS\s*$", clean, re.M):
            score += 1
        if re.search(r"^FAIL\s", clean, re.M):
            score += 2
        return score >= 3


class MypyParser(_BaseParser):
    name = "mypy"
    ERROR_RE = re.compile(r":\s*error:")
    FAIL_RE = ERROR_RE
    SUMMARY_RE = re.compile(r"Found \d+ error")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if self.ERROR_RE.search(clean):
            score += 2
        if re.search(r"\bnote:\b", clean):
            score += 1
        if re.search(r"Found \d+ errors?", clean):
            score += 2
        return score >= 3

    def extract_evidence(self, text: str) -> Evidence:
        lines = _split_lines(text)
        errors = [ln.rstrip("\n") for ln in lines
                  if self.ERROR_RE.search(self._clean(ln))]
        return Evidence(family=self.name, failures=tuple(errors),
                        errors=tuple(errors), failed=len(errors),
                        total=len(errors))


class CargoCheckParser(_BaseParser):
    name = "cargo-check"
    ERROR_RE = re.compile(r"error\[E\d+\]")
    FAIL_RE = re.compile(r"error\[|error:|warning:")
    SUMMARY_RE = re.compile(r"error: could not compile|warning: unused")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if self.ERROR_RE.search(clean):
            score += 4
        if re.search(r"--> [^\s:]+:\d+:\d+", clean):
            score += 1
        if "error: could not compile" in clean:
            score += 2
        return score >= 4


class GoCompilerParser(_BaseParser):
    """Go compiler: ``./main.go:7:16: cannot use ...``"""

    name = "go-compiler"
    ERROR_RE = re.compile(r"^\./[^\s:]+:\d+:\d+:", re.M)
    FAIL_RE = ERROR_RE
    SUMMARY_RE = _NEVER_RE

    def detect(self, text: str) -> bool:
        return bool(self.ERROR_RE.search(_strip_ansi(text)))

    def compress(self, text: str, limits: Limits) -> CompressedResult:
        if not self.detect(text):
            return CompressedResult(text=text, changed=False)
        return self._compiler_summary(text, limits)


class PythonTracebackParser(_BaseParser):
    name = "python-traceback"
    TRACEBACK_RE = re.compile("^Traceback " + re.escape("(most recent call last):") + "[ \t]*$", re.M)
    FAIL_RE = re.compile(r".*")
    SUMMARY_RE = _NEVER_RE

    def detect(self, text: str) -> bool:
        return bool(self.TRACEBACK_RE.search(_strip_ansi(text)))

    def extract_evidence(self, text: str) -> Evidence:
        return Evidence(family=self.name, failures=(text,), errors=(text,),
                        failed=1, total=1)


class NodeStackTraceParser(_BaseParser):
    name = "node-stack-trace"
    ERROR_RE = re.compile(r"\b(Error|TypeError|ReferenceError|SyntaxError"
                          r"|RangeError):")
    FAIL_RE = re.compile(r"^\s+at\s|(Error|TypeError|ReferenceError"
                         r"|SyntaxError|RangeError):")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if self.ERROR_RE.search(clean):
            score += 2
        if re.search(r"(?m)^\s+at\s", clean):
            score += 2
        return score >= 3


class ESLintParser(_BaseParser):
    name = "eslint"
    FAIL_RE = re.compile(r"\b(error|warning)\s+")
    SUMMARY_RE = re.compile(r"problems")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if re.search(r"\bproblems\b", clean):
            score += 2
        if re.search(r"\bno-[a-z]+\b", clean):
            score += 2
        if re.search(r"(?m)^\./\S+\s*$", clean):
            score += 1
        if self.FAIL_RE.search(clean):
            score += 1
        # A source comment can mention a rule id and the word error; require a
        # second lint signal so an eslint-disable header is not a report.
        return score >= 4


class NpmParser(_BaseParser):
    name = "npm"
    ERR_RE = re.compile(r"npm ERR!")
    FAIL_RE = ERR_RE
    SUMMARY_RE = _NEVER_RE

    def detect(self, text: str) -> bool:
        return bool(self.ERR_RE.search(_strip_ansi(text)))

    def extract_evidence(self, text: str) -> Evidence:
        lines = _split_lines(text)
        errs = [ln.rstrip("\n") for ln in lines
                if self.ERR_RE.search(self._clean(ln))]
        return Evidence(family=self.name, failures=tuple(errs),
                        errors=tuple(errs), failed=len(errs), total=len(errs))


class PnpmParser(_BaseParser):
    name = "pnpm"
    FAIL_RE = re.compile(r"(?m)^error |ECONNREFUSED|ETIMEDOUT|fetch failed")
    SUMMARY_RE = _NEVER_RE

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if "::::::::::" in clean:
            score += 3
        if re.search(r"(?m)^error ", clean):
            score += 1
        if "ECONNREFUSED" in clean or "ETIMEDOUT" in clean:
            score += 1
        return score >= 4


class YarnParser(_BaseParser):
    name = "yarn"
    FAIL_RE = re.compile(r"(?m)^error |^\s+at\s|Couldn't|version not")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if re.search(r"(?m)^yarn (add|install) v", clean):
            score += 2
        if re.search(r"error Error:", clean):
            score += 2
        if re.search(r"\[\d/4\]", clean):
            score += 1
        return score >= 4


class DockerBuildParser(_BaseParser):
    name = "docker"
    STEP_RE = re.compile(r"(?m)^#\d+\s+\[\d+/\d+\]")
    FAIL_RE = re.compile(r"ERROR:|failed to solve|failed|exit code"
                         r"|did not complete successfully")
    SUMMARY_RE = re.compile(r"failed to solve|ERROR:")

    def detect(self, text: str) -> bool:
        clean = _strip_ansi(text)
        score = 0
        if self.STEP_RE.search(clean):
            score += 3
        if "ERROR:" in clean:
            score += 2
        if "failed to solve" in clean:
            score += 2
        return score >= 4


# --------------------------------------------------------------------------- #
# Tabular parser: CSV, TSV, Markdown and SQL-style pipe tables
# --------------------------------------------------------------------------- #

def _table_line_body(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith("\n") or line.endswith("\r"):
        return line[:-1]
    return line


def _split_pipe_row(body: str) -> tuple[str, ...]:
    value = body.strip()
    if value.startswith("|") and value.endswith("|"):
        value = value[1:-1]
    elif value.startswith("|"):
        value = value[1:]
    return tuple(part.strip() for part in value.split("|"))


def _valid_header(cells: tuple[str, ...]) -> bool:
    if len(cells) < 2 or len(cells) > _MAX_TABLE_COLUMNS:
        return False
    named = [cell.strip() for cell in cells]
    if sum(1 for cell in named if cell) < 2:
        return False
    for cell in named:
        if not cell or len(cell) > 128:
            return False
        if not _HEADER_CELL_RE.match(cell):
            return False
        if cell.endswith((".", "?", "!")):
            return False
    return True


def _is_pipe_separator(body: str) -> bool:
    separator = body.strip()
    return (bool(separator) and "-" in separator
            and _TABLE_SEPARATOR_RE.fullmatch(separator) is not None
            and ("|" in separator or "+" in separator))


def _parse_pipe_block(lines: list[str], bodies: list[str], *, header_index: int,
                      separator_index: int, end_index: int,
                      allow_marker: bool,
                      min_rows: int) -> _TabularShape | None:
    if header_index < 0 or separator_index != header_index + 1:
        return None
    if end_index > len(lines) or end_index - separator_index - 1 < min_rows:
        return None
    for body in bodies[header_index:end_index]:
        if not body.strip() or "\r" in body:
            return None
    if "|" not in bodies[header_index]:
        return None
    if not _is_pipe_separator(bodies[separator_index]):
        return None
    header_cells = _split_pipe_row(bodies[header_index])
    if not _valid_header(header_cells):
        return None
    rows: list[_TabularRow] = []
    for index in range(separator_index + 1, end_index):
        body = bodies[index].strip()
        if "|" not in body:
            return None
        cells = _split_pipe_row(body)
        if len(cells) != len(header_cells):
            return None
        if not any(cell.strip() for cell in cells):
            return None
        if not allow_marker and _MARKER_PRESENT_LITERAL in body:
            return None
        rows.append(_TabularRow(index, cells, lines[index]))
    if len(rows) < min_rows or len(rows) > _MAX_TABLE_ROWS:
        return None
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    return _TabularShape(
        format="markdown" if "|" in bodies[separator_index] else "pipe",
        delimiter="|",
        header_cells=header_cells,
        header_index=header_index,
        separator_index=separator_index,
        data=tuple(rows),
        lines=tuple(lines),
        newline=newline,
        ends_with_newline=lines[-1].endswith(("\n", "\r")),
    )


def _parse_pipe_table(lines: list[str], *, allow_marker: bool,
                      min_rows: int) -> _TabularShape | None:
    if len(lines) < min_rows + 2:
        return None
    bodies = [_table_line_body(line) for line in lines]
    if any("\r" in body for body in bodies):
        return None
    pure = _parse_pipe_block(
        lines, bodies, header_index=0, separator_index=1,
        end_index=len(lines), allow_marker=allow_marker, min_rows=min_rows)
    if pure is not None:
        return pure
    # A shell command echo before a psql-style table and a row-count/footer
    # after it are context, not data. Keep those lines untouched and compress
    # only the contiguous pipe block between them.
    if len(lines) < min_rows + 3:
        return None
    for separator_index in range(1, len(lines) - min_rows - 1):
        if not _is_pipe_separator(bodies[separator_index]):
            continue
        header_index = separator_index - 1
        if "|" not in bodies[header_index]:
            continue
        prefix = bodies[:header_index]
        if len(prefix) > 8 or any("|" in body for body in prefix):
            continue
        if any("\r" in body for body in prefix):
            continue
        try:
            if sum(len(body.encode("utf-8")) for body in prefix) > 4_096:
                continue
        except UnicodeEncodeError:
            return None
        end_index = separator_index + 1
        while end_index < len(lines) and "|" in bodies[end_index]:
            end_index += 1
        suffix = bodies[end_index:]
        if len(suffix) > 32 or any("|" in body for body in suffix):
            continue
        if any("\r" in body for body in suffix):
            continue
        try:
            if sum(len(body.encode("utf-8")) for body in suffix) > 4_096:
                continue
        except UnicodeEncodeError:
            return None
        embedded = _parse_pipe_block(
            lines, bodies, header_index=header_index,
            separator_index=separator_index, end_index=end_index,
            allow_marker=allow_marker, min_rows=min_rows)
        if embedded is not None:
            return embedded
    return None


def _parse_delimited_table(lines: list[str], *, allow_marker: bool,
                           min_rows: int) -> _TabularShape | None:
    if len(lines) < min_rows + 1:
        return None
    bodies = [_table_line_body(line) for line in lines]
    for body in bodies:
        if not body.strip() or "\r" in body:
            return None
    first = bodies[0]
    if "\t" in first:
        delimiter, fmt = "\t", "tsv"
    elif "," in first:
        delimiter, fmt = ",", "csv"
    else:
        return None
    parsed: list[tuple[int, tuple[str, ...], str]] = []
    header_cells: tuple[str, ...] = ()
    for index, (line, body) in enumerate(zip(lines, bodies)):
        if not allow_marker and _MARKER_PRESENT_LITERAL in body:
            return None
        try:
            cells = next(csv.reader([body], delimiter=delimiter,
                                    quotechar='"', strict=True))
        except (csv.Error, StopIteration):
            return None
        if len(cells) > _MAX_TABLE_COLUMNS:
            return None
        if index == 0:
            header_cells = tuple(cell.strip() for cell in cells)
            if not _valid_header(header_cells):
                return None
        parsed.append((index, tuple(cells), line))
    width = len(header_cells)
    rows: list[_TabularRow] = []
    for index, cells, line in parsed[1:]:
        if len(cells) != width:
            return None
        if not any(cell.strip() for cell in cells):
            return None
        rows.append(_TabularRow(index, tuple(cell.strip() for cell in cells), line))
    if len(rows) < min_rows or len(rows) > _MAX_TABLE_ROWS:
        return None
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    return _TabularShape(
        format=fmt,
        delimiter=delimiter,
        header_cells=header_cells,
        header_index=0,
        separator_index=None,
        data=tuple(rows),
        lines=tuple(lines),
        newline=newline,
        ends_with_newline=lines[-1].endswith(("\n", "\r")),
    )


def _parse_tabular_table(text: str, *, allow_marker: bool = False,
                         min_rows: int = 8) -> _TabularShape | None:
    if not text or not _within_parser_input_cap(text):
        return None
    if not allow_marker and _MARKER_PRESENT_LITERAL in text:
        return None
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped or stripped[0] in "{[<":
        return None
    lines = _split_lines(text)
    if len(lines) < 2 or len(lines) > _MAX_TABLE_ROWS + 2:
        return None
    pipe = _parse_pipe_table(lines, allow_marker=allow_marker,
                             min_rows=min_rows)
    if pipe is not None:
        return pipe
    return _parse_delimited_table(lines, allow_marker=allow_marker,
                                  min_rows=min_rows)


def _format_marker_row(shape: _TabularShape, marker: str) -> str:
    cells = [marker] + [""] * (len(shape.header_cells) - 1)
    if shape.format in {"csv", "tsv"}:
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=shape.delimiter,
                            lineterminator="", quotechar='"', doublequote=True)
        writer.writerow(cells)
        return buffer.getvalue()
    header = _table_line_body(shape.lines[shape.header_index]).strip()
    outer = header.startswith("|") and header.endswith("|")
    joined = " | ".join(cell.replace("|", "/") for cell in cells)
    return f"| {joined} |" if outer else joined


class TabularParser(Parser):
    """Conservative parser for CSV, TSV, Markdown and SQL-style pipe tables."""

    name = "tabular"
    active_mode_only = True

    def detect(self, text: str) -> bool:
        return _parse_tabular_table(text, allow_marker=False, min_rows=8) is not None

    def extract_evidence(self, text: str) -> Evidence:
        shape = _parse_tabular_table(text, allow_marker=True, min_rows=1)
        if shape is None:
            return Evidence(family=self.name)
        failures = [
            _table_line_body(row.raw).strip()
            for row in shape.data
            if _TABLE_ANOMALY_RE.search(" ".join(row.cells))
        ]
        total = len(shape.data)
        return Evidence(
            family=self.name,
            failures=tuple(failures),
            errors=tuple(failures),
            summary=(f"{len(shape.header_cells)} columns, {total} rows"
                     f" ({shape.format})"),
            passed=max(0, total - len(failures)),
            failed=len(failures),
            total=total,
        )

    def find_repetitive_sections(self, text: str) -> list[Section]:
        return []

    def compress(self, text: str, limits: Limits) -> CompressedResult:
        if not limits.widen_failures:
            return CompressedResult(text=text, changed=False)
        shape = _parse_tabular_table(text, allow_marker=False, min_rows=8)
        if shape is None:
            return CompressedResult(text=text, changed=False)
        total_bytes = _utf8_bytes(text)
        if total_bytes <= 1:
            return CompressedResult(text=text, changed=False)

        selected: set[int] = {shape.header_index}
        if shape.separator_index is not None:
            selected.add(shape.separator_index)
        count = len(shape.data)
        for row in shape.data[: min(_TABLE_HEAD_ROWS, count)]:
            selected.add(row.line_index)
        for row in shape.data[max(0, count - _TABLE_TAIL_ROWS):]:
            selected.add(row.line_index)

        anomaly: list[int] = []
        for row in shape.data:
            if row.line_index in selected:
                continue
            if _TABLE_ANOMALY_RE.search(" ".join(row.cells)):
                anomaly.append(row.line_index)
        selected.update(anomaly[:_MAX_TABLE_SPECIAL_ROWS])

        extrema: list[int] = []
        for column in range(len(shape.header_cells)):
            low = high = None
            low_line = high_line = None
            for row in shape.data:
                value_text = row.cells[column].strip()
                if not value_text or not _NUMBER_CELL_RE.fullmatch(value_text):
                    continue
                try:
                    value = Decimal(value_text)
                except InvalidOperation:
                    continue
                if low is None or value < low:
                    low, low_line = value, row.line_index
                if high is None or value > high:
                    high, high_line = value, row.line_index
            if low_line is not None:
                extrema.append(low_line)
            if high_line is not None:
                extrema.append(high_line)
        selected.update(extrema)

        prefix = "".join(shape.lines[index]
                         for index in range(0, shape.header_index))
        table_body = "".join(shape.lines[index] for index in sorted(selected))
        last_table_line = shape.data[-1].line_index
        suffix = "".join(shape.lines[index]
                         for index in range(last_table_line + 1, len(shape.lines)))
        body = prefix + table_body
        if not body.endswith(("\n", "\r")):
            body += shape.newline
        body_bytes = _utf8_bytes(body)
        if body_bytes >= total_bytes:
            return CompressedResult(text=text, changed=False)
        omitted = total_bytes - body_bytes
        marker = _sutra_bounds_marker(
            omitted=omitted,
            total_bytes=total_bytes,
            lines=len(shape.lines),
            ref_id=limits.ref_id,
            ttl_hours=limits.ttl_hours,
            quote="'",
        )
        marker_row = _format_marker_row(shape, marker)
        if suffix:
            final = body + marker_row + shape.newline + suffix
        else:
            final = body + marker_row
            if shape.ends_with_newline:
                final += shape.newline
        final_bytes = _utf8_bytes(final)
        if final_bytes >= total_bytes or final_bytes > limits.max_bytes:
            return CompressedResult(text=text, changed=False)
        check = _parse_tabular_table(final, allow_marker=True, min_rows=1)
        if (check is None or check.format != shape.format
                or check.delimiter != shape.delimiter
                or check.header_cells != shape.header_cells
                or not any("[sutra: partial" in row.raw for row in check.data)):
            return CompressedResult(text=text, changed=False)
        return CompressedResult(
            text=final,
            changed=True,
            rule=self.name,
            omitted_bytes=total_bytes - final_bytes,
            partial=True,
            marker_embedded=True,
        )


# --------------------------------------------------------------------------- #
# Structured test-report parsers: JUnit XML, pytest JSON, Jest JSON
# --------------------------------------------------------------------------- #

class _TestReportParser(Parser):
    name = ""
    active_mode_only = True
    handles_json_reports = False

    def _parse(self, text: str) -> _ReportSummary | None:
        raise NotImplementedError

    def detect(self, text: str) -> bool:
        return self._parse(text) is not None

    def extract_evidence(self, text: str) -> Evidence:
        report = self._parse(text)
        if report is None:
            return Evidence(family=self.name)
        failures = tuple(f"{item.status} {item.name}"
                         + (f": {item.message}" if item.message else "")
                         for item in report.failures)
        summary = (f"passed={report.passed} failed={report.failed} "
                   f"errors={report.errors} skipped={report.skipped} "
                   f"total={report.total}")
        return Evidence(
            family=self.name,
            failures=failures,
            errors=failures,
            summary=summary,
            passed=report.passed,
            failed=report.failed,
            total=report.total,
        )

    def find_repetitive_sections(self, text: str) -> list[Section]:
        return []

    def _render(self, report: _ReportSummary) -> str:
        lines = [
            f"sutra test report: {report.family}",
            (f"summary: passed={report.passed} failed={report.failed} "
             f"errors={report.errors} skipped={report.skipped} "
             f"total={report.total}"),
            f"failures: {len(report.failures)}",
        ]
        for index, item in enumerate(report.failures, 1):
            label = f"[{index}] {item.status} {item.name}"
            if item.location:
                label += f" ({item.location})"
            lines.append(label)
            if item.kind:
                lines.append(f"type: {item.kind}")
            if item.message:
                lines.append(f"message: {item.message}")
            if item.details:
                lines.append("details:")
                for detail in item.details.splitlines() or [""]:
                    lines.append(f"  {detail}")
        return "\n".join(lines) + "\n"

    def compress(self, text: str, limits: Limits) -> CompressedResult:
        if not limits.widen_failures:
            return CompressedResult(text=text, changed=False)
        report = self._parse(text)
        if report is None or report.total <= 0:
            return CompressedResult(text=text, changed=False)
        base = self._render(report)
        total_bytes = _utf8_bytes(text)
        base_bytes = _utf8_bytes(base)
        if base_bytes >= total_bytes:
            return CompressedResult(text=text, changed=False)
        lines = _line_count(text)
        marker = _sutra_bounds_marker(
            omitted=total_bytes - base_bytes,
            total_bytes=total_bytes,
            lines=lines,
            ref_id=limits.ref_id,
            ttl_hours=limits.ttl_hours,
        )
        final = base.rstrip("\r\n") + "\n" + marker + "\n"
        final_bytes = _utf8_bytes(final)
        if final_bytes >= total_bytes or final_bytes > limits.max_bytes:
            return CompressedResult(text=text, changed=False)
        return CompressedResult(
            text=final,
            changed=True,
            rule=self.name,
            omitted_bytes=total_bytes - final_bytes,
            partial=True,
            marker_embedded=True,
        )


def _int_value(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _count_or(value: object, fallback: int) -> int:
    found = _int_value(value)
    return fallback if found is None else found


class JUnitXmlParser(_TestReportParser):
    """JUnit XML reports: ``<testsuites>`` / ``<testsuite>`` with testcases."""

    name = "junit-xml"
    _FORBIDDEN = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.I)

    def _parse(self, text: str) -> _ReportSummary | None:
        if not text or not _within_parser_input_cap(text):
            return None
        stripped = text.lstrip("\ufeff \t\r\n")
        if not stripped.startswith("<"):
            return None
        if self._FORBIDDEN.search(text):
            return None
        try:
            parser = ET.XMLParser()
            root = ET.fromstring(stripped, parser=parser)
        except (ET.ParseError, ValueError, TypeError, RecursionError):
            return None
        except Exception:
            return None
        if _local_tag(root.tag) not in {"testsuite", "testsuites"}:
            return None
        passed = failed = errors = skipped = 0
        failures: list[_ReportFailure] = []
        for case in root.iter():
            if _local_tag(case.tag) != "testcase":
                continue
            name = (case.get("name") or "").strip()
            classname = (case.get("classname") or "").strip()
            location = (case.get("file") or "").strip()
            display = f"{classname}::{name}" if classname and name else (
                name or classname or "testcase")
            failure_children = []
            skipped_children = []
            for child in list(case):
                tag = _local_tag(child.tag)
                if tag in {"failure", "error"}:
                    failure_children.append((tag, child))
                elif tag == "skipped":
                    skipped_children.append(child)
            if any(tag == "error" for tag, _ in failure_children):
                errors += 1
            elif any(tag == "failure" for tag, _ in failure_children):
                failed += 1
            elif skipped_children:
                skipped += 1
            else:
                passed += 1
            for tag, child in failure_children:
                message = (child.get("message") or "").strip()
                kind = (child.get("type") or "").strip()
                details = "".join(child.itertext())
                if details and not details.endswith("\n"):
                    details += "\n"
                if not message and details:
                    message = next(
                        (line.strip() for line in details.splitlines()
                         if line.strip()), "")
                failures.append(_ReportFailure(
                    status="ERROR" if tag == "error" else "FAILED",
                    name=display,
                    message=message,
                    details=details,
                    location=location,
                    kind=kind,
                ))
        total = passed + failed + errors + skipped
        if total <= 0:
            return None
        return _ReportSummary(
            family=self.name,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            failures=tuple(failures),
        )


def _json_details(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


def _pytest_outcome(test: dict) -> str:
    outcome = test.get("outcome")
    if isinstance(outcome, str) and outcome:
        candidate = outcome
    else:
        candidate = "passed"
    phases = []
    for phase_name in ("setup", "call", "teardown"):
        phase = test.get(phase_name)
        if isinstance(phase, dict) and isinstance(phase.get("outcome"), str):
            phases.append(phase["outcome"])
    if "error" in phases:
        return "error"
    if "failed" in phases:
        return "failed"
    if isinstance(test.get("outcome"), str):
        return candidate
    if "skipped" in phases:
        return "skipped"
    if phases:
        return phases[-1]
    return candidate


def _pytest_details(test: dict) -> tuple[str, str]:
    messages: list[str] = []
    details: list[str] = []
    for phase_name in ("setup", "call", "teardown"):
        phase = test.get(phase_name)
        if not isinstance(phase, dict):
            continue
        for key in ("message", "longrepr", "crash", "traceback", "stdout",
                    "stderr", "reason", "errno"):
            if key not in phase or phase.get(key) in (None, "", [], {}):
                continue
            value = phase[key]
            if key == "crash" and isinstance(value, dict):
                crash_text = []
                for field in ("path", "lineno", "message"):
                    if value.get(field) not in (None, ""):
                        crash_text.append(f"{field}={value[field]}")
                rendered = " ".join(crash_text) or _json_details(value)
                if value.get("message") and not messages:
                    messages.append(str(value["message"]))
                details.append(f"{phase_name}.crash: {rendered}")
            else:
                rendered = _json_details(value)
                if key == "message" and rendered and not messages:
                    messages.append(rendered)
                if key in {"stdout", "stderr"}:
                    details.append(f"{phase_name}.{key}:\n{rendered}")
                else:
                    details.append(f"{phase_name}.{key}: {rendered}")
    for key in ("message", "longrepr", "crash", "traceback", "stdout", "stderr"):
        if key not in test or test.get(key) in (None, "", [], {}):
            continue
        value = test[key]
        if key == "crash" and isinstance(value, dict):
            if value.get("message") and not messages:
                messages.append(str(value["message"]))
            details.append(f"item.crash: {_json_details(value)}")
        else:
            rendered = _json_details(value)
            if key == "message" and rendered and not messages:
                messages.append(rendered)
            details.append(f"item.{key}: {rendered}")
    message = messages[0] if messages else ""
    if not message and details:
        message = next((line.strip() for line in details[0].splitlines()
                        if line.strip()), "")
    return message, "\n".join(details)


class PytestJsonParser(_TestReportParser):
    """pytest-json-report output: ``{"tests": [...], "summary": {...}}``."""

    name = "pytest-json"
    handles_json_reports = True
    _KNOWN_OUTCOMES = frozenset({
        "passed", "failed", "error", "skipped", "xfailed", "xpassed", "notrun",
    })

    def _parse(self, text: str) -> _ReportSummary | None:
        data = _json_report_load(text)
        if data is None:
            return None
        tests = data.get("tests")
        if not isinstance(tests, list):
            return None
        summary = data.get("summary")
        has_marker = (isinstance(summary, dict) and any(
            key in summary for key in
            ("passed", "failed", "skipped", "error", "errors", "total",
             "collected"))) or "collectors" in data or "exitcode" in data
        if not has_marker:
            return None
        parsed_tests: list[dict] = []
        derived = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        failures: list[_ReportFailure] = []
        for test in tests:
            if not isinstance(test, dict):
                return None
            nodeid = test.get("nodeid")
            if not isinstance(nodeid, str) or not nodeid.strip():
                return None
            outcome = _pytest_outcome(test)
            if outcome not in self._KNOWN_OUTCOMES:
                return None
            parsed_tests.append(test)
            if outcome == "passed":
                derived["passed"] += 1
            elif outcome == "error":
                derived["error"] += 1
            elif outcome == "failed":
                derived["failed"] += 1
            else:
                derived["skipped"] += 1
            if outcome in {"failed", "error"}:
                message, details = _pytest_details(test)
                failures.append(_ReportFailure(
                    status="ERROR" if outcome == "error" else "FAILED",
                    name=nodeid.strip(),
                    message=message,
                    details=details,
                ))
        if not parsed_tests:
            return None
        summary_dict = summary if isinstance(summary, dict) else {}
        passed = _count_or(summary_dict.get("passed"), derived["passed"])
        failed = _count_or(summary_dict.get("failed"), derived["failed"])
        errors = _count_or(
            summary_dict.get("error", summary_dict.get("errors")),
            derived["error"])
        skipped = _count_or(summary_dict.get("skipped"), derived["skipped"])
        derived_total = len(parsed_tests)
        total = _count_or(summary_dict.get("total"),
                          _count_or(summary_dict.get("collected"),
                                    derived_total))
        if total <= 0 or (total == 0 and not parsed_tests):
            return None
        if total < passed + failed + errors + skipped:
            total = passed + failed + errors + skipped
        return _ReportSummary(
            family=self.name,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            failures=tuple(failures),
        )


class JestJsonParser(_TestReportParser):
    """Jest JSON output: ``{"testResults": [{"assertionResults": ...}]}``."""

    name = "jest-json"
    handles_json_reports = True
    _KNOWN_STATUSES = frozenset({
        "passed", "failed", "pending", "todo", "skipped", "disabled", "focused",
    })

    def _parse(self, text: str) -> _ReportSummary | None:
        data = _json_report_load(text)
        if data is None:
            return None
        test_results = data.get("testResults")
        if not isinstance(test_results, list):
            return None
        has_summary = any(
            key in data for key in
            ("numTotalTests", "numPassedTests", "numFailedTests",
             "numPendingTests", "numTodoTests", "success"))
        if not has_summary:
            return None
        derived = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        failures: list[_ReportFailure] = []
        for result in test_results:
            if not isinstance(result, dict):
                return None
            assertions = result.get("assertionResults")
            if not isinstance(assertions, list):
                return None
            suite_name = str(result.get("name") or "").strip()
            failed_in_suite = 0
            for assertion in assertions:
                if not isinstance(assertion, dict):
                    return None
                status = assertion.get("status")
                if not isinstance(status, str):
                    return None
                full_name = assertion.get("fullName")
                title = assertion.get("title")
                if not isinstance(full_name, str) and not isinstance(title, str):
                    return None
                normalized = status.lower()
                if normalized not in self._KNOWN_STATUSES:
                    normalized = "failed" if normalized == "failed" else status
                if normalized == "passed":
                    derived["passed"] += 1
                elif normalized == "failed":
                    derived["failed"] += 1
                elif normalized in {"pending", "todo", "skipped", "disabled"}:
                    derived["skipped"] += 1
                else:
                    derived["failed"] += 1
                messages = assertion.get("failureMessages")
                message_list = messages if isinstance(messages, list) else []
                details_list = assertion.get("failureDetails")
                detail_list = (details_list if isinstance(details_list, list)
                               else [])
                is_failure = normalized == "failed" or bool(message_list)
                if not is_failure:
                    continue
                failed_in_suite += 1
                name = full_name if isinstance(full_name, str) and full_name.strip() else (
                    " ".join([part for part in assertion.get("ancestorTitles", [])
                              if isinstance(part, str)] + (
                                  [title] if isinstance(title, str) else []))
                    or str(title or "(unnamed test)"))
                details_lines: list[str] = []
                for item in message_list:
                    if item not in (None, ""):
                        details_lines.append(_json_details(item))
                for item in detail_list:
                    if item not in (None, ""):
                        details_lines.append(_json_details(item))
                details_text = "\n".join(details_lines)
                message = ""
                if message_list:
                    first = _json_details(message_list[0])
                    message = next((line.strip() for line in first.splitlines()
                                    if line.strip()), "")
                failures.append(_ReportFailure(
                    status="FAILED",
                    name=name,
                    message=message,
                    details=details_text,
                    location=suite_name,
                ))
            if (result.get("status") == "failed" and failed_in_suite == 0
                    and result.get("message")):
                suite_message = _json_details(result.get("message"))
                failure_line = next(
                    (line.strip() for line in suite_message.splitlines()
                     if line.strip()), "")
                failures.append(_ReportFailure(
                    status="ERROR",
                    name=f"{suite_name or 'jest suite'} (suite)",
                    message=failure_line,
                    details=suite_message,
                    location=suite_name,
                ))
        pending = _int_value(data.get("numPendingTests"))
        todo = _int_value(data.get("numTodoTests"))
        summary_skipped = None
        if pending is not None or todo is not None:
            summary_skipped = (pending or 0) + (todo or 0)
            if summary_skipped == 0 and derived["skipped"] > 0:
                summary_skipped = None
        passed = _count_or(data.get("numPassedTests"), derived["passed"])
        failed = _count_or(data.get("numFailedTests"), derived["failed"])
        errors = _count_or(data.get("numRuntimeErrorTestSuites"), 0)
        skipped = _count_or(summary_skipped, derived["skipped"])
        total = _count_or(data.get("numTotalTests"),
                          passed + failed + errors + skipped)
        if total <= 0:
            return None
        if total < passed + failed + errors + skipped:
            total = passed + failed + errors + skipped
        return _ReportSummary(
            family=self.name,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            failures=tuple(failures),
        )


# --------------------------------------------------------------------------- #
# Registry population (specific formats first)
# --------------------------------------------------------------------------- #

register_parser(TscParser())
register_parser(JestParser())
register_parser(VitestParser())
register_parser(PytestParser())
register_parser(CargoTestParser())
register_parser(GoTestParser())
register_parser(MypyParser())
register_parser(CargoCheckParser())
register_parser(GoCompilerParser())
register_parser(PythonTracebackParser())
register_parser(ESLintParser())
register_parser(NpmParser())
register_parser(PnpmParser())
register_parser(YarnParser())
register_parser(DockerBuildParser())
register_parser(NodeStackTraceParser())
# Newer recoverable structured parsers (active modes only; off keeps the
# historical parser set and byte-identical output).
register_parser(JUnitXmlParser())
register_parser(PytestJsonParser())
register_parser(JestJsonParser())
register_parser(TabularParser())

# Structured CLI output parsers for Kubernetes / DevOps tooling (v0.6.1).
register_parser(AnsibleParser())
register_parser(HelmParser())
register_parser(ArgoCDParser())
register_parser(FluxParser())
register_parser(TalosctlParser())
register_parser(CiliumParser())
register_parser(IstioctlParser())
register_parser(VeleroParser())
register_parser(OperatorSdkParser())
register_parser(KubebuilderParser())

PARSER_REGISTRY._freeze()
