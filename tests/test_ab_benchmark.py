"""The A/B protocol's scorers are frozen before the first live run — CI holds them.

docs/development/ab-benchmark.md is the contract; scripts/ab/run.py implements it. These
tests keep the two in sync without any model: the scorer self-check must pass
(positive and negative), and every text fixture must be sized for the real
pipeline — big enough that SUTRA rewrites it (over the 24,576 B threshold),
small enough to survive Hermes' own 50,000-byte terminal cap.
"""

import importlib.util
import json
import os
import pathlib
import random
import stat
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("sutra_ab", ROOT / "scripts" / "ab" / "run.py")
ab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ab)

report_spec = importlib.util.spec_from_file_location(
    "sutra_ab_report_v3", ROOT / "scripts" / "ab" / "report.py")
report = importlib.util.module_from_spec(report_spec)
report_spec.loader.exec_module(report)


def test_every_scorer_accepts_its_own_answer_and_rejects_a_wrong_one():
    assert ab.selfcheck() == 0


def test_every_text_fixture_is_sized_for_the_real_pipeline():
    workspace = pathlib.Path(tempfile.mkdtemp(prefix="sutra-ab-size-"))
    for index, (name, _, setup, _) in enumerate(ab.PROTOCOLS["v2"]):
        evidence = setup(workspace / name, random.Random(1_000 + index))
        if "test_cmd" in evidence:  # the coding task is a repo, not a payload
            continue
        size = ab.fixture_bytes(workspace / name, name)
        assert ab.MIN_PAYLOAD_BYTES <= size <= ab.MAX_PAYLOAD_BYTES, (name, size)


def test_buried_clue_is_elided_and_boundary_token_survives(sutra):
    """The two placement-sensitive tasks must hold against the real compressor:
    task 6's clue must vanish from the compressed copy (recovery is required),
    task 7's token must stay visible (boundary evidence is kept)."""
    for name, index, expected_visible in (("buried", 5, False), ("boundary", 6, True)):
        task, prompt, setup, scorer = ab.PROTOCOLS["v1"][index]
        del task, prompt, scorer
        workspace = pathlib.Path(tempfile.mkdtemp(prefix="sutra-ab-place-"))
        evidence = setup(workspace, random.Random(2_000 + index))
        payload_file = next(p for p in workspace.rglob("*")
                            if p.is_file() and p.stat().st_size > 1_000)
        out, stats = sutra.compress(payload_file.read_text(encoding="utf-8"))
        assert stats["rule"] == "head-tail", (name, stats["rule"])
        assert (evidence["planted"] in out) is expected_visible, name


def _hanging_hermes(tmp_path):
    """A `hermes` on PATH that never answers, to prove the runner never waits on it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "hermes"
    stub.write_text("#!/bin/sh\nexec sleep 300\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return bin_dir


needs_posix_stub = pytest.mark.skipif(
    os.name == "nt", reason="a POSIX shell stub is needed to fake a hanging host")


def test_rerunning_into_existing_records_aborts(tmp_path):
    """A stale results file must never mix with a fresh run: the second
    invocation into the same arm/pass file aborts with a clear error."""
    import subprocess
    import sys as _sys
    out = tmp_path / "v5"
    first = subprocess.run(
        [_sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--dry-run", "--arm", "on", "--out", str(out)],
        capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert first.returncode == 0
    assert (out / "results-v1-on-pass1.jsonl").stat().st_size > 0
    second = subprocess.run(
        [_sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--dry-run", "--arm", "on", "--out", str(out)],
        capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert second.returncode == 2
    assert "ABORT" in second.stdout and "mix" in second.stdout


@needs_posix_stub
def test_a_dry_run_never_probes_the_host(tmp_path):
    """A dry run exercises the mechanics only. It must not call `hermes`, which
    is a full CLI start (26.6 s on the box where this was found): with a host
    that never answers, the run still finishes promptly and writes its records."""
    bin_dir = _hanging_hermes(tmp_path)
    out = tmp_path / "v5"
    env = dict(os.environ,
               PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--dry-run", "--arm", "on", "--out", str(out)],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env)
    elapsed = time.monotonic() - started
    assert done.returncode == 0, done.stderr
    assert elapsed < 30, f"the dry run waited {elapsed:.0f}s on the host"
    assert "host state not probed" in done.stdout
    assert (out / "results-v1-on-pass1.jsonl").stat().st_size > 0


@needs_posix_stub
def test_the_host_probe_is_bounded(tmp_path, monkeypatch):
    """The live probe keeps its own short budget: an unresponsive `hermes` becomes
    an unknown state, not a benchmark that hangs."""
    bin_dir = _hanging_hermes(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    started = time.monotonic()
    state = ab.plugin_state(timeout=1.0)
    elapsed = time.monotonic() - started
    assert elapsed < 5, f"the probe took {elapsed:.1f}s"
    assert state == {"sutra_installed": None, "sutra_enabled": None}


@needs_posix_stub
def test_probe_timeout_flag_is_parsed_and_forwarded(tmp_path, monkeypatch, capsys):
    """`--probe-timeout` must reach the host probe through the real parser: with a
    `hermes` that never answers, 0.5 s aborts the whole run in well under the old
    120 s default. Unknown state is not a guess, so the run stops before any
    fixture work with a message that names the probe, not a plugin mismatch."""
    bin_dir = _hanging_hermes(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(ab, "HOST_PROBE_TIMEOUT_S", 1.0)
    seen = []
    real_probe = ab.plugin_state

    def capture(timeout=ab.HOST_PROBE_TIMEOUT_S):
        seen.append(timeout)
        return real_probe(timeout)

    monkeypatch.setattr(ab, "plugin_state", capture)
    monkeypatch.setattr(sys, "argv", [
        "run.py", "--arm", "on", "--out", str(tmp_path / "v5"),
        "--pass-index", "1", "--seed", "1", "--timeout", "1",
        "--probe-timeout", "0.5",
    ])
    started = time.monotonic()
    assert ab.main() == 2
    elapsed = time.monotonic() - started
    assert elapsed < 5, f"the configured probe took {elapsed:.1f}s"
    assert seen == [0.5]
    out = capsys.readouterr().out
    assert "could not read the live plugin state" in out
    assert not (tmp_path / "v5" / "results-v1-on-pass1.jsonl").exists()


def test_probe_timeout_rejects_nonpositive_values(tmp_path, monkeypatch, capsys):
    """A zero or negative budget would make the probe useless; argparse rejects
    both before the runner can read any host state or write any record."""
    for value in ("0", "-1"):
        monkeypatch.setattr(sys, "argv", [
            "run.py", "--dry-run", "--out", str(tmp_path / "v5"),
            "--probe-timeout", value,
        ])
        with pytest.raises(SystemExit) as excinfo:
            ab.main()
        assert excinfo.value.code == 2
    assert capsys.readouterr().err.count("must be greater than zero") == 2
    assert not (tmp_path / "v5").exists()


# ---------------------------------------------------------------------------
# Protocol v3: one file per arm, several passes in it.

def _usage(input_tokens, cache_read, output_tokens, api_calls=2, cost=None):
    usage = {
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read,
        "output_tokens": output_tokens,
        "cache_write_tokens": 0,
        "total_prompt_tokens": input_tokens + cache_read,
        "api_call_count": api_calls,
    }
    if cost is not None:
        usage["estimated_cost_usd"] = cost
    return usage


def _v3_record(arm, pass_index, task, usage=None, scored=True):
    return {
        "protocol": "v3",
        "host": "hermes",
        "arm": arm,
        "paired": True,
        "task": task,
        "seed": 1,
        "pass_index": pass_index,
        "dry_run": False,
        "plugin_state": {"sutra_installed": True, "sutra_enabled": arm == "on"},
        "fixture_bytes": 30_000,
        "evidence": {"planted": "x"},
        "started_at": "2026-12-01T00:00:00+0900",
        "final_answer": "x",
        "session_id": f"{arm}-{pass_index}-{task}",
        "scored": scored,
        "score_detail": "planted",
        "usage": {"total": usage} if usage is not None else None,
        "usage_source": "hermes-session-store" if usage is not None else None,
        "usage_status": "reported" if usage is not None else "unreported",
        "tool_calls": 1,
        "runner_tokens": {"input": 10, "output": 5},
        "sutra_evidence": None,
        "duration_s": 1.0,
        "exit_code": 0,
    }


def _write_jsonl(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")


def test_report_aggregates_v3_arms_deltas_and_unreported_sessions(tmp_path):
    """One file per arm, two passes each: the report groups the records
    itself, prices only reported usage, and names the session it could not
    price. The unreported row is still a session that failed."""

    off = [
        _v3_record("off", 1, "v3-json-record", _usage(1000, 3000, 500)),
        _v3_record("off", 1, "v3-test-failure", _usage(1000, 3000, 500)),
        _v3_record("off", 2, "v3-json-record", _usage(1000, 3000, 500)),
        _v3_record("off", 2, "v3-test-failure", None, scored=False),
    ]
    on = [
        _v3_record("on", 1, "v3-json-record", _usage(600, 3400, 400)),
        _v3_record("on", 1, "v3-test-failure", _usage(600, 3400, 400)),
        _v3_record("on", 2, "v3-json-record", _usage(600, 3400, 400)),
        _v3_record("on", 2, "v3-test-failure", _usage(600, 3400, 400)),
    ]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert "## Protocol v3 — per-arm aggregates" in text
    # Sessions and passes cover every record, the unreported row included;
    # input/cache/output/cost cover the reported ones only.
    assert "| off | 4 | 3/4 | 3,000 | 9,000 | 1,500 | 12,000 | 0.022500 | 0.007500 | 6 |" in text
    assert "| on | 4 | 4/4 | 2,400 | 13,600 | 1,600 | 16,000 | 0.022000 | 0.005500 | 8 |" in text
    # The unreported session is named, never priced.
    assert "- off: 1 session(s) have unreported usage" in text
    assert "- off: api_calls is summed over 3 of 4 session(s)" in text

    # Treatment-vs-control deltas, absolute and percent.
    assert "| sessions | 4 | 4 | +0 | +0.0% |" in text
    assert "| passed | 3 | 4 | +1 | +33.3% |" in text
    assert "| pass rate | 75.0% | 100.0% | +25.0 pp | +33.3% |" in text
    assert "| input | 3,000 | 2,400 | -600 | -20.0% |" in text
    assert "| cache_read | 9,000 | 13,600 | +4,600 | +51.1% |" in text
    assert "| output | 1,500 | 1,600 | +100 | +6.7% |" in text
    assert "| total_prompt | 12,000 | 16,000 | +4,000 | +33.3% |" in text
    assert "| cost_usd | 0.022500 | 0.022000 | -0.000500 | -2.2% |" in text
    assert "| cost_per_success | 0.007500 | 0.005500 | -0.002000 | -26.7% |" in text
    assert "| api_calls | 6 | 8 | +2 | +33.3% |" in text

    # Drift between the two passes stays visible.
    assert "### Per-pass breakpoint (drift between passes)" in text
    assert "| 2 | off | 2 | 1/2 | 1,000 | 3,000 | 500 | 4,000 | 0.007500 | 0.007500 | 2 |" in text


def test_report_prefers_provider_reported_cost(tmp_path):
    """A provider-priced session carries the cache discount; re-pricing only
    uncached input would report a different (and wrong) total."""
    off = [
        _v3_record("off", 1, "v3-json-record",
                   _usage(1000, 9000, 500, cost=0.001000)),
        _v3_record("off", 1, "v3-test-failure",
                   _usage(1000, 9000, 500, cost=0.000500)),
    ]
    on = [
        _v3_record("on", 1, "v3-json-record",
                   _usage(600, 9400, 400, cost=0.000800)),
        _v3_record("on", 1, "v3-test-failure",
                   _usage(600, 9400, 400, cost=0.000400)),
    ]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert "| off | 2 | 2/2 | 2,000 | 18,000 | 1,000 | 20,000 | 0.001500 | 0.000750 | 4 |" in text
    assert "| on | 2 | 2/2 | 1,200 | 18,800 | 800 | 20,000 | 0.001200 | 0.000600 | 4 |" in text
    assert "| cost_usd | 0.001500 | 0.001200 | -0.000300 | -20.0% |" in text
    assert "provider-reported session cost" in text
    assert "| cache share | 90.0% | 94.0% | +4.0 pp | +4.4% |" in text


def test_report_never_mixes_reported_and_repriced_costs(tmp_path):
    """One arm, one number: a session that states a cost and one that does not
    cannot be added into a total that means anything."""
    off = [
        _v3_record("off", 1, "v3-json-record",
                   _usage(1000, 0, 500, cost=0.001000)),
        _v3_record("off", 1, "v3-test-failure", _usage(1000, 0, 500)),
    ]
    on = [_v3_record("on", 1, "v3-json-record",
                     _usage(1000, 0, 500, cost=0.001000))]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert "- off: 1 of 2 usage-reporting session(s) state a cost" in text
    # The partial arm reports no cost at all rather than a re-priced guess.
    assert "| off | 2 | 2/2 | 2,000 | 0 | 1,000 | 2,000 | unreported | unreported | 4 |" in text
    assert "| cost_usd | unreported | 0.001000 | n/a | n/a |" in text


def test_report_cache_share_uses_the_cache_eligible_prompt(tmp_path):
    """Cache writes were never eligible for a cache read; counting them in the
    denominator would understate the share the row exists to explain."""
    usage = {"input_tokens": 100, "cache_read_tokens": 900,
             "cache_write_tokens": 400, "output_tokens": 100,
             "total_prompt_tokens": 1400, "api_call_count": 1}
    off = [_v3_record("off", 1, "v3-json-record", usage),
           _v3_record("off", 1, "v3-test-failure", usage)]
    on = [_v3_record("on", 1, "v3-json-record", usage),
          _v3_record("on", 1, "v3-test-failure", usage)]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    # 900 / (900 + 100) = 90.0%, not 900 / 1400.
    assert "| cache share | 90.0% | 90.0% | +0.0 pp | +0.0% |" in text


def test_the_v3_aggregate_leaves_the_v1_output_alone(tmp_path):
    """v1 keeps its frozen output; only v3 grows the aggregate section."""
    records = [
        {"protocol": "v1", "arm": arm, "task": "log-failure", "seed": 1,
         "pass_index": 1, "scored": True, "timed_out": False, "duration_s": 1.0,
         "usage": None, "runner_tokens": None, "tool_calls": 0,
         "sutra_evidence": None, "exit_code": 0, "stderr_tail": ""}
        for arm in ("off", "on")
    ]
    path = tmp_path / "results-v1.jsonl"
    _write_jsonl(path, records)
    out = tmp_path / "report.md"

    assert report.main([str(path), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "- protocol: v1" in text
    assert "## 1. Task completion (objective scorers)" in text
    assert "per-arm aggregates" not in text
    assert "Treatment vs control" not in text
    assert "Per-pass breakpoint" not in text


def test_report_exits_nonzero_for_an_unsupported_protocol(tmp_path):
    """A typo in the protocol field is an error, not a silent empty table."""
    path = tmp_path / "results-v9.jsonl"
    _write_jsonl(path, [{"protocol": "v9", "arm": "on", "task": "log-failure"}])

    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "report.py"), str(path)],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))

    assert done.returncode != 0
    assert "unsupported protocol `v9`" in done.stdout
    assert "v1, v2, v3" in done.stdout


def test_a_pass_that_flips_the_sign_is_not_reported_as_one_number(tmp_path):
    """Two passes over the same tasks can disagree in sign: provider prefix
    caches outlive a session, so the pass that runs later is served cheaper
    whatever the plugin does. A pooled delta whose sign depends on the pass is
    run-to-run variation, and the report has to say so."""
    off = [_v3_record("off", 1, "v3-json-record", _usage(9000, 1000, 500)),
           _v3_record("off", 2, "v3-json-record", _usage(900, 9100, 500))]
    on = [_v3_record("on", 1, "v3-json-record", _usage(5200, 4000, 400)),
          _v3_record("on", 2, "v3-json-record", _usage(1700, 8300, 400))]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert ("- treatment minus control is -3,800 in pass 1, +800 in pass 2"
            in text)
    assert "so the sign of the effect depends on the pass" in text
    assert "re-run with `--cache-buster session`" in text


def test_passes_that_agree_get_no_instability_note(tmp_path):
    """The note exists to stop a reader trusting an effect the arms do not
    show: when both passes point the same way it must stay quiet."""
    off = [_v3_record("off", 1, "v3-json-record", _usage(9000, 1000, 500)),
           _v3_record("off", 2, "v3-json-record", _usage(9100, 900, 500))]
    on = [_v3_record("on", 1, "v3-json-record", _usage(5200, 4000, 400)),
          _v3_record("on", 2, "v3-json-record", _usage(5300, 3900, 400))]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert "the sign of the effect depends on the pass" not in text


def test_every_session_gets_its_own_cache_buster(tmp_path):
    """A shared first line lets the provider serve the second pass from cache:
    each session needs its own tag, and the tag has to reach the prompt."""
    import subprocess
    import sys as _sys

    out = tmp_path / "busted"
    done = subprocess.run(
        [_sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--dry-run", "--arm", "on", "--out", str(out),
         "--cache-buster", "session"],
        capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert done.returncode == 0, done.stderr
    rows = [json.loads(line) for line in
            (out / "results-v1-on-pass1.jsonl").read_text().splitlines()]
    nonces = [row["cache_buster"] for row in rows]
    assert len(rows) > 1
    assert all(nonces)
    assert len(set(nonces)) == len(nonces)
    assert "[session " in done.stdout

    plain = tmp_path / "plain"
    done = subprocess.run(
        [_sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--dry-run", "--arm", "on", "--out", str(plain),
         "--cache-buster", "none"],
        capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert done.returncode == 0, done.stderr
    rows = [json.loads(line) for line in
            (plain / "results-v1-on-pass1.jsonl").read_text().splitlines()]
    assert {row["cache_buster"] for row in rows} == {None}
    assert "[session " not in done.stdout


def test_a_pass_with_no_change_is_not_a_direction(tmp_path):
    """A zero delta is not a sign: two passes that agree, one of them dead
    level, must not be reported as a flip."""
    off = [_v3_record("off", 1, "v3-json-record", _usage(5000, 5000, 500)),
           _v3_record("off", 2, "v3-json-record", _usage(5100, 4900, 500))]
    on = [_v3_record("on", 1, "v3-json-record", _usage(5000, 5000, 400)),
          _v3_record("on", 2, "v3-json-record", _usage(5200, 4800, 400))]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert "treatment minus control" not in text


def test_a_pass_without_usage_is_skipped_not_crashed(tmp_path):
    """A pass where nothing reported usage cannot enter the drift note: its
    input total is None, and subtracting None is not a comparison."""
    off = [_v3_record("off", 1, "v3-json-record", None, scored=False),
           _v3_record("off", 2, "v3-json-record", _usage(9000, 1000, 500))]
    on = [_v3_record("on", 1, "v3-json-record", _usage(5000, 1000, 400)),
          _v3_record("on", 2, "v3-json-record", _usage(5200, 1000, 400))]
    path_off = tmp_path / "results-v3-off.jsonl"
    path_on = tmp_path / "results-v3-on.jsonl"
    _write_jsonl(path_off, off)
    _write_jsonl(path_on, on)
    out = tmp_path / "report.md"

    assert report.main([str(path_on), str(path_off), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")

    assert "treatment minus control" not in text
    assert "| cost_usd |" in text
