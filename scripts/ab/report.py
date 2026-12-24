#!/usr/bin/env python3
"""Render the A/B results into the frozen report shape — see docs/development/ab-benchmark.md.

Reads the runner's per-arm records (`results-<protocol>-<arm>-pass<n>.jsonl`) and emits a
markdown report that keeps the three evidence classes apart:

1. **Task completion** — objective pass/fail per task per arm, with sample
   sizes. The headline: does SUTRA change whether the task gets done?
2. **Measured usage** — provider-reported token totals per arm. Shown only
   where the provider reported it; never estimated, never extrapolated.
3. **SUTRA overhead and evidence** (treatment arm) — durations, markers the
   model saw, restore calls and their statuses.

Deviations (timeouts, errors, dry runs) are listed, never dropped. The report
states its own limits: a single pass is not a conclusion.

Protocol v3 is the whole-task, multi-pass protocol: for it the report also
renders per-arm aggregates, treatment-vs-control deltas and a per-pass
breakpoint, so a live ABBA run can be read without hand-written analysis.
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import statistics
import sys
from collections import defaultdict

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass


ARMS = ("off", "on")
SUPPORTED_PROTOCOLS = ("v1", "v2", "v3")

# Two passes over the same tasks can differ this much from provider cache
# warmth alone: the second pass re-sends prompts the provider has already seen.
PASS_DRIFT_RATIO = 1.5


def load(paths: list[str]) -> list[dict]:
    records: list[dict] = []
    for path in paths:
        with open(path) as fh:
            records.extend(json.loads(line) for line in fh if line.strip())
    return records


def fmt_int(value: int | float | None) -> str:
    if value is None:
        return "unreported"
    return f"{value:,.0f}" if isinstance(value, (int, float)) else str(value)


def task_name(record: dict) -> str:
    return str(record.get("task"))


def record_protocol(record: dict) -> str:
    value = record.get("protocol")
    return str(value).strip() if value is not None else ""


def single_protocol(records: list[dict]) -> str | None:
    """Return the one protocol shared by every record, or None.

    Mixing protocols silently would make task counts, rates and costs describe
    no documented experiment, so the report refuses both mixed and unlabelled
    evidence.
    """
    protocols = sorted({record_protocol(r) for r in records} - {""})
    missing = sum(1 for r in records if not record_protocol(r))
    if missing:
        print(f"error: {missing} record(s) do not identify a protocol; "
              "re-run the runner so every row carries `protocol`")
        return None
    if len(protocols) != 1:
        print(f"error: mixed protocols in one report: {', '.join(protocols)}; "
              "report each protocol separately")
        return None
    protocol = protocols[0]
    if protocol not in SUPPORTED_PROTOCOLS:
        print(f"error: unsupported protocol `{protocol}`; expected one of "
              f"{', '.join(SUPPORTED_PROTOCOLS)}")
        return None
    return protocol


# --- Statistical honesty and cost -----------------------------------------
# Documented default pricing (USD per 1,000,000 tokens). These are planning
# estimates, not provider bills; real billing depends on the model/version the
# provider charges and is available only where the provider reports usage.
DEFAULT_MODEL = "gpt-4o"
DEFAULT_RATES = {
    DEFAULT_MODEL: {"input_per_1m": 2.50, "output_per_1m": 10.00},
}

_Z95 = 1.96  # two-sided 95% Wilson score interval


def ci_wilson(successes: int, trials: int, z: float = _Z95):
    """Wilson score confidence interval for a proportion.

    Returns None when there are no trials. Failures are never excluded.
    """
    if trials <= 0:
        return None
    phat = successes / trials
    denom = 1 + z * z / trials
    centre = (phat + z * z / (2 * trials)) / denom
    half = (z / denom) * math.sqrt(
        (phat * (1 - phat) + z * z / (4 * trials)) / trials)
    return max(0.0, centre - half), min(1.0, centre + half)


def cost_usd(input_tokens, output_tokens, model=DEFAULT_MODEL):
    """Estimated cost from token counts using documented default rates.

    Returns None when token counts are missing; never fabricates a bill.
    """
    rates = DEFAULT_RATES.get(model)
    if rates is None and input_tokens is None and output_tokens is None:
        return None
    inn = input_tokens or 0
    out = output_tokens or 0
    if rates is None:
        return None
    return (inn * rates["input_per_1m"] + out * rates["output_per_1m"]) / 1_000_000


def recovery_calls(record: dict) -> int:
    evidence = record.get("sutra_evidence") or {}
    return int(evidence.get("restore_calls") or 0)


def runner_tokens(record: dict):
    rt = record.get("runner_tokens") or {}
    return rt.get("input"), rt.get("output")


def prompt_tokens(total_usage: dict | None) -> int | None:
    """Every token the prompt was paid for.

    ``input_tokens`` counts only the part the provider could not serve from its
    cache, so a small uncached remainder is not a small prompt. The buckets are
    summed here for records written before the runner stated the total."""
    if not total_usage:
        return None
    stated = usage_number(total_usage, "total_prompt_tokens")
    if stated is not None:
        return stated
    return (usage_number(total_usage, "input_tokens", "inputTokens") or 0) + \
        (usage_number(total_usage, "cache_read_tokens", "cacheReadTokens") or 0) + \
        (usage_number(total_usage, "cache_write_tokens", "cacheWriteTokens") or 0)


def usd_decimals(values) -> int:
    """One precision for a whole cost column.

    Sub-cent sessions are normal in short A/B runs, but a column that mixed
    four- and six-decimal cells would not line up: the extra digits are
    chosen for every cell of a table as soon as any cell needs them.
    """
    for value in values:
        if value is not None and abs(value) < 0.01:
            return 6
    return 4


def fmt_usd(value, decimals: int = 4) -> str:
    if value is None:
        return "unreported"
    return f"{value:,.{decimals}f}"


# --- Protocol v3: multi-pass arm aggregates ------------------------------
# v3 runs are whole-task, multi-pass ABBA experiments: one results file per
# arm and pass. The aggregates below group the records by arm themselves
# instead of trusting a file name, and they price only provider-reported
# usage: a session with no reported usage is counted and named, never priced.

def usage_total(record: dict) -> dict | None:
    """The provider's own total for one session, or None when it reported none.

    The runner writes ``usage: {"total": {...}}``; a flat usage dict is also
    accepted so hand-written or older records stay readable.
    """
    usage = record.get("usage")
    if not isinstance(usage, dict) or not usage:
        return None
    total = usage.get("total")
    if isinstance(total, dict):
        return total or None
    return usage


def usage_number(total: dict | None, *names: str) -> int | None:
    """The first present integer field among ``names``, or None.

    Both the normalized snake_case keys and the provider's camelCase keys are
    accepted, because an unmapped provider payload may reach a record.
    """
    if not total:
        return None
    for name in names:
        value = total.get(name)
        if value is None or isinstance(value, bool):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def reported_usage(record: dict) -> dict | None:
    """Usage only when the provider reported it — never an imputed total.

    A record whose usage is absent, whose ``usage_status`` says
    ``unreported``, or whose usage carries no token counts is counted as a
    session but contributes no token, cost or call number.
    """
    if str(record.get("usage_status") or "").strip().lower() == "unreported":
        return None
    total = usage_total(record)
    if total is None:
        return None
    known = (usage_number(total, "input_tokens", "inputTokens"),
             usage_number(total, "output_tokens", "outputTokens"),
             usage_number(total, "cache_read_tokens", "cacheReadTokens"))
    return total if any(value is not None for value in known) else None


def reported_cost(record: dict) -> float | None:
    """The session cost the host or provider already computed, if any.

    Hosts report ``estimated_cost_usd`` (or ``actual_cost_usd``) from the
    provider's own per-token prices, including the cache-read discount. When
    every usage-reporting session carries one, the aggregate uses those
    numbers instead of re-pricing uncached input at a default list rate.
    """
    total = usage_total(record)
    if total is None:
        return None
    for name in ("actual_cost_usd", "estimated_cost_usd", "cost_usd"):
        value = total.get(name)
        if value is None or isinstance(value, bool):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def arm_aggregate(records: list[dict]) -> dict:
    """One arm's totals, split into all sessions and usage-reporting ones.

    ``sessions`` and ``passed`` cover every record. ``unreported`` counts the
    sessions with no provider usage; token, cost and call totals cover the
    reported subset only. ``cost_per_success`` divides the reported cost by
    the passed sessions and stays None when either side is missing.
    """
    aggregate = {
        "sessions": len(records),
        "passed": sum(1 for r in records if r.get("scored") is True
                      and not r.get("timed_out")),
        "input": None, "cache_read": None, "output": None, "total_prompt": None,
        "api_calls": None, "api_calls_reported": 0,
        "usage_reported": 0, "unreported": 0,
        "cost": None, "cost_per_success": None,
        "cost_source": None, "cost_reported": 0, "cache_share": None,
    }
    provider_cost = 0.0
    provider_cost_sessions = 0
    for record in records:
        usage = reported_usage(record)
        if usage is None:
            aggregate["unreported"] += 1
            continue
        aggregate["usage_reported"] += 1
        for key, field, camel in (
                ("input", "input_tokens", "inputTokens"),
                ("cache_read", "cache_read_tokens", "cacheReadTokens"),
                ("output", "output_tokens", "outputTokens"),
        ):
            value = usage_number(usage, field, camel)
            if value is not None:
                aggregate[key] = (aggregate[key] or 0) + value
        prompt = prompt_tokens(usage)
        if prompt is not None:
            aggregate["total_prompt"] = (aggregate["total_prompt"] or 0) + prompt
        calls = usage_number(usage, "api_call_count", "api_calls")
        if calls is not None:
            aggregate["api_calls"] = (aggregate["api_calls"] or 0) + calls
            aggregate["api_calls_reported"] += 1
        session_cost = reported_cost(record)
        if session_cost is not None:
            provider_cost += session_cost
            provider_cost_sessions += 1
            aggregate["cost_reported"] += 1
    # Prefer the provider's own cache-aware price when every usage-reporting
    # session states one; never mix reported and re-priced sessions in one
    # total, and never hide a partial one behind a re-priced number.
    if provider_cost_sessions == aggregate["usage_reported"] and provider_cost_sessions:
        aggregate["cost"] = provider_cost
        aggregate["cost_source"] = "provider"
    elif provider_cost_sessions:
        aggregate["cost_source"] = "mixed"
    elif aggregate["usage_reported"] and (
            aggregate["input"] is not None or aggregate["output"] is not None):
        cost = cost_usd(aggregate["input"] or 0, aggregate["output"] or 0)
        if cost is not None:
            aggregate["cost"] = cost
            aggregate["cost_source"] = "list-price"
    if aggregate["cost"] is not None and aggregate["passed"]:
        aggregate["cost_per_success"] = aggregate["cost"] / aggregate["passed"]
    # Share of the cache-eligible prompt: uncached input + cache read.
    # ``total_prompt`` also counts the cache write, which was never eligible
    # for a cache read and would understate this ratio.
    eligible = (aggregate["cache_read"] or 0) + (aggregate["input"] or 0)
    if aggregate["cache_read"] is not None and eligible:
        aggregate["cache_share"] = aggregate["cache_read"] / eligible * 100
    return aggregate


def api_calls_number(aggregate: dict) -> int | None:
    """Tool calls are not API calls: a missing count stays None."""
    return aggregate["api_calls"] if aggregate["api_calls_reported"] else None


def api_calls_text(aggregate: dict) -> str:
    value = api_calls_number(aggregate)
    return "unreported" if value is None else fmt_int(value)


def aggregate_cells(aggregate: dict, usd_decimals_used: int = 4) -> str:
    return (
        f"{aggregate['sessions']} | {aggregate['passed']}/{aggregate['sessions']} | "
        f"{fmt_int(aggregate['input'])} | {fmt_int(aggregate['cache_read'])} | "
        f"{fmt_int(aggregate['output'])} | {fmt_int(aggregate['total_prompt'])} | "
        f"{fmt_usd(aggregate['cost'], usd_decimals_used)} | "
        f"{fmt_usd(aggregate['cost_per_success'], usd_decimals_used)} | "
        f"{api_calls_text(aggregate)}")


def fmt_metric(value, kind: str = "int", usd_decimals_used: int = 4) -> str:
    if value is None:
        return "unreported"
    if kind == "usd":
        return fmt_usd(value, usd_decimals_used)
    if kind == "rate":
        return f"{value:.1f}%"
    return fmt_int(value)


def delta_cells(control, treatment, kind: str = "int",
        usd_decimals_used: int = 4) -> tuple[str, str]:
    """Absolute and percent change for treatment − control.

    A missing side or a zero control leaves the delta undefined; the report
    prints ``n/a`` rather than a fabricated ratio.
    """
    if control is None or treatment is None:
        return "n/a", "n/a"
    change = treatment - control
    percent = None if not control else change / control * 100
    if kind == "usd":
        absolute = f"{change:+,.{usd_decimals_used}f}"
    elif kind == "rate":
        absolute = f"{change:+.1f} pp"
    else:
        absolute = f"{change:+,.0f}"
    return absolute, "n/a" if percent is None else f"{percent:+.1f}%"


# --- Paired analysis: one control record against one treatment record -----
# An arm aggregate compares two totals. It cannot say whether a difference
# came from every task or from one task that swamped the rest, so the paired
# view below matches records task by task and reports the distribution of the
# per-task differences, with an interval that is reproducible.

PAIR_MIN = 5                # fewest pairs a reported interval may rest on
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20_261_201  # fixed: the same records must print the same numbers


def repeat_index(record: dict) -> int:
    """Which repetition of a task this record is.

    A protocol that repeats its whole task set once per pass states that
    repetition as ``pass_index``; a record that states none is the single
    repetition, reported as 0.
    """
    try:
        return int(record.get("pass_index"))
    except (TypeError, ValueError):
        return 0


def pair_key(record: dict) -> tuple[str, str, int]:
    return record_protocol(record), task_name(record), repeat_index(record)


def pair_records(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Match every treatment record to its control record.

    A pair is one ``off`` and one ``on`` record with the same protocol, task
    and repeat index. Everything else is returned as unpaired: a task that ran
    in one arm only, a repeat that ran twice in one arm, or a key that also
    carries a record from another arm has no clean counterpart, and inventing
    one would make the paired delta describe a comparison that never happened.
    """
    groups: dict[tuple[str, str, int], dict[str, list[dict]]] = defaultdict(
        lambda: {"off": [], "on": [], "other": []})
    for record in records:
        arm = str(record.get("arm"))
        groups[pair_key(record)][arm if arm in ARMS else "other"].append(record)
    pairs: list[dict] = []
    unpaired: list[dict] = []
    for key in sorted(groups):
        protocol, task, repeat = key
        group = groups[key]
        entry = {"protocol": protocol, "task": task, "repeat": repeat,
                 "off": len(group["off"]), "on": len(group["on"]),
                 "other": len(group["other"])}
        if (entry["off"] == 1 and entry["on"] == 1
                and not entry["other"]):
            pairs.append({**entry, "control": group["off"][0],
                          "treatment": group["on"][0]})
        else:
            unpaired.append(entry)
    return pairs, unpaired


def pair_cost_basis(pairs: list[dict]) -> str:
    """One price basis for every pair, or "" when the pairs do not share one.

    A paired mean may no more add a provider price to a re-priced session than
    an arm total may: the delta would compare two different numbers. So the
    basis is the provider's own cost only when every paired session states
    one, and the documented list price only when none does. A basis is only
    usable when every paired session can be priced on it: a list-price set
    with one usage-less session has no cost for that session, and an empty
    cost row labelled with a basis would claim a comparison that was not made.
    """
    sides = [pair[side] for pair in pairs for side in ("control", "treatment")]
    priced = sum(1 for record in sides if reported_cost(record) is not None)
    if sides and priced == len(sides):
        basis = "provider"
    elif priced:
        return ""
    else:
        basis = "list-price"
    if all(pair_cost(record, basis) is not None for record in sides):
        return basis
    return ""


def prompt_usage(record: dict) -> dict | None:
    """Usage whose prompt total is known, or None.

    A record that states ``input_tokens`` and ``output_tokens`` but omits the
    cache buckets is not a session that read no cache: its prompt total is
    unknown. Summing the buckets it did state would turn missing data into a
    token delta, so such a session contributes no paired prompt number.
    """
    usage = reported_usage(record)
    if usage is None:
        return None
    if usage_number(usage, "total_prompt_tokens") is not None:
        return usage
    buckets = (("input_tokens", "inputTokens"),
               ("cache_read_tokens", "cacheReadTokens"),
               ("cache_write_tokens", "cacheWriteTokens"))
    if all(usage_number(usage, field, camel) is not None
           for field, camel in buckets):
        return usage
    return None


def priced_usage(record: dict) -> dict | None:
    """Usage the documented list price can be applied to, or None.

    Both counts the price reads must be stated. A session that states input but
    not output cannot be priced: replacing the missing count with zero would
    print a cost the provider never charged.
    """
    usage = reported_usage(record)
    if usage is None:
        return None
    if usage_number(usage, "input_tokens", "inputTokens") is None:
        return None
    if usage_number(usage, "output_tokens", "outputTokens") is None:
        return None
    return usage


def pair_cost(record: dict, basis: str) -> float | None:
    """One session's cost on the basis the paired set shares, or None."""
    if basis == "provider":
        return reported_cost(record)
    if basis != "list-price":
        return None
    usage = priced_usage(record)
    if usage is None:
        return None
    return cost_usd(usage_number(usage, "input_tokens", "inputTokens"),
                    usage_number(usage, "output_tokens", "outputTokens"))


def pair_token(record: dict, field: str) -> int | None:
    """A token count the provider reported for one session, or None."""
    if field == "prompt":
        usage = prompt_usage(record)
        return None if usage is None else prompt_tokens(usage)
    return usage_number(reported_usage(record), "output_tokens", "outputTokens")


def paired_values(pairs: list[dict], metric: str, basis: str) -> list[float]:
    """Treatment minus control for each pair that states the metric on both
    sides; a pair with a missing side is left out, never filled in."""
    values: list[float] = []
    for pair in pairs:
        if metric == "cost_usd":
            left = pair_cost(pair["control"], basis)
            right = pair_cost(pair["treatment"], basis)
        else:
            field = "prompt" if metric == "total_prompt" else "output"
            left = pair_token(pair["control"], field)
            right = pair_token(pair["treatment"], field)
        if left is None or right is None:
            continue
        values.append(right - left)
    return values


def bootstrap_mean_ci(values: list[float],
                      resamples: int = BOOTSTRAP_RESAMPLES,
                      seed: int = BOOTSTRAP_SEED):
    """A 95% percentile bootstrap interval for the mean of ``values``.

    The resampler is seeded on purpose. A report is re-verified by re-running
    it on the same records, so an interval that moved between two runs would
    make that check fail at random and say nothing about the evidence.
    Returns None below ``PAIR_MIN`` values: a percentile bootstrap over a
    handful of deltas restates those deltas, it does not describe a spread.
    """
    if len(values) < PAIR_MIN:
        return None
    rng = random.Random(seed)
    count = len(values)
    means = sorted(sum(rng.choices(values, k=count)) / count
                   for _ in range(resamples))
    last = resamples - 1

    def percentile(fraction: float) -> float:
        """The nearest sample at ``fraction`` of the sorted resample means."""
        return means[min(last, max(0, round(fraction * last)))]

    return percentile(0.025), percentile(0.975)


def fmt_signed(value, kind: str = "int", usd_decimals_used: int = 4) -> str:
    """A delta with its sign, in the precision its column uses.

    Token counts are whole numbers, so a mean or a bootstrap bound that lands
    between two of them is rounded rather than printed with a decimal no
    provider reported — except when rounding would turn a real direction into
    `-0`: a mean of -0.2 tokens beside three improved and two worsened pairs
    must not read as no change.
    """
    if value is None:
        return "unreported"
    if kind == "usd":
        return f"{value:+,.{usd_decimals_used}f}"
    text = f"{value:+,.0f}"
    if text in ("+0", "-0") and value != 0:
        return f"{value:+,.1f}"
    return text


def paired_metric_rows(pairs: list[dict], basis: str,
                       places: int) -> list[tuple[str, str, int, tuple | None]]:
    """The paired metric table: one rendered row, its name, count and interval.

    A metric is counted over the pairs that state it on both sides. A pair
    with one missing side is left out of that metric and never filled in, which
    is why a metric's count can be lower than the pair count. Only ``cost_usd``
    reads the basis: the token metrics are reported even when the pairs share
    no price, because their counts do not depend on one.
    """
    rows: list[tuple[str, str, int, tuple | None]] = []
    for metric, kind in (("cost_usd", "usd"), ("total_prompt", "int"),
                         ("output", "int")):
        values = paired_values(pairs, metric, basis)
        if not values:
            rows.append((f"| {metric} | 0 | unreported | unreported | "
                         "unreported | — | — | — |", metric, 0, None))
            continue
        ci = bootstrap_mean_ci(values)
        interval = ("no interval" if ci is None else
                    f"[{fmt_signed(ci[0], kind, places)}, "
                    f"{fmt_signed(ci[1], kind, places)}]")
        improved = sum(1 for value in values if value < 0)
        worsened = sum(1 for value in values if value > 0)
        unchanged = sum(1 for value in values if value == 0)
        rows.append(
            (f"| {metric} | {len(values)} | "
             f"{fmt_signed(statistics.mean(values), kind, places)} | "
             f"{fmt_signed(statistics.median(values), kind, places)} | "
             f"{interval} | {improved} | {worsened} | {unchanged} |",
             metric, len(values), ci))
    return rows


def paired_cost_basis_line(basis: str) -> str:
    """What the paired cost delta is priced on, or why it is absent."""
    if basis == "provider":
        return ("- cost basis: the provider's own per-session cost on every "
                "paired session.")
    if basis == "list-price":
        return ("- cost basis: uncached input and output re-priced at the "
                "documented default rates, because no paired session states a "
                "provider cost.")
    return ("- cost basis: none — the paired sessions do not share one basis. "
            "The provider's own cost is used only when every paired session "
            "states one, and the documented list price only when every session "
            "states the token counts it needs; a mix or a gap leaves "
            "`cost_usd` unreported rather than comparing two different "
            "numbers.")


def paired_detail_rows(pairs: list[dict], basis: str, places: int) -> list[str]:
    """One line per pair, with the values each delta was computed from."""
    lines: list[str] = []

    def signed(left, right, kind):
        if left is None or right is None:
            return "n/a"
        return fmt_signed(right - left, kind, places)

    for pair in pairs:
        off_cost = pair_cost(pair["control"], basis) if basis else None
        on_cost = pair_cost(pair["treatment"], basis) if basis else None
        off_prompt = pair_token(pair["control"], "prompt")
        on_prompt = pair_token(pair["treatment"], "prompt")
        lines.append(
            f"| {pair['task']} | {pair['repeat']} | "
            f"{fmt_usd(off_cost, places)} | {fmt_usd(on_cost, places)} | "
            f"{signed(off_cost, on_cost, 'usd')} | "
            f"{fmt_int(off_prompt)} | {fmt_int(on_prompt)} | "
            f"{signed(off_prompt, on_prompt, 'int')} |")
    return lines


def unpaired_lines(unpaired: list[dict]) -> list[str]:
    """The keys that had no counterpart, named rather than matched by position."""
    if not unpaired:
        return ["- unpaired keys: 0 — every key has exactly one control and one "
                "treatment record and nothing outside those two arms."]
    lines = [f"- unpaired keys: {len(unpaired)} — left out of every paired "
             "number; no counterpart is invented for them."]
    for entry in unpaired:
        sides = []
        if entry["off"]:
            sides.append(f"control {entry['off']}")
        if entry["on"]:
            sides.append(f"treatment {entry['on']}")
        if entry["other"]:
            sides.append(f"other arm {entry['other']}")
        lines.append(f"  - `{entry['task']}` repeat {entry['repeat']}: "
                     f"{', '.join(sides) or 'no record'}")
    return lines


def render_paired(records: list[dict], lines: list[str],
                  usd_decimals_used: int = 4) -> None:
    """Append the per-pair deltas, their interval and the unpaired keys.

    The arm totals above answer "did the arms differ". They cannot answer
    "did every task differ the same way", so one task that swamped nineteen
    could pass for a consistent win. Every number here rests on pairs that
    were actually run: a key with no counterpart is named, counted and left
    out rather than matched by position.
    """
    pairs, unpaired = pair_records(records)
    lines.append("### Paired deltas (on − off, one pair per task and repeat)\n")
    lines.append(
        "- per-pair delta: the treatment (`on`) value minus the control "
        "(`off`) value for the same task and repeat index; a negative cost or "
        "token delta means the treatment used less. The repeat index is "
        "`pass_index`; 0 means the record stated none.")
    if not pairs:
        lines.append("- pairs: 0 — no task and repeat index has exactly one "
                     "control and one treatment record and nothing outside "
                     "those two arms, so no paired delta can be stated.")
        lines.append("")
        lines.extend(unpaired_lines(unpaired))
        lines.append("")
        return

    lines.append(f"- pairs: {len(pairs)} — one control and one treatment "
                 "record per task and repeat index.")
    basis = pair_cost_basis(pairs)
    rows = paired_metric_rows(pairs, basis, usd_decimals_used)
    lines.append("")
    lines.append("| metric | pairs | mean delta | median delta | "
                 "95% interval | improved | worsened | unchanged |")
    lines.append("|---|---:|---:|---:|---|---:|---:|---:|")
    lines.extend(row for row, _, _, _ in rows)
    lines.append("")
    lines.append(paired_cost_basis_line(basis))

    short = [(metric, count) for _, metric, count, ci in rows
             if ci is None and count]
    interval_metrics = [metric for _, metric, _, ci in rows if ci is not None]
    if len(pairs) < PAIR_MIN:
        lines.append(f"- no interval reported: {len(pairs)} pair(s) is "
                     f"fewer than the {PAIR_MIN} a percentile bootstrap "
                     "needs before it describes a spread instead of "
                     "restating one or two observations; the pairs below "
                     "are the evidence that exists.")
    else:
        for metric, count in short:
            lines.append(f"- no interval for {metric}: {count} pair(s) state "
                         "it on both sides, fewer than the "
                         f"{PAIR_MIN} a percentile bootstrap needs before it "
                         "describes a spread instead of restating one or two "
                         "observations.")
    if interval_metrics:
        lines.append("- the interval is a percentile bootstrap over the "
                     f"per-pair deltas ({BOOTSTRAP_RESAMPLES:,} resamples, "
                     f"seed {BOOTSTRAP_SEED}), so the same records always "
                     "print the same numbers.")
    lines.append("")
    lines.append("| task | repeat | off cost_usd | on cost_usd | "
                 "Δ cost_usd | off total_prompt | on total_prompt | "
                 "Δ total_prompt |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    lines.extend(paired_detail_rows(pairs, basis, usd_decimals_used))
    lines.append("")
    lines.extend(unpaired_lines(unpaired))
    lines.append("")


def render_aggregates(protocol: str, records: list[dict],
                      lines: list[str]) -> None:
    """Append per-arm totals, the treatment-vs-control delta and the passes.

    Only protocol v3 uses the multi-pass whole-task shape, so the v1/v2
    markdown keeps its historical form. Arms are read from the records: a
    live ABBA run writes one file per arm and pass, and the file name is not
    evidence of what a record contains.
    """
    present = {str(record.get("arm")) for record in records}
    arms = [arm for arm in ARMS if arm in present]
    arms += sorted(present - set(ARMS))
    aggregates = {arm: arm_aggregate(
        [r for r in records if str(r.get("arm")) == arm]) for arm in arms}
    # One precision for every cost cell in this document: a sub-cent arm
    # decides it for the whole column, not just for its own row.
    places = usd_decimals(
        [aggregates[arm][key] for arm in arms
         for key in ("cost", "cost_per_success")])

    lines.append(f"### Protocol {protocol} — per-arm aggregates\n")
    lines.append("| arm | sessions | passed/total | input | cache_read | output | "
                 "total_prompt | cost_usd | cost_per_success | api_calls |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for arm in arms:
        lines.append(
            f"| {arm} | {aggregate_cells(aggregates[arm], places)} |")
    lines.append("")
    lines.append("`input` is the provider's uncached remainder; `total_prompt` is "
                 "uncached + cache read + cache write. `cost_usd` uses the "
                 "provider-reported session cost when every usage-reporting "
                 "session states one, and otherwise re-prices uncached "
                 "input/output at the documented default rates; "
                 "`cost_per_success` divides it by the sessions that passed — "
                 "estimates, not provider bills. `cache_share` is the share of "
                 "the cache-eligible prompt (uncached input + cache read) that "
                 "the provider served from cache; like the token and cost "
                 "columns it covers usage-reporting sessions only. A "
                 "`mixed` cost_source leaves cost unreported rather than "
                 "combining provider prices with re-priced ones.")
    for arm in arms:
        if aggregates[arm]["unreported"]:
            lines.append(
                f"- {arm}: {aggregates[arm]['unreported']} session(s) have "
                "unreported usage; they are counted in `sessions` and "
                "`passed/total` but excluded from input, cache_read, output, "
                "total_prompt, cache_share, cost_usd and cost_per_success.")
        priced = aggregates[arm]["cost_reported"]
        if aggregates[arm]["cost_source"] == "mixed" and priced:
            lines.append(
                f"- {arm}: {priced} of {aggregates[arm]['usage_reported']} "
                "usage-reporting session(s) state a cost; a total that mixed "
                "those with re-priced sessions would not be one number, so "
                "cost_usd stays unreported.")
        reported_calls = aggregates[arm]["api_calls_reported"]
        if 0 < reported_calls < aggregates[arm]["sessions"]:
            lines.append(
                f"- {arm}: api_calls is summed over {reported_calls} of "
                f"{aggregates[arm]['sessions']} session(s); the usage record "
                "states `api_call_count` only for those.")
    if any(not aggregates[arm]["api_calls_reported"] for arm in arms):
        lines.append("- api_calls is `unreported` where the usage record states "
                     "no `api_call_count`; tool calls are never substituted.")
    lines.append("")

    lines.append("### Treatment vs control (on − off)\n")
    control = aggregates.get("off")
    treatment = aggregates.get("on")
    if control is None or treatment is None:
        lines.append("Delta unavailable: both a control (`off`) and a treatment "
                     "(`on`) arm are required.\n")
    else:
        def pass_rate(aggregate: dict) -> float | None:
            if not aggregate["sessions"]:
                return None
            return aggregate["passed"] / aggregate["sessions"] * 100

        metrics = (
            ("sessions", control["sessions"], treatment["sessions"], "int"),
            ("passed", control["passed"], treatment["passed"], "int"),
            ("pass rate", pass_rate(control), pass_rate(treatment), "rate"),
            ("input", control["input"], treatment["input"], "int"),
            ("cache_read", control["cache_read"], treatment["cache_read"], "int"),
            ("output", control["output"], treatment["output"], "int"),
            ("total_prompt", control["total_prompt"],
             treatment["total_prompt"], "int"),
            ("cache share", control["cache_share"],
             treatment["cache_share"], "rate"),
            ("cost_usd", control["cost"], treatment["cost"], "usd"),
            ("cost_per_success", control["cost_per_success"],
             treatment["cost_per_success"], "usd"),
            ("api_calls", api_calls_number(control),
             api_calls_number(treatment), "int"),
        )
        lines.append("| metric | control (off) | treatment (on) | delta | delta % |")
        lines.append("|---|---:|---:|---:|---:|")
        for name, left, right, kind in metrics:
            absolute, percent = delta_cells(left, right, kind, places)
            lines.append(f"| {name} | {fmt_metric(left, kind, places)} | "
                         f"{fmt_metric(right, kind, places)} | {absolute} | {percent} |")
        lines.append("")

    render_paired(records, lines, places)

    passes = sorted({r.get("pass_index") for r in records
                     if r.get("pass_index") is not None}, key=str)
    if len(passes) > 1:
        lines.append("### Per-pass breakpoint (drift between passes)\n")
        lines.append("| pass | arm | sessions | passed/total | input | cache_read | "
                     "output | total_prompt | cost_usd | cost_per_success | api_calls |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for pass_index in passes:
            for arm in arms:
                subset = [r for r in records if str(r.get("arm")) == arm
                          and r.get("pass_index") == pass_index]
                if not subset:
                    continue
                lines.append(f"| {pass_index} | {arm} | "
                             f"{aggregate_cells(arm_aggregate(subset), places)} |")
        lines.append("")
        inputs: dict[str, dict[object, int]] = {arm: {} for arm in arms}
        for pass_index in passes:
            for arm in arms:
                subset = [r for r in records if str(r.get("arm")) == arm
                          and r.get("pass_index") == pass_index]
                if subset:
                    total = arm_aggregate(subset)["input"]
                    if total is not None:
                        inputs[arm][pass_index] = total
        deltas = [(pass_index,
                   inputs["on"][pass_index] - inputs["off"][pass_index])
                  for pass_index in passes
                  if pass_index in inputs["on"] and pass_index in inputs["off"]]
        # A pass whose total did not move has no direction to report, so zeros
        # stay out of the sign set: they cannot manufacture a flip.
        flips = len({(delta > 0) - (delta < 0) for _, delta in deltas if delta}) > 1
        warm = []
        for arm, by_pass in inputs.items():
            if len(by_pass) < 2:
                continue
            low, high = min(by_pass.values()), max(by_pass.values())
            if low > 0 and high / low >= PASS_DRIFT_RATIO:
                warm.append(f"{arm} spans {low:,} to {high:,} uncached tokens")
        if flips or warm:
            parts = []
            if flips:
                parts.append("treatment minus control is "
                             + ", ".join(f"{d:+,} in pass {p}" for p, d in deltas)
                             + ", so the sign of the effect depends on the pass")
            if warm:
                parts.append(" and ".join(warm)
                             + ", which provider cache warmth explains before the "
                               "plugin does")
            lines.append("- " + "; ".join(parts) + ". Raise the number of passes, "
                         "or re-run with `--cache-buster session`, before reading "
                         "the pooled saving as an effect.")
        lines.append("")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("records", nargs="+",
                        help="results-<protocol>-<arm>-pass<n>.jsonl files")
    parser.add_argument("--out", default=None, help="write markdown here (default stdout)")
    args = parser.parse_args(argv)
    records = load(args.records)
    if not records:
        print("no records; nothing to report")
        return 1
    protocol = single_protocol(records)
    if protocol is None:
        return 1

    by_task: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for record in records:
        by_task[task_name(record)][str(record.get("arm"))].append(record)
    tasks = sorted(by_task)
    arm_task_counts = [len(by_task[t].get(a, [])) for t in tasks for a in ARMS]
    if arm_task_counts:
        trials_lo, trials_hi = min(arm_task_counts), max(arm_task_counts)
    else:
        trials_lo = trials_hi = 0
    seeds = sorted({str(r.get("seed")) for r in records})
    dry = any(r.get("dry_run") for r in records)

    lines: list[str] = []
    lines.append("# A/B results — SUTRA on vs off\n")
    lines.append(f"- protocol: {protocol}")
    lines.append(f"- records: {len(records)} from {len(args.records)} file(s); "
                 f"tasks: {len(tasks)}; seeds: {', '.join(seeds)}")
    if dry:
        lines.append("- **contains dry-run records: these are mechanics checks, "
                     "not model results, and must not be read as either arm**")
    lines.append("- one pass per arm is not a conclusion; per docs/development/ab-benchmark.md, "
                 "report sample sizes and prefer the reversed-order second pass.\n")

    if protocol == "v3":
        render_aggregates(protocol, records, lines)

    lines.append("## 1. Task completion (objective scorers)\n")
    lines.append("| task | off pass/total | on pass/total | timeouts (off/on) |")
    lines.append("|---|---|---|---|")
    for task in tasks:
        row = []
        for arm in ARMS:
            runs = by_task[task].get(arm, [])
            passed = sum(1 for r in runs if r.get("scored") is True and not r.get("timed_out"))
            row.append(f"{passed}/{len(runs)}")
        timeouts = "/".join(
            str(sum(1 for r in by_task[task].get(arm, []) if r.get("timed_out")))
            for arm in ARMS)
        lines.append(f"| {task} | {row[0]} | {row[1]} | {timeouts} |")
    lines.append("")

    lines.append("### Completion rate by arm (Wilson 95% CI; failures included)\n")
    lines.append("| arm | completed/total | rate | 95% CI | failures | regressions vs other arm |")
    lines.append("|---|---:|---:|---|---:|---:|")
    regressions = 0
    for arm in ARMS:
        runs = [r for r in records if str(r.get("arm")) == arm]
        total = len(runs)
        passed = sum(1 for r in runs if r.get("scored") is True and not r.get("timed_out"))
        failures = sum(1 for r in runs if r.get("scored") is False)
        ci = ci_wilson(passed, total)
        ci_str = f"[{ci[0]:.3f}, {ci[1]:.3f}]" if ci else "—"
        rate = passed / total * 100 if total else 0.0
        other = "on" if arm == "off" else "off"
        arm_regressions = sum(
            1 for t in tasks
            for r in by_task[t].get(arm, [])
            if r.get("scored") is False
            and any(o.get("scored") is True for o in by_task[t].get(other, [])))
        if arm == "on":
            regressions = arm_regressions
        reg_str = str(arm_regressions) if arm == "on" else "—"
        lines.append(f"| {arm} | {passed}/{total} | {rate:.1f}% | {ci_str} | "
                     f"{failures} | {reg_str} |")
    lines.append(f"Regression rate (treatment fail, control pass): "
                 f"{regressions}/{len(tasks)} tasks.\n")

    lines.append("## 2. Tokens, tool calls, recovery calls, time and cost")
    lines.append(
        "| task | arm | in tok (runner) | out tok (runner) | in tok (uncached) | "
        "out tok (provider) | cache read | cache write | prompt tok (total) | "
        "tool calls | recovery calls | duration (s) | "
        "est. cost ($) | provider-usage cost ($) | actual cost ($) | reported? |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for task in tasks:
        for arm in ARMS:
            for record in by_task[task].get(arm, []):
                usage = record.get("usage") or {}
                total_usage = usage.get("total")
                rin, rout = runner_tokens(record)
                est = cost_usd(rin, rout)
                prov_cost = (cost_usd((total_usage or {}).get("input_tokens"),
                                      (total_usage or {}).get("output_tokens")))
                actual = total_usage.get("actual_cost_usd") if total_usage else None
                tool_calls = record.get("tool_calls", "—")
                if not total_usage:
                    lines.append(f"| {task} | {arm} | {fmt_int(rin)} | {fmt_int(rout)} | — | — | "
                                 f"— | — | — | "
                                 f"{tool_calls} | {recovery_calls(record)} | "
                                 f"{record.get('duration_s', '—')} | {fmt_usd(est)} | "
                                 f"not reported | not reported | not reported |")
                    continue
                lines.append(f"| {task} | {arm} | {fmt_int(rin)} | {fmt_int(rout)} | "
                             f"{fmt_int(total_usage.get('input_tokens'))} | "
                             f"{fmt_int(total_usage.get('output_tokens'))} | "
                             f"{fmt_int(total_usage.get('cache_read_tokens'))} | "
                             f"{fmt_int(total_usage.get('cache_write_tokens'))} | "
                             f"{fmt_int(prompt_tokens(total_usage))} | "
                             f"{tool_calls} | {recovery_calls(record)} | "
                             f"{record.get('duration_s', '—')} | {fmt_usd(est)} | "
                             f"{fmt_usd(prov_cost)} | {fmt_usd(actual)} | yes |")
    lines.append("")
    lines.append("The provider columns are exact: `in tok (uncached)` is only the "
                 "part the provider did not serve from its prompt cache, while "
                 "`prompt tok (total)` is uncached + cache read + cache write, i.e. "
                 "the whole prompt. Comparing the uncached column alone can make a "
                 "smaller remainder look like a smaller prompt.")
    lines.append("")
    lines.append("Estimated cost prices runner-counted tokens at documented default rates "
                 "(not a provider bill). Provider-usage cost prices provider-reported "
                 "tokens at the same default rates; actual cost is the provider's own "
                 "reported bill where the store records it. Both carry the "
                 "model/version pricing assumption stated in the statistical-honesty "
                 "section. Usage deltas are stated only where both arms of a task "
                 "reported usage, and carry the protocol's caching caveat.")
    lines.append("")
    lines.append("### Cost by arm (runner-counted estimates vs provider-reported)")
    lines.append("| arm | sessions | est. cost ($) | provider-usage cost ($) | actual cost ($) |")
    lines.append("|---|---:|---:|---:|---:|")
    for arm in ARMS:
        arm_runs = [r for r in records if str(r.get("arm")) == arm]
        sessions = len(arm_runs)
        est_total = 0.0
        prov_total = 0.0
        actual_total = 0.0
        provider_reported = False
        for record in arm_runs:
            rin, rout = runner_tokens(record)
            est_total += cost_usd(rin, rout) or 0.0
            usage = record.get("usage") or {}
            total_usage = usage.get("total") or {}
            if total_usage:
                # provider-reported usage exists for at least one session in
                # this arm; without it a cost total would be a fabrication.
                provider_reported = True
            prov_total += cost_usd(total_usage.get("input_tokens"),
                                   total_usage.get("output_tokens")) or 0.0
            actual_total += total_usage.get("actual_cost_usd") or 0.0
        lines.append(f"| {arm} | {sessions} | {fmt_usd(est_total)} | "
                     f"{fmt_usd(prov_total if provider_reported else None)} | "
                     f"{fmt_usd(actual_total if provider_reported else None)} |")
    lines.append("")

    lines.append("## 3. SUTRA overhead and evidence (treatment arm)\n")
    lines.append("| task | session duration (on) | markers model saw | restore calls | restore statuses |")
    lines.append("|---|---:|---:|---:|---|")
    for task in tasks:
        for record in by_task[task].get("on", []):
            evidence = record.get("sutra_evidence") or {}
            lines.append(
                f"| {task} | {record.get('duration_s', '—')}s | "
                f"{evidence.get('tool_results_with_marker', '—')} | "
                f"{evidence.get('restore_calls', 0)} | "
                f"{', '.join(map(str, evidence.get('restore_statuses', []))) or '—'} |")
    lines.append("")

    lines.append("## 4. Statistical honesty")
    lines.append("| item | value |")
    lines.append("|---|---|")
    lines.append(f"| tasks | {len(tasks)} |")
    lines.append(f"| trials per arm per task | {trials_lo}–{trials_hi} recorded sessions |")
    lines.append(f"| total sessions | {len(records)} |")
    lines.append(f"| confidence interval | Wilson score, 95% (z = {_Z95}) |")
    lines.append("| completion rate basis | objective scorer; failures and timeouts included, never excluded |")
    lines.append(f"| cost model | documented default rates for {DEFAULT_MODEL}; estimates only, not provider bills |")
    live = "live" if any(r.get("usage") for r in records) else "not available; provider-reported usage unreported"
    lines.append(f"| provider access | {live} |")
    lines.append("")
    lines.append("Deterministic compression savings (fixture byte reduction) are measured by "
                 "sutra itself and are independent of any provider. Real provider billing "
                 "savings are the reduction in provider-reported billed tokens between the "
                 "control (off) and treatment (on) arms; this report prices both at documented "
                 "default rates, so cost figures are estimates. Model, version, provider, task "
                 "selection and repetition counts are limitations: results apply to these tasks "
                 "and this configuration, not to arbitrary workloads.")
    lines.append("")


    lines.append("## 5. Deviations\n")
    deviations = 0
    for record in records:
        notes = []
        if record.get("timed_out"):
            notes.append("timed out")
        if record.get("exit_code") not in (0, None) and not record.get("timed_out"):
            notes.append(f"exit {record.get('exit_code')}")
        if record.get("stderr_tail"):
            notes.append("stderr: " + record["stderr_tail"].strip().splitlines()[-1][:120])
        if notes:
            deviations += 1
            lines.append(f"- {record.get('arm')}/{task_name(record)} "
                         f"(seed {record.get('seed')}): {'; '.join(notes)}")
    if not deviations:
        lines.append("- none recorded")
    report = "\n".join(lines) + "\n"
    if args.out:
        pathlib.Path(args.out).write_text(report, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
