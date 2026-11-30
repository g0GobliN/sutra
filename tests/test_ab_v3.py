"""Tests for protocol v3, the large-result A/B corpus.

The v1/v2 tasks are answered by narrowing with shell commands, so the tool
results that reach the model are a few hundred bytes and SUTRA never rewrites
them. Protocol v3 states the file and the command, so one 26-49 KB result
lands in the conversation and the whole-task comparison exercises SUTRA.

Hermetic: fixtures, scorers and self-checks only; no model and no host.
"""

import hashlib
import importlib.util
import json
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run = _load("sutra_ab_run_v3", ROOT / "scripts" / "ab" / "run.py")

V3_NAMES = (
    "v3-json-record",
    "v3-test-failure",
    "v3-patch-constant",
    "v3-traceback",
    "v3-mixed-file",
    "v3-canary",
)

V1_NAMES = (
    "log-failure", "traceback", "assertion", "patch", "json-record",
    "buried", "boundary", "coding",
)


def _build(task_name, seed=9_000):
    for name, _prompt, setup, _scorer in run.V3_TASKS:
        if name == task_name:
            workspace = pathlib.Path(tempfile.mkdtemp(prefix=f"v3-{name}-"))
            evidence = setup(workspace, random.Random(seed))
            return workspace, evidence
    raise AssertionError(f"no v3 task named {task_name}")


def _digest(workspace):
    h = hashlib.sha256()
    for path in sorted(workspace.rglob("*")):
        if path.is_file():
            h.update(path.name.encode())
            h.update(path.read_bytes())
    return h.hexdigest()


def test_protocol_v3_has_exactly_the_six_large_result_tasks():
    assert tuple(task[0] for task in run.PROTOCOLS["v3"]) == V3_NAMES


def test_the_frozen_v1_and_v2_task_names_are_unchanged():
    assert tuple(task[0] for task in run.PROTOCOLS["v1"]) == V1_NAMES
    v2_names = tuple(task[0] for task in run.PROTOCOLS["v2"])
    assert v2_names[: len(V1_NAMES)] == V1_NAMES
    assert len(v2_names) == 30


def test_every_v3_fixture_is_deterministic_and_large_enough():
    for name in V3_NAMES:
        first, _ = _build(name, seed=9_000)
        second, _ = _build(name, seed=12_345)
        try:
            assert _digest(first) == _digest(second), name
            size = run.fixture_bytes(first, name)
            assert size > 32_000, f"{name} fixture is only {size} B"
            assert run.MIN_PAYLOAD_BYTES <= size <= run.MAX_PAYLOAD_BYTES, (
                f"{name} fixture is {size} B, outside the sized window")
        finally:
            shutil.rmtree(first, ignore_errors=True)
            shutil.rmtree(second, ignore_errors=True)


def test_every_v3_scorer_accepts_its_planted_answer_and_rejects_a_wrong_one():
    for name, _prompt, setup, scorer in run.V3_TASKS:
        workspace = pathlib.Path(tempfile.mkdtemp(prefix=f"v3-score-{name}-"))
        try:
            evidence = setup(workspace, random.Random(9_000))
            if "planted_type" in evidence:
                answer = f'{evidence["planted_type"]} {evidence["planted_token"]}'
            elif "planted_file" in evidence:
                answer = f'{evidence["planted_file"]} {evidence["planted"]}'
            else:
                answer = evidence["planted"]
            good, _ = scorer(workspace, answer, evidence)
            bad, _ = scorer(workspace, "I do not know", evidence)
            assert good is True, f"{name} rejects its planted answer"
            assert bad is False, f"{name} accepts an unrelated answer"
        finally:
            shutil.rmtree(workspace, ignore_errors=True)


def test_the_v1_patch_answer_keeps_its_file_and_token_shape():
    for name, _prompt, setup, _scorer in run.PROTOCOLS["v1"]:
        if name != "patch":
            continue
        workspace = pathlib.Path(tempfile.mkdtemp(prefix="v1-patch-"))
        try:
            evidence = setup(workspace, random.Random(9_000))
            answer = run.planted_answer(evidence)
            assert answer == (f'{evidence["planted_file"]} '
                               f'{evidence["planted_token"]}')
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
        break
    else:
        raise AssertionError("protocol v1 has no patch task")


def test_the_v1_selfcheck_still_passes_with_its_original_evidence():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v1", "--selfcheck"],
        capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v1/patch: scorer OK" in proc.stdout


def test_the_v3_selfcheck_passes():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--selfcheck"],
        capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v3/v3-canary: scorer OK" in proc.stdout


def test_a_v3_dry_run_writes_six_sized_records_without_a_host():
    out = pathlib.Path(tempfile.mkdtemp(prefix="v3-dry-"))
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
             "--protocol", "v3", "--dry-run", "--out", str(out)],
            capture_output=True, text=True, timeout=300,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        records = [json.loads(line) for line in
                   (out / "results-v3-on-pass1.jsonl").read_text().splitlines()]
        assert [record["task"] for record in records] == list(V3_NAMES)
        assert all(record["dry_run"] is True for record in records)
        for record in records:
            assert record["fixture_bytes"] > 32_000
            assert record["plugin_state"]["sutra_enabled"] is None
    finally:
        shutil.rmtree(out, ignore_errors=True)
