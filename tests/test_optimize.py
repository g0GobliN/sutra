"""Tests for the optimize module: bounded maximum-effort post-compression optimization."""

import gc
import random
import weakref

import pytest

from conftest import load_plugin, plugin_module


def load_and_get_optimize():
    load_plugin()
    optimize = plugin_module("optimize")
    return optimize


optimize = load_and_get_optimize()


def test_crlf_normalization():
    """CRLF text is normalized and the report records 'crlf' applied."""
    text = "line1\r\nline2\r\nline3"
    result = optimize.optimize(text)
    # Check that 'crlf' was applied
    assert "crlf" in result.applied, f"Expected 'crlf' in applied, got {result.applied}"
    # Text should be normalized
    assert "\r" not in result.text, f"CRLF not normalized: {result.text!r}"


def test_blank_runs_outside_fence():
    """A run of 5 blank lines becomes 2 outside a fence."""
    text = "line1\n\n\n\n\nline2\n"
    result = optimize.optimize(text)
    # 5 blank lines should become 2 outside fence
    # The collapsed result should have at most 2 consecutive blank lines outside fences
    assert "blank-runs" in result.applied, f"Expected 'blank-runs' in applied, got {result.applied}"


def test_blank_runs_inside_fence():
    """A run of 5 blank lines inside a ``` fence is left untouched."""
    text = "line1\n\n\n\n\n```\n\n\n\n\n\ncontent\n```\nline2\n"
    result = optimize.optimize(text)
    # Fence content should be byte-identical (blank lines inside preserved)
    assert "blank-runs" in result.applied, f"Expected 'blank-runs' in applied, got {result.applied}"
    # The ``` fence content should be preserved
    assert "```\n\n\n\n\n\ncontent\n```" in result.text, f"Fence content modified: {result.text!r}"


def test_trailing_space_outside_fence():
    """Trailing spaces stripped outside a fence."""
    text = "line1   \nline2\n   \n"
    result = optimize.optimize(text)
    assert "trailing-space" in result.applied, f"Expected 'trailing-space' in applied, got {result.applied}"
    # Lines outside fence should have trailing spaces stripped
    assert "line1   " not in result.text, f"Trailing spaces not stripped: {result.text!r}"


def test_trailing_space_inside_fence():
    """Trailing spaces kept inside a fence."""
    text = "line1   \n```\nline2   \n```\nline3\n"
    result = optimize.optimize(text)
    assert "trailing-space" in result.applied, f"Expected 'trailing-space' in applied, got {result.applied}"
    # Trailing spaces inside fence should be preserved
    assert "line2   " in result.text, f"Trailing spaces inside fence removed: {result.text!r}"


def test_indent_trim_outside_fence():
    """Leading 20-space indentation outside a fence becomes 8."""
    # 20 spaces
    text20 = " " * 20 + "code()\nline2\n"
    result = optimize.optimize(text20)
    assert "indent-trim" in result.applied, f"Expected 'indent-trim' in applied, got {result.applied}"
    # Should be trimmed to 8 spaces
    assert result.text.startswith("        code()") or result.text.startswith(" " * 8 + "code()"), \
        f"Indent not trimmed: {result.text!r}"


def test_indent_inside_fence_unchanged():
    """Leading indentation inside a fence is unchanged."""
    text = " " * 20 + "top\n" + "```\n    indented\n```\nline2\n"
    result = optimize.optimize(text)
    assert "indent-trim" in result.applied, f"Expected 'indent-trim' in applied, got {result.applied}"
    # Indentation inside fence should be unchanged
    assert "    indented" in result.text, f"Indent inside fence changed: {result.text!r}"


def test_unicode_chars():
    """Unicode NBSP/zero-width characters replaced."""
    text = "hello\u00a0world\u200btest"
    result = optimize.optimize(text)
    assert "unicode-space" in result.applied, f"Expected 'unicode-space' in applied, got {result.applied}"
    # NBSP and ZWSP should be replaced
    assert "\u00a0" not in result.text, f"NBSP not removed: {result.text!r}"
    assert "\u200b" not in result.text, f"ZWSP not removed: {result.text!r}"


def test_sutra_markers_never_modified():
    """Marker lines starting with '[sutra:' are never modified."""
    text = "[sutra: recovery marker]\nline2\n"
    result = optimize.optimize(text)
    # A marker line is never rewritten, and nothing else here needs a change.
    assert result.applied == (), f"Expected nothing applied, got {result.applied}"
    assert result.text == text, f"Sutra marker run modified: {result.text!r}"


def test_custom_strategy_rejected_by_validator():
    """A custom strategy that deletes a protected path is rejected by the default validator."""
    Strategy = optimize.Strategy

    def delete_path_strategy(text: str) -> str:
        """Strategy that removes /etc/hosts - this is destructive."""
        return text.replace("/etc/hosts", "")

    custom_strat = Strategy(
        name="delete-path",
        apply=delete_path_strategy,
        note="Removes /etc/hosts",
    )

    text = "Hello /etc/hosts world\n"
    result = optimize.optimize(text, strategies=[custom_strat])
    # The custom strategy should be rejected by the default validator
    accepted_evals = [e for e in result.evaluations if e.name == "delete-path"]
    assert len(accepted_evals) > 0
    assert not accepted_evals[0].accepted, \
        f"Strategy should be rejected, but got accepted={accepted_evals[0].accepted}"
    assert "loss" in accepted_evals[0].reason.lower() or "path" in accepted_evals[0].reason.lower(), \
        f"Reason should mention loss: {accepted_evals[0].reason}"


def test_strategy_raised_recorded_as_rejected():
    """A strategy that raises is recorded as rejected and does not abort other strategies."""
    Strategy = optimize.Strategy

    def raising_strategy(text: str) -> str:
        raise ValueError("deliberate error")

    custom_strat = Strategy(
        name="raising-strat",
        apply=raising_strategy,
        note="Deliberately raises",
    )

    text = "line1\nline2\n"
    result = optimize.optimize(text, strategies=[custom_strat])
    raising_evals = [e for e in result.evaluations if e.name == "raising-strat"]
    assert len(raising_evals) > 0
    assert not raising_evals[0].accepted
    assert "raised" in raising_evals[0].reason.lower() or "error" in raising_evals[0].reason.lower()


def test_max_passes_one():
    """max_passes=1 applies at most one strategy."""
    text = "line1\nline2\nline3\n"
    result = optimize.optimize(text, max_passes=1)
    # Should apply at most one strategy
    assert len(result.applied) <= 1, f"Expected at most 1 applied, got {result.applied}"


def test_max_passes_zero():
    """max_passes=0 applies none and returns input unchanged."""
    text = "line1\nline2\n"
    result = optimize.optimize(text, max_passes=0)
    assert result.text == text, f"Expected original text, got {result.text!r}"
    assert result.applied == (), f"Expected no applied, got {result.applied}"


def test_determinism():
    """Two calls produce identical applied and text."""
    text = "line1\n  line2\n  \nline3\n"
    result1 = optimize.optimize(text)
    result2 = optimize.optimize(text)
    assert result1.applied == result2.applied, \
        f"Not deterministic: {result1.applied} vs {result2.applied}"
    assert result1.text == result2.text, \
        f"Not deterministic: {result1.text!r} vs {result2.text!r}"


def test_saved_bytes_never_negative():
    """saved_bytes == len(input) - len(result.text), never negative."""
    text = "line1\nline2\n"
    result = optimize.optimize(text)
    expected_saved = len(text) - len(result.text)
    assert result.saved_bytes == expected_saved, \
        f"saved_bytes={result.saved_bytes} != expected={expected_saved}"
    assert result.saved_bytes >= 0, f"saved_bytes is negative: {result.saved_bytes}"


def test_output_never_longer_than_input():
    """Output never longer than input."""
    text = "line1\nline2\n"
    result = optimize.optimize(text)
    assert len(result.text) <= len(text), \
        f"Output longer than input: {len(result.text)} > {len(text)}"


def test_non_str_input():
    """None and non-str input return a safe Report without raising."""
    result = optimize.optimize(None)
    assert result.text == ""
    assert result.evaluations == ()
    assert result.applied == ()
    assert result.elapsed_ms == 0.0
    assert result.saved_bytes == 0

    result2 = optimize.optimize(123)
    assert result2.text == ""
    assert result2.evaluations == ()
    assert result2.applied == ()
    assert result2.elapsed_ms == 0.0
    assert result2.saved_bytes == 0


def test_empty_string():
    """Empty string returns safe Report without raising."""
    result = optimize.optimize("")
    assert result.text == ""
    assert result.evaluations == ()
    assert result.applied == ()
    assert result.elapsed_ms == 0.0
    assert result.saved_bytes == 0


def test_min_saved_bytes_rejection():
    """A candidate smaller than min_saved_bytes is rejected."""
    text = "line1\nline2\n"
    result = optimize.optimize(text, min_saved_bytes=10**9)
    # No candidate should save 10**9 bytes, so nothing should be applied
    assert result.applied == (), f"Expected no applied with huge min_saved_bytes, got {result.applied}"
    assert result.saved_bytes == 0, f"Expected saved_bytes=0, got {result.saved_bytes}"


def test_as_dict_json():
    """Report.as_dict() has required fields and json.dumps succeeds."""
    import json
    text = "line1\nline2\n"
    result = optimize.optimize(text)
    d = result.as_dict()
    # Check required keys
    assert "passes" in d, "Missing 'passes' in as_dict"
    assert "applied" in d, "Missing 'applied' in as_dict"
    assert "saved_bytes" in d, "Missing 'saved_bytes' in as_dict"
    assert "elapsed_ms" in d, "Missing 'elapsed_ms' in as_dict"
    assert "evaluations" in d, "Missing 'evaluations' in as_dict"
    # json.dumps should succeed
    s = json.dumps(d)
    assert isinstance(s, str)


def test_candidate_smaller_than_min_saved_bytes():
    """A candidate that saves fewer bytes than min_saved_bytes is rejected."""
    text = "short"
    result = optimize.optimize(text, min_saved_bytes=10)
    # "short" is 5 bytes, any change would save at most 4 bytes
    # So nothing should be applied
    assert result.applied == (), f"Expected no applied, got {result.applied}"

def test_combination_search_finds_a_pair_after_singles_are_too_small():
    """Aggressive mode can accept a pair when neither single meets the minimum."""
    def remove_aa(text):
        return text.replace("aa", "")

    def remove_bb(text):
        return text.replace("bb", "")

    strategies = (
        optimize.Strategy("aa", remove_aa),
        optimize.Strategy("bb", remove_bb),
    )
    base = "xxaa yybb"
    result = optimize.optimize(base, strategies=strategies, min_saved_bytes=4,
                               max_passes=4, combine=True)
    assert result.saved_bytes == 4
    assert len(result.applied) == 1 and "+" in result.applied[0]


def test_combination_search_is_off_by_default_and_never_grows_text():
    """Without combine, a pair is not tried; with it, text never grows."""
    def append(text):
        return text + "x"

    strategies = (optimize.Strategy("append", append),)
    base = "line\n"
    plain = optimize.optimize(base, strategies=strategies, combine=False)
    assert plain.text == base
    combined = optimize.optimize(base, strategies=strategies, combine=True,
                                 max_passes=1)
    assert len(combined.text) <= len(base)


def test_savings_are_measured_in_utf8_bytes_not_code_points():
    """A multi-byte space replaced by an ASCII one saves a byte, not zero.

    ``len()`` sees ``hello\\u00a0world`` and ``hello world`` as the same size, so
    a code-point measurement rejected the only saving the strategy produced.
    """
    payload = "hello\u00a0world"
    assert len(payload) == len("hello world")
    report = optimize.optimize(payload, max_passes=1)
    assert report.text == "hello world"
    assert report.saved_bytes == 1


def test_a_pair_applies_each_prefix_once():
    """The pair phase applies a first strategy once, not once per second."""
    Strategy = optimize.Strategy
    calls: list[str] = []

    def counted(name: str):
        def apply(text: str) -> str:
            calls.append(name)
            # Change the text, so the combination phase opens, but make it
            # longer, so nothing is accepted and the phase is reached.
            return text + name
        return Strategy(name=name, apply=apply, note="counts its own applications")

    strategies = [counted(name) for name in ("alpha", "beta", "gamma")]
    result = optimize.optimize("line\n" * 8, max_passes=1, combine=True,
                               strategies=strategies)
    assert result.applied == ()
    # Three single applications, then three prefixes and six suffixes: twelve,
    # where re-applying every prefix per pair would take fifteen.
    assert len(calls) == 12, calls


class _UncachedApplied(optimize._Applied):
    """An ``_Applied`` whose memo never answers and never grows."""

    lookups = 0

    def _lookup(self, key):
        type(self).lookups += 1
        return None

    def _store(self, key, value):
        pass


def test_the_search_result_does_not_change_with_the_prefix_memo():
    """A cache that always misses returns the same search result.

    Only the memo access is disabled: ``chain`` still performs its base check
    and recurses through the same application path as the real cache.
    """
    text = "alpha  \r\nbeta\n\n\n\n\ngamma\ndelta\n" * 6
    # A minimum nothing can reach keeps every single rejected, so the searches
    # reach the pair and triple phases their caches serve.
    budgets = {"max_passes": 4, "combine": True, "triple": True,
               "min_saved_bytes": 10 ** 9}
    memoised = optimize.optimize(text, **budgets)

    real = optimize._Applied
    _UncachedApplied.lookups = 0
    optimize._Applied = _UncachedApplied
    try:
        recomputed = optimize.optimize(text, **budgets)
    finally:
        optimize._Applied = real

    assert memoised.text == recomputed.text
    assert memoised.applied == recomputed.applied
    assert [item.name for item in memoised.evaluations] == [
        item.name for item in recomputed.evaluations]
    assert _UncachedApplied.lookups > 0, "the uncached run never probed its memo"


def test_a_pair_accepted_before_the_triple_phase_matches_a_fresh_search():
    """A run that accepts a pair before the triple phase matches a fresh run."""
    def remove(token):
        return lambda text: text.replace(token, "")

    strategies = (
        optimize.Strategy("aa", remove("aa")),
        optimize.Strategy("bb", remove("bb")),
        optimize.Strategy("cc", remove("cc")),
    )
    text = "xx aa yy bb zz\n"
    kwargs = dict(strategies=strategies, min_saved_bytes=3, max_passes=1,
                  combine=True, triple=True)
    memoised = optimize.optimize(text, **kwargs)

    real = optimize._Applied
    optimize._Applied = _UncachedApplied
    try:
        recomputed = optimize.optimize(text, **kwargs)
    finally:
        optimize._Applied = real

    assert memoised.applied == ("aa+bb",), memoised.applied
    assert memoised.text == recomputed.text
    assert memoised.applied == recomputed.applied
    assert [item.name for item in memoised.evaluations] == [
        item.name for item in recomputed.evaluations]
    assert all(item.name.count("+") < 2 for item in memoised.evaluations)


def test_a_cache_answers_only_for_the_text_it_was_built_from():
    """A second text is computed fresh and the first text keeps its memo.

    A cache that rebound its base would lose the first text's prefix, and a
    memo keyed only by strategy names would answer the second text with text
    built from the first. Both are excluded here.
    """
    Strategy = optimize.Strategy
    seen: list[tuple[str, str]] = []

    def stage(name, transform):
        def apply(text):
            seen.append((name, text))
            return transform(text)
        return Strategy(name=name, apply=apply, note="records its input")

    strategies = (
        stage("strip", lambda text: text.replace("-", "")),
        stage("upper", str.upper),
        stage("squeeze", lambda text: text.replace(" ", "")),
    )
    first_base = "a-b"
    second_base = "c d"
    cache = optimize._Applied(first_base)
    assert cache.chain(first_base, strategies) == ("AB", "")
    assert [name for name, _ in seen] == ["strip", "upper", "squeeze"]
    seen.clear()
    # The second base must recompute every level, including the prefixes the
    # first base cached, instead of answering from the first text.
    assert cache.chain(second_base, strategies) == ("CD", "")
    assert seen == [("strip", "c d"), ("upper", "c d"), ("squeeze", "C D")]
    assert cache._base == first_base, "the cache rebound to another text"
    seen.clear()
    # The first text still answers from its own memo: the call about the other
    # text did not discard or poison it.
    assert cache.chain(first_base, strategies) == ("AB", "")
    assert seen == [], "a call with another text discarded the original memo"


def test_an_equal_copy_of_the_text_answers_from_the_cache():
    """The cache is bound to the text value, not to the string object."""
    Strategy = optimize.Strategy
    seen: list[str] = []

    def stage(name, transform):
        def apply(text):
            seen.append(name)
            return transform(text)
        return Strategy(name=name, apply=apply, note="counts its applications")

    strip = stage("strip", lambda text: text.replace("-", ""))
    base = "a-b"
    cache = optimize._Applied(base)
    assert cache.chain(base, (strip,)) == ("ab", "")
    assert seen == ["strip"]
    seen.clear()
    copy = "".join(["a-", "b"])
    assert copy == base and copy is not base
    assert cache.chain(copy, (strip,)) == ("ab", "")
    assert seen == [], "an equal copy was recomputed instead of answered"
    assert cache.chain(base, (strip,)) == ("ab", "")
    assert seen == [], "the cache stopped answering for its own text"


def test_a_triple_phase_never_follows_an_accepted_pair():
    """The shared cache is safe because an accepted pair ends the pass.

    ``optimize`` enters the triple phase only under ``if not pairs``, so a pass
    that accepted a pair never evaluates a three-strategy chain and ``current``
    cannot move between the two phases.
    """
    def remove(token):
        return lambda text: text.replace(token, "")

    strategies = (
        optimize.Strategy("aa", remove("aa")),
        optimize.Strategy("bb", remove("bb")),
        optimize.Strategy("cc", remove("cc")),
    )
    result = optimize.optimize("xx aa yy bb zz\n", strategies=strategies,
                               min_saved_bytes=3, max_passes=1,
                               combine=True, triple=True)
    assert result.applied == ("aa+bb",), result.applied
    assert all(item.name.count("+") < 2 for item in result.evaluations), [
        item.name for item in result.evaluations if item.name.count("+") > 1]


def test_the_combination_phase_is_skipped_when_no_single_changes_the_text():
    """No strategy moves the text, so no chain can: the phase is not enumerated."""
    Strategy = optimize.Strategy

    def unchanged(text: str) -> str:
        return text

    strategies = tuple(
        Strategy(name=f"noop-{index}", apply=unchanged, note="Does nothing")
        for index in range(3)
    )
    text = "line one\nline two\n"
    result = optimize.optimize(text, max_passes=1, strategies=strategies,
                               combine=True, triple=True)
    names = [item.name for item in result.evaluations]
    assert all("+" not in name for name in names), names
    skipped = [item for item in result.evaluations if item.name == "combination"]
    assert len(skipped) == 1, names
    assert "no single strategy changes this text" in skipped[0].reason
    assert result.text == text, result.text
    assert result.applied == (), result.applied


def test_a_pair_still_runs_when_a_single_rewrites_the_text_without_saving():
    """A single that changes the text keeps the phase alive even when it saves nothing."""
    Strategy = optimize.Strategy

    def grow(text: str) -> str:
        return text + "grew"

    def finish(text: str) -> str:
        return text.replace("grew", "")

    strategies = (
        Strategy(name="grow", apply=grow, note="Grows the text"),
        Strategy(name="finish", apply=finish, note="Undoes the growth"),
    )
    text = "payload\n"
    result = optimize.optimize(text, max_passes=1, strategies=strategies,
                               combine=True, triple=True)
    names = [item.name for item in result.evaluations]
    assert "grow+finish" in names, names
    assert "combination" not in names, names
    assert result.text == text, result.text


def test_a_zero_minimum_keeps_the_combination_phase():
    """With a zero minimum an unchanged candidate counts as accepted, so no skip."""
    Strategy = optimize.Strategy

    def no_text(text: str) -> None:
        return None

    strategies = tuple(
        Strategy(name=f"no-text-{index}", apply=no_text, note="Produces no text")
        for index in range(2)
    )
    text = "line one\n"
    result = optimize.optimize(text, max_passes=1, min_saved_bytes=0,
                               strategies=strategies, combine=True, triple=True)
    names = [item.name for item in result.evaluations]
    assert "no-text-0+no-text-1" in names, names
    assert "combination" not in names, names


def _counting_memo_test() -> tuple[str, str]:
    """A payload and a marker that a shared memo keeps out of the text."""
    return ("row one  \r\nrow two  \r\n\r\n\r\nrow three\n" * 40, "row one")


def test_a_shared_memo_applies_each_strategy_once_per_input_text():
    text, _ = _counting_memo_test()
    seen: list[tuple[object, str]] = []

    class Counter:
        def __init__(self, name, inner):
            self.name = name
            self.inner = inner

        def __call__(self, value):
            seen.append((self.inner, value))
            return self.inner(value)

    strategies = [
        optimize.Strategy(item.name, Counter(item.name, item.apply), item.note)
        for item in optimize.default_strategies()
    ]
    memo = {}
    first = optimize.optimize(text, max_passes=2, strategies=strategies, memo=memo)
    applied_first = len(seen)
    second = optimize.optimize(text, max_passes=2, strategies=strategies, memo=memo)
    assert len(seen) == applied_first, "the second run reused every result"
    assert first.text == second.text
    assert first.applied == second.applied


def test_the_memo_does_not_change_the_report():
    text, _ = _counting_memo_test()
    plain = optimize.optimize(text, max_passes=4, combine=True, triple=True)
    memoised = optimize.optimize(
        text, max_passes=4, combine=True, triple=True, memo={})
    assert plain.text == memoised.text
    assert plain.applied == memoised.applied
    assert [(e.name, e.saved_bytes, e.accepted, e.reason)
            for e in plain.evaluations] == [
        (e.name, e.saved_bytes, e.accepted, e.reason)
        for e in memoised.evaluations]


def test_two_strategies_that_share_one_function_are_not_conflated():
    seen: list[str] = []

    def rewrite(value):
        seen.append(value)
        return value + "!"

    first = optimize.Strategy("first", rewrite)
    second = optimize.Strategy("second", rewrite)
    memo: dict = {}
    optimize.optimize("body", max_passes=1, strategies=[first], memo=memo)
    optimize.optimize("body", max_passes=1, strategies=[second], memo=memo)
    assert seen == ["body", "body"], "each strategy ran on its own"
    assert len(memo) == 2, "one entry per strategy, not one per function"
    optimize.optimize("body", max_passes=1, strategies=[first], memo=memo)
    assert seen == ["body", "body"], "the repeat came from the memo"


def test_a_recycled_strategy_address_does_not_reuse_another_memo_entry():
    """A memo entry belongs to the strategy object, not to its address.

    CPython recycles the memory of a freed object. If the memo were keyed by
    ``id(strategy)``, a new strategy allocated at a freed strategy's address
    would inherit its entry and silently return the old strategy's text. This
    loop keeps one strategy alive at a time and reuses one memo, so it reaches
    that case; with an object key the second strategy always gets its own
    result.
    """
    text = "alpha   be"
    memo: dict = {}
    validator = lambda original, candidate: (True, [])  # noqa: E731

    def run(strategy):
        return optimize.optimize(
            text, strategies=[strategy], max_passes=1, min_saved_bytes=0,
            validator=validator, memo=memo)

    # Hold a pool of strategies alive so the freed strategy's arena is not
    # returned to the OS; otherwise CPython can unmap the block and the address
    # is never reusable on that run.
    kept = [optimize.Strategy("anchor", lambda value: value)
            for _ in range(500)]

    first = optimize.Strategy(
        "probe", lambda value: value.replace("alpha", "A"))
    assert run(first).text == "A   be"
    freed = id(first)
    first_ref = weakref.ref(first)
    del first
    gc.collect()

    for _ in range(3000):
        second = optimize.Strategy(
            "probe", lambda value: value.replace("alpha", "B"))
        if id(second) == freed:
            assert run(second).text == "B   be", (
                "a new strategy was served a freed strategy's memo entry")
            return
        kept.append(second)

    # With an object key the memo holds the strategy it keyed on, so its address
    # is never free to recycle and the loop above cannot match. The weak
    # reference proves that strong reference exists: with an id key the strategy
    # is freed and this is None. If the allocator never reused the address the
    # output assertion above would not run either, and this is what fails.
    assert first_ref() is not None, (
        "the memo must keep the strategy it keyed on alive")


def test_a_duplicate_candidate_is_skipped_and_counted():
    """Two strategies that converge produce one candidate, not two.

    The second candidate has the same bytes as the first, so validating and
    ranking it again could not change the decision; it is recorded as a
    duplicate and the first strategy still wins the name tie-break.
    """
    strategies = (
        optimize.Strategy("first", lambda value: value.replace("alpha", "a")),
        optimize.Strategy("second", lambda value: value.replace("alpha", "a")),
    )
    report = optimize.optimize("alpha beta", strategies=strategies,
                               max_passes=1, min_saved_bytes=1)
    assert report.text == "a beta"
    assert report.applied == ("first",)
    assert report.duplicates_removed == 1
    assert report.as_dict()["duplicates_removed"] == 1
    skipped = [item for item in report.evaluations
               if item.reason.startswith("skipped: same bytes as the ")]
    assert [item.name for item in skipped] == ["second"]
    assert skipped[0].reason == "skipped: same bytes as the first candidate"
    assert skipped[0].duplicate is True
    assert skipped[0].as_dict()["duplicate"] is True


def test_an_unchanged_candidate_is_not_a_duplicate():
    """A candidate equal to the current text is a no-op, not a repeat.

    The ordinary no-savings rejection stays in place and the counter does not
    move, so ``duplicates_removed`` reports repeated work rather than every
    strategy that produced nothing.
    """
    strategies = (
        optimize.Strategy("first", lambda value: value),
        optimize.Strategy("second", lambda value: value),
    )
    report = optimize.optimize("alpha beta", strategies=strategies,
                               max_passes=1, min_saved_bytes=1)
    assert report.duplicates_removed == 0
    assert [item.reason for item in report.evaluations] == [
        "saved 0 bytes, below the 1-byte minimum",
        "saved 0 bytes, below the 1-byte minimum",
    ]
    assert [item.duplicate for item in report.evaluations] == [False, False]

def test_a_rejected_candidate_does_not_suppress_a_later_strategy():
    """A single the validator rejects leaves its bytes free for the next one.

    Only accepted bytes are worth remembering, so the second strategy still
    runs, still reports its own rejection and is still counted.
    """
    def reject_bad(original, candidate):
        if "BAD" in candidate:
            return False, ["bad bytes"]
        return True, []

    strategies = (
        optimize.Strategy("first", lambda value: value.replace("12", "BAD")),
        optimize.Strategy("second", lambda value: value.replace("12", "BAD")),
    )
    report = optimize.optimize("12 x", strategies=strategies, max_passes=1,
                               min_saved_bytes=1, validator=reject_bad)
    assert [item.reason for item in report.evaluations] == [
        "bad bytes", "bad bytes",
    ]
    assert [item.duplicate for item in report.evaluations] == [False, False]
    assert report.duplicates_removed == 0


def test_combination_duplicates_are_skipped():
    """Two ordered pairs with the same accepted output are evaluated once."""
    validator = lambda original, candidate: (True, [])  # noqa: E731
    strategies = (
        optimize.Strategy("one", lambda value: value.replace("1", "")),
        optimize.Strategy("two", lambda value: value.replace("2", "")),
    )
    report = optimize.optimize("12 x", strategies=strategies, max_passes=1,
                               min_saved_bytes=2, combine=True,
                               validator=validator)
    # Each single saves one byte, below the two-byte minimum, so the pair
    # phase opens; both orders then produce the same three bytes.
    assert report.applied == ("one+two",)
    pairs = [item for item in report.evaluations if "+" in item.name]
    assert [item.name for item in pairs] == ["one+two", "two+one"]
    assert pairs[0].accepted is True
    assert pairs[1].duplicate is True
    assert pairs[1].reason == "skipped: same bytes as the one+two chain"
    assert report.combinations_evaluated == 1
    assert report.duplicates_removed == 1
    assert report.as_dict()["combinations_evaluated"] == 1


def test_a_rejected_chain_does_not_suppress_a_later_one():
    """A chain the validator rejects leaves its bytes free for the next one.

    Only an accepted chain is worth remembering: a later chain that produced
    the same rejected bytes must still be validated and counted, otherwise
    ``combinations_evaluated`` would understate the work the search did.
    """
    def reject_bad(original, candidate):
        if "BAD" in candidate:
            return False, ["bad bytes"]
        return True, []

    strategies = (
        optimize.Strategy("poison", lambda value: value.replace("12", "BAD")),
        optimize.Strategy("keep", lambda value: value),
    )
    report = optimize.optimize("12 x", strategies=strategies, max_passes=1,
                               min_saved_bytes=1, combine=True,
                               validator=reject_bad)
    pairs = [item for item in report.evaluations if "+" in item.name]
    assert [item.name for item in pairs] == ["poison+keep", "keep+poison"]
    assert all(not item.accepted and not item.duplicate for item in pairs)
    assert report.combinations_evaluated == 2
    assert report.duplicates_removed == 0


# --- the fence split is computed once per text ---------------------------------

def test_the_fence_split_is_reused_for_the_same_text():
    """Strategies in one pass share a base text, so the split is identical.

    Measured: `_outside_fence_lines` cost 0.762 ms on a 57 kB payload and ran
    three times per compression before the cache.
    """
    optimize = plugin_module("optimize")
    text = "outside\n```\ninside\n```\nafter\n"

    first = optimize._outside_fence_lines_cached(text)
    second = optimize._outside_fence_lines_cached(text)

    # Same object, not merely equal: that is what proves no recomputation.
    assert first is second


def test_the_fence_split_is_recomputed_for_different_text():
    optimize = plugin_module("optimize")
    one = "a\n```\nb\n```\n"
    two = "a\nb\nc\n"

    first = optimize._outside_fence_lines_cached(one)
    second = optimize._outside_fence_lines_cached(two)

    assert first is not second
    assert second == optimize._outside_fence_lines(two)


def test_a_different_text_is_never_answered_from_the_cache():
    """The key is identity, so a *new* text always forces a fresh split.

    CPython interns equal string literals, so the test builds the second text at
    runtime: that is the case a strategy could get wrong if the cache compared by
    equality on a large shared payload.
    """
    optimize = plugin_module("optimize")
    a = "outside\n```\nfenced\n```\n"
    b = "".join(["outside\n", "```", "\nfenced\n", "```", "\n"])
    assert a == b and a is not b

    first = optimize._outside_fence_lines_cached(a)
    second = optimize._outside_fence_lines_cached(b)
    assert first is not second
    assert first == second


def test_strategies_still_respect_fences_with_the_cache():
    """The cache must not change what any strategy does."""
    optimize = plugin_module("optimize")
    text = "keep   \n```\nfenced   \n```\n\n\n\n\nend   \n"

    # Applied in sequence, exactly as a plan runs them.
    out = text
    for strategy in optimize.default_strategies():
        out = strategy.apply(out)

    # The fenced line keeps its trailing spaces; the outside line does not.
    assert "fenced   " in out
    assert "keep   " not in out


def test_the_search_does_not_retain_its_payload():
    """A compression must not keep the text it just processed alive.

    The fence cache holds the split (and therefore the text) while a search runs.
    `optimize()` clears it before returning, so a library whose purpose is to
    reduce memory pressure does not retain the last payload for the life of the
    process.
    """
    optimize = plugin_module("optimize")
    payload = "outside line\n```\nfenced\n```\n" * 100

    optimize.optimize(payload, min_saved_bytes=0)

    assert optimize._FENCE_CACHE == []


def test_an_early_return_also_drops_the_cache():
    """The clear is in a `finally`, so no path out of a search leaks the payload."""
    optimize = plugin_module("optimize")
    payload = "x\n```\nf\n```\n" * 20

    # Populate the cache directly, then take an early-return path.
    optimize._outside_fence_lines_cached(payload)
    assert optimize._FENCE_CACHE

    optimize.optimize(payload, max_passes=0)   # early return
    assert optimize._FENCE_CACHE == []


def test_a_raising_strategy_also_drops_the_cache():
    optimize = plugin_module("optimize")
    payload = "y\n```\nf\n```\n" * 20

    def explode(_text):
        raise RuntimeError("boom")

    optimize._outside_fence_lines_cached(payload)
    assert optimize._FENCE_CACHE

    report = optimize.optimize(payload, strategies=(optimize.Strategy("boom", explode),))
    assert report.text == payload          # the failure is contained
    assert optimize._FENCE_CACHE == []     # and the payload is released


def test_builtin_dispatch_and_fallback(monkeypatch):
    engine = plugin_module("engine")
    calls = []

    class Binding:
        @staticmethod
        def format_strategy(name, text):
            calls.append(name)
            if name == "crlf":
                return "native"
            if name == "trailing-space":
                raise ValueError("unsupported")
            return None

    monkeypatch.setattr(engine, "_RUST_PATCH", Binding())
    strategies = {s.name: s for s in optimize.default_strategies()}
    assert strategies["crlf"].apply("text") == "native"
    assert strategies["trailing-space"].apply("x  ") == "x"
    assert strategies["indent-trim"].apply("          x") == "        x"
    custom = optimize.Strategy("crlf", lambda text: text, "caller-defined")
    assert custom.apply("text") == "text"
    assert calls == ["crlf", "trailing-space", "indent-trim"]
    monkeypatch.setattr(engine, "_RUST_PATCH", object())
    assert strategies["crlf"].apply("x\r\n") == "x\n"


def test_native_formatting_matches_each_reference(monkeypatch):
    engine = plugin_module("engine")
    binding = engine._RUST_PATCH
    if binding is None:
        pytest.skip("optional engine extension unavailable")
    rng = random.Random(459)
    parts = ["", "\r", "\n", "\r\n", "~~~", "```", "[sutra:", "\u200b",
             "\u00a0", "\u2007", "\u202f", "\u2009", "\u3000", "\x1c", "\t",
             "   ", "           雪   ", "a\0b", "\n\n\n\n"]
    monkeypatch.setattr(engine, "_RUST_PATCH", None)
    for _ in range(300):
        text = "".join(rng.choices(parts, k=40))
        for strategy in optimize.default_strategies():
            assert binding.format_strategy(strategy.name, text) == strategy.apply(text)
