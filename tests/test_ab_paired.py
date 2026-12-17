"""The paired view of a v3 run: per-task deltas, a reproducible interval, and
an honest count of the keys that could not be paired.

An arm aggregate compares two totals and cannot say whether one task carried
the difference. These tests hold the report to the paired claim it makes: the
same task and repeat on both sides, an interval that two runs print
identically, and no invented counterpart for a task that ran in one arm only.
"""

import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "sutra_ab_report_paired", ROOT / "scripts" / "ab" / "report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def _usage(input_tokens, output_tokens, cost=None):
    usage = {
        "input_tokens": input_tokens,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": output_tokens,
        "total_prompt_tokens": input_tokens,
        "api_call_count": 1,
    }
    if cost is not None:
        usage["estimated_cost_usd"] = cost
    return usage


def _record(arm, pass_index, task, usage=None):
    return {
        "protocol": "v3",
        "arm": arm,
        "task": task,
        "seed": 1,
        "pass_index": pass_index,
        "scored": True,
        "timed_out": False,
        "usage": {"total": usage} if usage is not None else None,
        "usage_status": "reported" if usage is not None else "unreported",
        "tool_calls": 1,
        "runner_tokens": {"input": 10, "output": 5},
        "sutra_evidence": None,
        "duration_s": 1.0,
        "exit_code": 0,
    }


def _write(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")


def _run(tmp_path, off, on, name="report.md"):
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write(path_off, off)
    _write(path_on, on)
    out = tmp_path / name
    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    return out.read_text(encoding="utf-8")


def _row(text, metric):
    """The paired table row for ``metric``, as a list of cells.

    The treatment-vs-control table above also has a ``cost_usd`` row, so the
    search starts at the paired heading rather than at the top of the report.
    """
    marker = "### Paired deltas"
    assert marker in text
    paired = text[text.index(marker):]
    prefix = f"| {metric} |"
    for line in paired.splitlines():
        if line.startswith(prefix):
            return [cell.strip() for cell in line.strip("|").split("|")]
    raise AssertionError(f"no paired row for {metric!r} in:\n{text}")


def _number(cell):
    return float(cell.replace(",", "").replace("+", ""))


def _paired_records(tasks, cost_off, cost_on, prompt_off, prompt_on):
    """Both arms over the same tasks and one repeat each."""
    off = [_record("off", 1, task, _usage(prompt_off, 100, cost_off))
           for task in tasks]
    on = [_record("on", 1, task, _usage(prompt_on, 100, cost_on))
          for task in tasks]
    return off, on


def test_a_rerun_prints_the_same_interval_byte_for_byte(tmp_path):
    """An interval that moved between two runs could not be re-verified."""
    tasks = [f"task-{index}" for index in range(6)]
    off = [_record("off", pass_index, task, _usage(1000, 100, 0.02))
           for pass_index in (1, 2) for task in tasks]
    on = [_record("on", pass_index, task,
                  _usage(900 + 10 * tasks.index(task), 120, 0.019))
          for pass_index in (1, 2) for task in tasks]
    first = _run(tmp_path, off, on, "first.md")
    second = _run(tmp_path, off, on, "second.md")
    assert first == second
    assert "| no interval |" not in _row(first, "cost_usd")[4]


def test_equal_arms_report_a_zero_paired_delta(tmp_path):
    """Identical sessions on both sides: every paired delta is exactly zero."""
    tasks = [f"task-{index}" for index in range(5)]
    off, on = _paired_records(tasks, cost_off=0.02, cost_on=0.02,
                              prompt_off=1000, prompt_on=1000)
    text = _run(tmp_path, off, on)

    cost = _row(text, "cost_usd")
    assert cost[1] == "5"
    assert cost[2] == "+0.0000"
    assert cost[3] == "+0.0000"
    assert cost[5:] == ["0", "0", "5"]

    prompt = _row(text, "total_prompt")
    assert prompt[1] == "5"
    assert _number(prompt[2]) == 0.0
    assert prompt[5:] == ["0", "0", "5"]


def test_the_interval_brackets_the_mean_paired_delta(tmp_path):
    """The printed interval must contain the mean it qualifies."""
    deltas = [-0.0020, -0.0010, 0.0, 0.0010, 0.0030]
    tasks = [f"task-{index}" for index in range(len(deltas))]
    off = [_record("off", 1, task, _usage(1000, 100, 0.0200)) for task in tasks]
    on = [_record("on", 1, tasks[index],
                  _usage(1000, 100, 0.0200 + deltas[index]))
          for index in range(len(deltas))]
    text = _run(tmp_path, off, on)

    cost = _row(text, "cost_usd")
    mean = _number(cost[2])
    low, high = (part.strip(" []") for part in cost[4].split(","))
    assert _number(low) <= mean <= _number(high)
    assert cost[5:] == ["2", "2", "1"]


def test_a_task_in_one_arm_only_is_unpaired_not_matched(tmp_path):
    """No counterpart means no pair: the key is named and counted instead."""
    off = [
        _record("off", 1, "shared", _usage(1000, 100, 0.02)),
        _record("off", 1, "only-off", _usage(1000, 100, 0.02)),
    ]
    on = [_record("on", 1, "shared", _usage(900, 100, 0.02))]
    text = _run(tmp_path, off, on)

    assert "- pairs: 1 —" in text
    assert "- unpaired keys: 1 —" in text
    assert "`only-off` repeat 1: control 1" in text
    assert "| shared | 1 |" in text
    # The unpaired task contributes nothing to the paired delta.
    prompt = _row(text, "total_prompt")
    assert prompt[1] == "1"
    assert prompt[2] == "-100"


def test_a_key_run_twice_in_one_arm_is_unpaired_not_guessed(tmp_path):
    """Two control records and one treatment record leave the arm ambiguous:
    picking one would invent a comparison, so the key is named instead."""
    off = [
        _record("off", 1, "shared", _usage(1000, 100, 0.02)),
        _record("off", 1, "repeated", _usage(1000, 100, 0.02)),
        _record("off", 1, "repeated", _usage(1000, 100, 0.02)),
    ]
    on = [
        _record("on", 1, "shared", _usage(900, 100, 0.02)),
        _record("on", 1, "repeated", _usage(900, 100, 0.02)),
    ]
    text = _run(tmp_path, off, on)

    assert "- pairs: 1 —" in text
    assert "- unpaired keys: 1 —" in text
    assert "`repeated` repeat 1: control 2, treatment 1" in text
    # Only the genuine pair reaches the per-pair table and the delta.
    assert "| shared | 1 |" in text
    assert "| repeated | 1 |" not in text
    assert _row(text, "total_prompt")[2] == "-100"


def test_a_partially_reported_usage_cannot_invent_a_token_delta(tmp_path):
    """A record that omits its cache buckets has no known prompt total, so the
    pair is left out instead of summed from the buckets it did report."""
    tasks = [f"task-{index}" for index in range(5)]
    off = [_record("off", 1, task,
                   dict(_usage(1000, 100, 0.02), cache_read_tokens=9000,
                        total_prompt_tokens=10000))
           for task in tasks]
    partial = {"input_tokens": 1000, "output_tokens": 100,
               "estimated_cost_usd": 0.02}
    on = [_record("on", 1, task, partial) for task in tasks]
    text = _run(tmp_path, off, on)

    # The provider cost is stated on both sides, so cost still pairs.
    assert _row(text, "cost_usd")[1] == "5"
    # So does the output count, which the record states.
    assert _row(text, "output")[1] == "5"
    # The prompt total is unknown for the treatment: no pair states it, and no
    # delta is computed from the counts the treatment did report.
    prompt = _row(text, "total_prompt")
    assert prompt[1:3] == ["0", "unreported"]
    paired = text[text.index("### Paired deltas"):]
    assert "-9,000" not in paired
    assert "| 10,000 | unreported | n/a |" in paired


def test_a_record_outside_both_arms_leaves_the_key_unpaired(tmp_path):
    """A third-arm record leaves the key without a clean pair, so the report
    must not claim every key holds one record per arm."""
    off = [_record("off", 1, "shared", _usage(1000, 100, 0.02)),
           _record("off", 1, "clean", _usage(1000, 100, 0.02))]
    on = [_record("on", 1, "shared", _usage(900, 100, 0.02)),
          _record("on", 1, "clean", _usage(900, 100, 0.02)),
          _record("both", 1, "shared", _usage(900, 100, 0.02))]
    text = _run(tmp_path, off, on)

    assert "- pairs: 1 —" in text
    assert "- unpaired keys: 1 —" in text
    assert "`shared` repeat 1: control 1, treatment 1, other arm 1" in text
    assert "- unpaired keys: 0" not in text
    assert "| shared | 1 |" not in text
    assert "| clean | 1 |" in text


def test_a_mean_that_rounds_to_zero_keeps_its_direction(tmp_path):
    """Three improved pairs and two worsened pairs average to -0.2 tokens,
    which must not print as `-0` beside non-zero counts."""
    tasks = [f"task-{index}" for index in range(5)]
    treatment = [999, 999, 999, 1001, 1001]
    off = [_record("off", 1, task, _usage(1000, 100, 0.02)) for task in tasks]
    on = [_record("on", 1, tasks[index],
                  _usage(treatment[index], 100, 0.02))
          for index in range(len(tasks))]
    text = _run(tmp_path, off, on)

    prompt = _row(text, "total_prompt")
    assert prompt[2] == "-0.2"
    assert prompt[5:] == ["3", "2", "0"]


def test_the_interval_reads_the_last_resample_index():
    """The 97.5% bound is the last resample index, not the resample count.

    Chosen so the two rules differ: reading index 1950 of a 2,000-long list
    prints +0.0012, while the last index (1,999) prints +0.0010.
    """
    ci = report.bootstrap_mean_ci([-0.005, -0.001, 0.003, -0.004, 0.0])
    assert ci is not None
    assert [report.fmt_signed(bound, "usd", 4) for bound in ci] == \
        ["-0.0038", "+0.0010"]


def test_too_few_pairs_prints_them_and_reports_no_interval(tmp_path):
    """Three pairs are evidence, but not enough for a percentile bootstrap;
    the report says so instead of printing an interval it cannot support."""
    tasks = ["alpha", "beta", "gamma"]
    costs = [(0.0200, 0.0190), (0.0200, 0.0195), (0.0200, 0.0205)]
    off = [_record("off", 1, task, _usage(1000, 100, cost[0]))
           for task, cost in zip(tasks, costs)]
    on = [_record("on", 1, task, _usage(1000, 100, cost[1]))
          for task, cost in zip(tasks, costs)]
    text = _run(tmp_path, off, on)

    assert "| no interval |" in text
    assert ("- no interval reported: 3 pair(s) is fewer than the 5 a "
            "percentile bootstrap needs") in text
    for task in tasks:
        assert f"| {task} | 1 |" in text


def test_a_sparse_metric_is_named_instead_of_given_an_interval(tmp_path):
    """A metric stated on fewer than five pairs has no interval of its own,
    and the report says which metric that is and why."""
    tasks = [f"task-{index}" for index in range(5)]
    off = [_record("off", 1, task, _usage(1000, 100, 0.02)) for task in tasks]
    on = []
    for index, task in enumerate(tasks):
        usage = _usage(1000, 100, 0.02)
        if index == 0:
            del usage["output_tokens"]  # one pair states no output count
        on.append(_record("on", 1, task, usage))
    text = _run(tmp_path, off, on)

    assert _row(text, "total_prompt")[4] != "no interval"
    output = _row(text, "output")
    assert output[1] == "4"
    assert output[4] == "no interval"
    assert "- no interval for output: 4 pair(s) state it on both sides" in text
    assert "the interval is a percentile bootstrap" in text


def test_a_list_price_set_with_a_gap_reports_no_cost_rather_than_a_basis(
        tmp_path):
    """List price needs token counts on every pair; a missing side leaves the
    cost unreported instead of printing an empty row under a basis."""
    tasks = [f"task-{index}" for index in range(5)]
    off = [_record("off", 1, task, _usage(1000, 100)) for task in tasks]
    off[0] = _record("off", 1, tasks[0])
    on = [_record("on", 1, task, _usage(900, 100)) for task in tasks]
    text = _run(tmp_path, off, on)

    assert "- pairs: 5 —" in text
    assert _row(text, "cost_usd")[1:4] == ["0", "unreported", "unreported"]
    assert "- cost basis: none —" in text
    # With no shared basis every cost cell is a gap, not a list-price estimate.
    assert "| task-0 | 1 | unreported | unreported | n/a |" in text
    # The token rows do not depend on the price, so the missing cost basis
    # leaves them reported.
    prompt = _row(text, "total_prompt")
    assert prompt[1:3] == ["4", "-100"]
    assert _row(text, "output")[1] == "4"


def test_a_list_price_set_cannot_price_a_session_that_omits_a_count(
        tmp_path):
    """The list price reads input and output. A session that states only one of
    them has no price, so the set reports no cost basis instead of charging the
    missing count as zero."""
    tasks = [f"task-{index}" for index in range(5)]
    off = [_record("off", 1, task, _usage(1000, 100)) for task in tasks]
    on = []
    for task in tasks:
        usage = _usage(900, 100)
        del usage["output_tokens"]
        on.append(_record("on", 1, task, usage))
    text = _run(tmp_path, off, on)

    assert "- pairs: 5 —" in text
    assert _row(text, "cost_usd")[1:4] == ["0", "unreported", "unreported"]
    assert "- cost basis: none —" in text
    assert "| task-0 | 1 | unreported | unreported | n/a |" in text
    # The input count alone is stated on both sides, so the prompt still pairs.
    assert _row(text, "total_prompt")[1] == "5"
