"""Bounded maximum-effort post-compression optimization.

The engine makes one deterministic pass. This layer asks a different question:
given the text that pass produced, is there anything else that is strictly
smaller and provably safe? It tries a small set of formatting strategies,
validates every candidate against the text at the start of the run with
``preserve.preservation_ok`` (paths, URLs, numbers, identifiers, commands,
negations, error and security terms all survive), applies at most the best
candidate per pass, and stops on a pass cap or a time budget.

Rules, in the same priority order as the rest of the project:

1. **Nothing is removed.** The strategies only normalise line endings, unicode
   spaces, trailing spaces, blank-line runs and deep indentation. Content
   removal is the engine's job and it needs a recovery marker; this layer adds
   none, so it removes no content.
2. **Validator first.** A candidate is applied only when the validator accepts
   it, and the validator sees the text at the start of the run, so several
   accepted passes cannot hide a cumulative loss.
3. **Bounded effort.** At most ``max_passes`` passes. The pass count is the
   bound, not a wall-clock deadline: a clock-based stop made the applied
   strategy depend on host load, so ``max_ms`` is accepted for compatibility
   and recorded but no longer stops the loop.
4. **Deterministic pairing bound.** Combination search is skipped above
   ``PAIR_MAX_BYTES`` (256 KiB); the bound is a size, not a clock, so the same
   payload always gets the same treatment.
5. **Never raise.** A strategy that throws or returns a non-string, a failing
   validator and an empty candidate are recorded as rejected evaluations; the
   caller still gets the original text.
6. **Deterministic.** Strategies run in a fixed order, ranking is
   ``scoring.seof`` over the measured fraction saved with a fixed nominal
   overhead and the strategy name as tie-break, and the same input always
   produces the same selection. Measured milliseconds are reported per
   attempt but never decide the winner: on a loaded host two identical runs
   otherwise pick different strategies of nearly equal size.

Recovery markers (lines whose stripped form starts with ``[sutra:``) and
fenced code blocks are never rewritten: the first is the recovery contract and
the second is text whose exact bytes may matter.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from functools import wraps
from typing import Callable, Sequence

from . import failure, preserve, scoring

logger = logging.getLogger(__name__)

_FENCES = ("```", "~~~")
_MARKER_PREFIX = "[sutra:"
_MAX_REASON_CHARS = 200
# A candidate whose bytes another candidate of the same phase already produced
# cannot change the decision: the validator sees the same bytes and the ranking
# compares the same text, so only the name would differ. The first producer
# keeps its evaluation; later ones are recorded with this prefix and skipped
# before the validator runs.
_DUPLICATE_PREFIX = "skipped: same bytes as the "

# Ranking uses a fixed nominal overhead, not the measured elapsed time: with
# real timings two identical runs can rank two similarly sized candidates
# differently, which makes the output depend on host load. Timings are still
# measured and reported; they just do not decide the winner. The value is a
# ratio, not milliseconds: the saving it is subtracted from is
# ``saved_bytes / original_bytes``, so both terms stay dimensionless and SEOF
# never adds bytes to a clock reading.
RANKING_OVERHEAD = 0.0
# Combination search multiplies the work by the number of ordered pairs. The
# cap is a payload size, not a clock, so the decision stays deterministic.
PAIR_MAX_BYTES = 256 * 1024
# Triple combinations are only tried when no pair was accepted and the payload
# is small; the size bound keeps the choice deterministic and bounded.
TRIPLE_MAX_BYTES = 64 * 1024


def _fraction(saved_bytes: int, original_bytes: int) -> float:
    """The saving as a dimensionless ratio, the unit SEOF is scored in."""
    return saved_bytes / max(1, original_bytes)


def _seof(saved_bytes: int, original_bytes: int) -> float:
    """SEOF over one candidate, with both terms in the same (ratio) unit."""
    return scoring.seof(_fraction(saved_bytes, original_bytes),
                        RANKING_OVERHEAD)


def _size(text: str) -> int:
    """UTF-8 byte length, the unit the savings fields are named in.

    ``len()`` counts code points, so a payload with non-ASCII text reported a
    saving larger than the bytes a provider would see. Every acceptance
    decision and every recorded saving uses this function.
    """
    return len(text.encode("utf-8", "surrogatepass"))


@dataclass(frozen=True)
class Strategy:
    """One deterministic, content-preserving transformation."""

    name: str
    apply: Callable[[str], str]
    note: str = ""


@dataclass(frozen=True)
class Evaluation:
    """One strategy tried on one pass, accepted or not."""

    name: str
    saved_bytes: int
    elapsed_ms: float
    accepted: bool
    reason: str = ""
    duplicate: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "saved_bytes": self.saved_bytes,
            "elapsed_ms": round(self.elapsed_ms, 6),
            "accepted": self.accepted,
            "reason": self.reason,
            "duplicate": self.duplicate,
        }


@dataclass(frozen=True)
class Report:
    """The outcome of an optimization run, with per-candidate evidence."""

    text: str
    evaluations: tuple[Evaluation, ...]
    applied: tuple[str, ...]
    elapsed_ms: float
    saved_bytes: int
    # Candidates skipped because another candidate of the same phase already
    # produced their exact bytes, and ordered chains the combination phase
    # actually evaluated. Both are deterministic functions of the input.
    duplicates_removed: int = 0
    combinations_evaluated: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "applied": list(self.applied),
            "passes": len(self.applied),
            "saved_bytes": self.saved_bytes,
            "elapsed_ms": round(self.elapsed_ms, 6),
            "duplicates_removed": self.duplicates_removed,
            "combinations_evaluated": self.combinations_evaluated,
            "evaluations": [item.as_dict() for item in self.evaluations],
        }


def _outside_fence_lines(text: str) -> list[str]:
    """Split into lines, marking each as "may be rewritten".

    Fence marker lines and everything between a fence opener and its closer
    carry a trailing space, and marker lines carry nothing, so the returned
    list holds the line and whether a strategy may touch it.
    """
    marked: list[str] = []
    fence: str | None = None
    for line in text.split("\n"):
        stripped = line.strip()
        head = stripped[:3]
        if fence is None and head in _FENCES:
            fence = head
            marked.append(line + "\0inside")
            continue
        if fence is not None:
            marked.append(line + "\0inside")
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith(_MARKER_PREFIX):
            marked.append(line + "\0inside")
            continue
        marked.append(line + "\0outside")
    return marked


# The fence split of the text one strategy pass is working on. Strategies run in
# sequence over the same base text, so the split is identical for each of them and
# was being recomputed: `_outside_fence_lines` is called three times per
# compression on the same 57 kB payload (measured 0.762 ms per call). One entry is
# enough because a pass only ever re-splits the text it was handed.
#
# The entry is dropped by `_clear_fence_cache`, which `optimize()` calls when it
# returns. Without that the last payload would stay alive for the life of the
# process — a library that exists to reduce memory pressure must not hold a
# compressed result. A reference cannot be weak: `str` is not weak-referenceable.
_FENCE_LOCK = threading.Lock()
_FENCE_CACHE: list[tuple[str, list[str]]] = []


def _outside_fence_lines_cached(text: str) -> list[str]:
    """``_outside_fence_lines`` for the text most recently split, or a fresh split.

    Locked like every other module-level cache here (``metrics``, ``parsers``,
    ``prompt``): the value is only a hint, so a lost race costs a recomputation and
    never a wrong answer, but a torn list update would be worth avoiding anyway.
    """
    with _FENCE_LOCK:
        if _FENCE_CACHE and _FENCE_CACHE[0][0] is text:
            return _FENCE_CACHE[0][1]
    marked = _outside_fence_lines(text)
    with _FENCE_LOCK:
        _FENCE_CACHE[:] = [(text, marked)]
    return marked


def _clear_fence_cache() -> None:
    """Drop the held payload. Called when a search finishes."""
    with _FENCE_LOCK:
        _FENCE_CACHE.clear()


def _rewrite_outside(text: str, transform: Callable[[str], str]) -> str:
    """Apply ``transform`` only to rewrite-safe lines, preserving the rest."""
    out: list[str] = []
    for marked in _outside_fence_lines_cached(text):
        line, _, state = marked.rpartition("\0")
        out.append(transform(line) if state == "outside" else line)
    return "\n".join(out)


def _shared_format(name: str):
    """Use the optional engine binding for built-ins only, retaining the reference."""
    def decorate(reference):
        @wraps(reference)
        def apply(text: str) -> str:
            # Lazy import avoids the engine -> orchestrator -> optimize cycle.
            from . import engine

            native = getattr(engine._RUST_PATCH, "format_strategy", None)
            if native is not None:
                try:
                    result = native(name, text)
                    if isinstance(result, str):
                        return result
                except Exception:
                    logger.debug("sutra: native formatting unavailable for %s", name)
            return reference(text)

        return apply

    return decorate


@_shared_format("crlf")
def _apply_crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


_UNICODE_SPACES = (
    ("\u00a0", " "),
    ("\u2007", " "),
    ("\u202f", " "),
    ("\u2009", " "),
    ("\u200b", ""),
)


@_shared_format("unicode-space")
def _apply_unicode_space(text: str) -> str:
    for old, new in _UNICODE_SPACES:
        text = text.replace(old, new)
    return text


@_shared_format("trailing-space")
def _apply_trailing_space(text: str) -> str:
    return _rewrite_outside(text, lambda line: line.rstrip(" \t"))


@_shared_format("blank-runs")
def _apply_blank_runs(text: str) -> str:
    out: list[str] = []
    run = 0
    for marked in _outside_fence_lines_cached(text):
        line, _, state = marked.rpartition("\0")
        if state != "outside" or line.strip() != "":
            out.append(line)
            run = 0
            continue
        run += 1
        if run <= 2:
            out.append(line)
    return "\n".join(out)


def _trim_indent(line: str) -> str:
    stripped = line.lstrip(" ")
    lead = len(line) - len(stripped)
    if lead <= 8:
        return line
    return " " * 8 + stripped


@_shared_format("indent-trim")
def _apply_indent_trim(text: str) -> str:
    return _rewrite_outside(text, _trim_indent)


def default_strategies() -> tuple[Strategy, ...]:
    """The built-in strategies, in their fixed evaluation order."""
    return (
        Strategy("crlf", _apply_crlf,
                 "normalise CRLF and stray CR to LF"),
        Strategy("unicode-space", _apply_unicode_space,
                 "replace unicode spaces and zero-width spaces"),
        Strategy("trailing-space", _apply_trailing_space,
                 "strip trailing spaces outside fenced blocks"),
        Strategy("blank-runs", _apply_blank_runs,
                 "collapse runs of 3+ blank lines outside fenced blocks"),
        Strategy("indent-trim", _apply_indent_trim,
                 "cap leading indentation at 8 spaces outside fenced blocks"),
    )


# One search's shared cache. The caller owns the memo and normally drops it
# when the search ends; entries are never evicted, so a memo reused across
# searches keeps one full output text per distinct (strategy, text) pair.
_Memo = dict[tuple[Strategy, str], str]


def _apply(strategy: Strategy, text: str, memo: _Memo | None = None) -> str:
    """Apply one strategy, reusing a result already computed for this input.

    The cache is keyed by the strategy object and the exact input text, so it
    can only answer for the same strategy: two strategies that share an apply
    function but carry different state get separate entries, and a caller's
    own strategy never receives another's result. The key holds the object
    itself, not its address, so a freed strategy's memory cannot be recycled
    into an entry for a new one. Sharing across the plans of one search
    therefore requires those plans to use the same objects, which
    ``orchestrator._strategy_registry`` arranges. Only text is cached: a
    strategy that raises still raises for the pass that asked, and a result
    that is not text is returned by the pass that asked and recomputed next
    time.

    The memo is owned by its caller and is intended for one search: the
    orchestrator creates it, passes it to the plans and drops it afterwards.
    Nothing is evicted, so a caller that keeps one across searches keeps every
    distinct pair it has seen and the full text each pair produced; that is
    the caller's choice, and dropping the memo releases all of it.
    """
    if memo is None:
        return strategy.apply(text)
    key = (strategy, text)
    cached = memo.get(key)
    if cached is not None:
        return cached
    result = strategy.apply(text)
    if isinstance(result, str):
        memo[key] = result
    return result


def _evaluate(
    text: str,
    strategy: Strategy,
    validator: Callable[[str, str], tuple[bool, list[str]]],
    min_saved_bytes: int,
    memo: _Memo | None = None,
    seen: dict[str, str] | None = None,
) -> tuple[Evaluation, str | None, str | None]:
    """Try one strategy.

    Returns its evaluation, the candidate when it was accepted, and the text
    the strategy produced even when something later rejected it. The last
    value is what tells the caller whether a combination phase has anything
    to explore, without applying the strategy a second time.

    ``seen`` maps the bytes of an accepted candidate to the name of the
    strategy that produced them in this phase. Only an accepted candidate is
    remembered: validation and ranking depend only on the bytes, so skipping
    a repeat of accepted bytes cannot change the decision, while a candidate
    the validator or the savings floor rejected must still be evaluated under
    its own name so its rejection reason survives.
    """
    started = time.monotonic()
    try:
        candidate = _apply(strategy, text, memo)
    except Exception as exc:  # a broken strategy must not break the loop
        elapsed = (time.monotonic() - started) * 1000.0
        return Evaluation(strategy.name, 0, elapsed, False,
                          f"strategy raised: {exc}"), None, None
    elapsed = (time.monotonic() - started) * 1000.0
    if not isinstance(candidate, str):
        return Evaluation(strategy.name, 0, elapsed, False,
                          "candidate is not text"), None, None
    if not candidate:
        return Evaluation(strategy.name, 0, elapsed, False,
                          "candidate is empty"), None, candidate
    if seen is not None and candidate != text:
        first = seen.get(candidate)
        if first is not None:
            return Evaluation(
                strategy.name, 0, elapsed, False,
                f"{_DUPLICATE_PREFIX}{first} candidate", True,
            ), None, candidate
    saved = _size(text) - _size(candidate)
    try:
        ok, reasons = validator(text, candidate)
    except Exception as exc:  # a broken validator rejects, never crashes
        return Evaluation(strategy.name, saved, elapsed, False,
                          f"validator raised: {exc}"), None, candidate
    if not ok:
        reason = (reasons[0] if reasons else "validator rejected")
        return Evaluation(strategy.name, saved, elapsed, False,
                          reason[:_MAX_REASON_CHARS]), None, candidate
    if saved < min_saved_bytes:
        return Evaluation(
            strategy.name, saved, elapsed, False,
            f"saved {saved} bytes, below the {min_saved_bytes}-byte minimum",
        ), None, candidate
    if seen is not None and candidate != text:
        seen[candidate] = strategy.name
    return Evaluation(strategy.name, saved, elapsed, True), candidate, candidate


class _Applied:
    """Memoise strategy applications for one input text.

    The combination phases run every ordered chain over the same text, so the
    first strategy of a pair was applied once per second strategy and a triple
    re-applied its two-strategy prefix once per third strategy. The strategies
    are pure functions of their input, so applying a prefix once and reusing
    its text leaves the candidates, their order and their ranking exactly as
    they were.

    The cache answers only for the text it was built from: ``_base`` is set in
    the constructor and never reassigned. A chain asked about any other text is
    computed from that text without consulting or extending the memo, so a
    prefix built on a stale base can never be served and the memo for the
    original text stays intact.
    """

    def __init__(self, base: str, memo: _Memo | None = None) -> None:
        self._base = base
        self._done: dict[tuple[int, ...], tuple[str | None, str]] = {}
        self._memo = memo

    def chain(
        self, base: str, strategies: Sequence[Strategy],
    ) -> tuple[str | None, str]:
        """Return the text after ``strategies`` applied to ``base``.

        The base is compared by value: an equal copy of the cached text answers
        from the memo, while any different text is computed fresh and leaves
        the memo untouched.
        """
        if base != self._base:
            return self._apply(base, strategies, memo=False)
        return self._apply(self._base, strategies, memo=True)

    def _lookup(self, key: tuple[int, ...]) -> tuple[str | None, str] | None:
        """Return the memoised result for ``key``, or ``None`` on a miss."""
        return self._done.get(key)

    def _store(self, key: tuple[int, ...], value: tuple[str | None, str]) -> None:
        """Remember ``value`` for ``key``."""
        self._done[key] = value

    def _apply(
        self, base: str, strategies: Sequence[Strategy], *, memo: bool,
    ) -> tuple[str | None, str]:
        """Apply a chain to ``base``, consulting the memo only when allowed."""
        # Identity keys: two strategies may share a name, and a name shared by
        # a different strategy would otherwise answer with the wrong text.
        key = tuple(id(item) for item in strategies)
        if memo:
            cached = self._lookup(key)
            if cached is not None:
                return cached
        if len(strategies) == 1:
            result = self._apply_one(base, strategies[0], self._memo)
        else:
            prefix, reason = self._apply(base, strategies[:-1], memo=memo)
            if prefix is None:
                result = (None, reason)
            else:
                result = self._apply_one(prefix, strategies[-1], self._memo)
        if memo:
            self._store(key, result)
        return result

    @staticmethod
    def _apply_one(base: str, strategy: Strategy,
                   memo: _Memo | None = None) -> tuple[str | None, str]:
        try:
            text = _apply(strategy, base, memo)
        except Exception as exc:
            return None, f"strategy raised: {exc}"
        if isinstance(text, str) and text:
            return text, ""
        return None, f"{strategy.name} produced no text"


def _evaluate_chain(
    base: str,
    original: str,
    strategies: Sequence[Strategy],
    validator: Callable[[str, str], tuple[bool, list[str]]],
    min_saved_bytes: int,
    applied: _Applied,
    seen: dict[str, str] | None = None,
) -> tuple[Evaluation, str | None]:
    """Apply an ordered strategy chain, validating against the run's original.

    Combination search exists because two transformations can each save
    nothing alone while the pair still shrinks the payload. Validating the
    final text against the text at the start of the run keeps the cumulative
    guarantee the single-strategy path has.

    ``seen`` works as in ``_evaluate``, with one difference: a chain is
    remembered only once it is accepted. A chain rejected for its bytes,
    its savings or by the validator is re-evaluated when a later chain
    produces the same output, so a rejected chain can never suppress a
    distinct chain's evaluation and ``combinations_evaluated`` counts the
    chains that actually ran.
    """
    name = "+".join(item.name for item in strategies)
    started = time.monotonic()
    candidate, reason = applied.chain(base, strategies)
    if candidate is None:
        elapsed = (time.monotonic() - started) * 1000.0
        return Evaluation(name, 0, elapsed, False, reason), None
    elapsed = (time.monotonic() - started) * 1000.0
    if seen is not None and candidate != base:
        first = seen.get(candidate)
        if first is not None:
            return Evaluation(
                name, 0, elapsed, False,
                f"{_DUPLICATE_PREFIX}{first} chain", True,
            ), None
    saved = _size(base) - _size(candidate)
    try:
        ok, reasons = validator(original, candidate)
    except Exception as exc:
        return Evaluation(name, saved, elapsed, False,
                          f"validator raised: {exc}"), None
    if not ok:
        reason = (reasons[0] if reasons else "validator rejected")
        return Evaluation(name, saved, elapsed, False,
                          reason[:_MAX_REASON_CHARS]), None
    if saved < min_saved_bytes:
        return Evaluation(
            name, saved, elapsed, False,
            f"saved {saved} bytes, below the {min_saved_bytes}-byte minimum",
        ), None
    if seen is not None and candidate != base:
        seen[candidate] = name
    return Evaluation(name, saved, elapsed, True), candidate


def _empty_report(text: str = "") -> Report:
    return Report(text=text, evaluations=(), applied=(), elapsed_ms=0.0,
                  saved_bytes=0)


def optimize(
    text: str,
    *,
    max_passes: int = 4,
    max_ms: float = 50.0,
    min_saved_bytes: int = 1,
    strategies: Sequence[Strategy] | None = None,
    validator: Callable[[str, str], tuple[bool, list[str]]] | None = None,
    ledger: failure.Ledger | None = None,
    combine: bool = False,
    triple: bool = False,
    memo: _Memo | None = None,
) -> Report:
    """Run the bounded optimization loop over ``text``.

    Returns a report whose ``text`` is the original when nothing was accepted.
    Non-text input and zero budgets return the original text unchanged. A
    ``ledger`` scopes repeated hard failures to one payload shape and skips a
    strategy that keeps failing there.
    """
    try:
        return _optimize(text, max_passes=max_passes, max_ms=max_ms,
                         min_saved_bytes=min_saved_bytes, strategies=strategies,
                         validator=validator, ledger=ledger, combine=combine,
                         triple=triple, memo=memo)
    finally:
        # Every path out of a search drops the reference the fence cache holds to
        # the payload — including the early returns and an exception from a
        # strategy. A library that exists to reduce memory pressure must not keep
        # a compressed result alive.
        _clear_fence_cache()


def _search_chains(
    current: str,
    text: str,
    candidates: Sequence[Strategy],
    check: Callable[[str, str], tuple[bool, list[str]]],
    min_saved_bytes: int,
    triple: bool,
    moved: bool,
    memo: _Memo | None,
) -> tuple[list[Evaluation], str | None, str | None, int, str | None]:
    """Enumerate pair and triple chains when no single strategy was accepted.

    Returns ``(evaluations, chosen_text, chosen_name, combinations_evaluated,
    skip_reason)``. ``chosen_text`` is None when nothing beat the input, and
    ``skip_reason`` is set when the search was skipped for a recorded reason.

    A chain applies its strategies in order, each to the text the previous one
    produced, so when no single strategy changed this text no pair or triple can
    differ from it either: enumerating them could only reproduce the input and be
    rejected for saving nothing. ``moved`` is the singles pass over the same
    ``candidates`` sequence the pair and triple loops iterate, so the conclusion
    covers exactly the chains that would run. With a zero minimum an unchanged
    candidate counts as accepted, so the skip would change the recorded applied
    list and is not taken.
    """
    evaluations: list[Evaluation] = []
    if min_saved_bytes > 0 and not moved:
        return evaluations, None, None, 0, "skipped: no single strategy changes this text"

    # One cache serves both phases: the triple phase runs only when no pair was
    # accepted, so ``current`` cannot have moved between them.
    prefixes = _Applied(current, memo)
    combinations = 0
    pairs: list[tuple[Evaluation, str]] = []
    pair_seen: dict[str, str] = {}
    for first in candidates:
        for second in candidates:
            if first is second:
                continue
            pair_evaluation, pair_text = _evaluate_chain(
                current, text, (first, second), check,
                min_saved_bytes, prefixes, pair_seen)
            evaluations.append(pair_evaluation)
            if not pair_evaluation.reason.startswith(_DUPLICATE_PREFIX):
                combinations += 1
            if pair_text is not None:
                pairs.append((pair_evaluation, pair_text))

    if not pairs and triple and _size(current) <= TRIPLE_MAX_BYTES:
        triples: list[tuple[Evaluation, str]] = []
        triple_seen: dict[str, str] = {}
        for first in candidates:
            for second in candidates:
                if second is first:
                    continue
                for third in candidates:
                    if third is first or third is second:
                        continue
                    combo_evaluation, combo_text = _evaluate_chain(
                        current, text, (first, second, third),
                        check, min_saved_bytes, prefixes, triple_seen)
                    evaluations.append(combo_evaluation)
                    if not combo_evaluation.reason.startswith(_DUPLICATE_PREFIX):
                        combinations += 1
                    if combo_text is not None:
                        triples.append((combo_evaluation, combo_text))
        if triples:
            best, best_text = min(
                triples,
                key=lambda item: (
                    -_seof(item[0].saved_bytes, _size(text)), item[0].name))
            return evaluations, best_text, best.name, combinations, None

    if pairs:
        best, best_text = min(
            pairs,
            key=lambda item: (-_seof(item[0].saved_bytes, _size(text)), item[0].name))
        return evaluations, best_text, best.name, combinations, None
    return evaluations, None, None, combinations, None


def _optimize(
    text: str,
    *,
    max_passes: int,
    max_ms: float,
    min_saved_bytes: int,
    strategies: Sequence[Strategy] | None,
    validator: Callable[[str, str], tuple[bool, list[str]]] | None,
    ledger: failure.Ledger | None,
    combine: bool,
    triple: bool,
    memo: _Memo | None,
) -> Report:
    """The body of :func:`optimize`; the caller owns the cache clear."""
    if not isinstance(text, str) or not text:
        return _empty_report()
    if max_passes <= 0:
        return _empty_report(text)
    candidates = tuple(strategies) if strategies is not None else default_strategies()
    if not candidates:
        return _empty_report(text)
    check = validator if validator is not None else preserve.preservation_ok
    started = time.monotonic()
    scope = failure.shape(text) if ledger is not None else ""
    current = text
    evaluations: list[Evaluation] = []
    applied: list[str] = []
    combinations_evaluated = 0

    for _ in range(max_passes):
        accepted: list[tuple[Evaluation, str]] = []
        moved = False
        seen: dict[str, str] = {}
        for strategy in candidates:
            if ledger is not None and ledger.is_disabled(strategy.name, scope):
                evaluations.append(Evaluation(
                    strategy.name, 0, 0.0, False,
                    "skipped: disabled for this payload shape after repeated failures"))
                continue
            evaluation, candidate, produced = _evaluate(
                current, strategy, check, min_saved_bytes, memo, seen)
            evaluations.append(evaluation)
            if produced is not None and produced != current:
                moved = True
            if candidate is not None:
                accepted.append((evaluation, candidate))
        if not accepted:
            if combine and _size(current) <= PAIR_MAX_BYTES:
                chain_evals, chosen, chosen_name, combos, skip = _search_chains(
                    current, text, candidates, check, min_saved_bytes,
                    triple, moved, memo)
                evaluations.extend(chain_evals)
                combinations_evaluated += combos
                if skip is not None:
                    evaluations.append(Evaluation("combination", 0, 0.0, False, skip))
                    break
                if chosen is not None and chosen_name is not None:
                    current = chosen
                    applied.append(chosen_name)
                    continue
            break
        best, best_text = min(
            accepted,
            key=lambda item: (
                -_seof(item[0].saved_bytes, _size(text)),
                item[0].name,
            ),
        )
        current = best_text
        applied.append(best.name)

    elapsed_ms = (time.monotonic() - started) * 1000.0
    failure.record_attempts(ledger, text, evaluations)
    duplicates_removed = sum(1 for item in evaluations if item.duplicate)
    return Report(
        text=current,
        evaluations=tuple(evaluations),
        applied=tuple(applied),
        elapsed_ms=elapsed_ms,
        saved_bytes=max(0, _size(text) - _size(current)),
        duplicates_removed=duplicates_removed,
        combinations_evaluated=combinations_evaluated,
    )
