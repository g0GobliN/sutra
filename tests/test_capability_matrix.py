"""The capability matrix docs must stay in lockstep with their generator.

Anyone who hand-edits ``docs/reference/capability-matrix.md`` or
``docs/reference/capability-matrix.json`` without running
``scripts/gen_capability_matrix.py`` will fail this test, because the test
regenerates and then asserts a clean diff on both docs.

Skips cleanly when git is unavailable or the generated JSON is absent.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "scripts" / "gen_capability_matrix.py"
MATRIX_JSON = ROOT / "docs" / "reference" / "capability-matrix.json"
MATRIX_MD = ROOT / "docs" / "reference" / "capability-matrix.md"

VALID_STATUSES = {"full", "partial", "missing", "unverified"}


@pytest.fixture
def regenerated_matrix():
    """Regenerate the matrix docs, then return the parsed JSON.

    Skips if git is unavailable or the JSON file is missing before we start.
    """
    if not MATRIX_JSON.is_file():
        pytest.skip(f"{MATRIX_JSON} is missing")
    try:
        subprocess.run(["git", "--version"], check=True, capture_output=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        pytest.skip("git is not available")

    gen = subprocess.run(
        ["python3", str(GENERATOR)], cwd=ROOT, capture_output=True, text=True
    )
    assert gen.returncode == 0, (
        f"gen_capability_matrix.py exited {gen.returncode}\n"
        f"stdout:\n{gen.stdout}\nstderr:\n{gen.stderr}"
    )

    # The real guard: docs must not drift from the generator. Show the head of
    # the diff in the assertion message so a drift is obvious.
    diff = subprocess.run(
        ["git", "diff", "--exit-code", "--", str(MATRIX_MD), str(MATRIX_JSON)],
        cwd=ROOT, capture_output=True, text=True,
    )
    head = "\n".join(diff.stdout.splitlines()[:40])
    assert diff.returncode == 0, (
        "docs/reference/capability-matrix.md or docs/reference/capability-matrix.json drifted from "
        f"scripts/gen_capability_matrix.py. Diff head:\n{head}"
    )

    return json.loads(MATRIX_JSON.read_text())


def test_matrix_counts_and_shape(regenerated_matrix):
    data = regenerated_matrix
    assert data["capability_count"] == 37
    assert data["surface_count"] == 10
    assert data["cells"] == 37 * 10
    assert set(data["counts"]) <= VALID_STATUSES


def test_tool_catalog_description_caps_match_mode_policy():
    import mode_policy

    data = json.loads(MATRIX_JSON.read_text(encoding="utf-8"))
    cap = next(c for c in data["capabilities"] if c["id"] == "hybrid-tool-catalog")
    for mode in ("balanced", "aggressive", "beast"):
        hybrid = mode_policy.MODE_POLICIES[mode].hybrid
        pair = f"{hybrid.top_description_cap}/{hybrid.nested_description_cap}"
        assert pair in cap["what_full"], (mode, pair, cap["what_full"])


def test_every_cell_has_valid_status_and_evidence(regenerated_matrix):
    data = regenerated_matrix
    capabilities = data["capabilities"]
    assert len(capabilities) == 37
    assert {
        "hybrid-controller",
        "hybrid-prose",
        "hybrid-tool-catalog",
        "hybrid-history",
        "policy-guidance",
    } <= {cap["id"] for cap in capabilities}

    bad_status = []
    bare_cell = []
    for cap in capabilities:
        for surface, cell in cap["surfaces"].items():
            if cell["status"] not in VALID_STATUSES:
                bad_status.append((cap["id"], surface, cell["status"]))
            if not cell.get("evidence") and not cell.get("note"):
                bare_cell.append((cap["id"], surface))

    assert not bad_status, f"invalid statuses: {bad_status}"
    assert not bare_cell, f"cells with no evidence and no note: {bare_cell}"


def test_every_capability_has_required_fields(regenerated_matrix):
    for cap in regenerated_matrix["capabilities"]:
        for key in ("id", "name", "group", "what_full", "surfaces"):
            assert key in cap, f"capability missing {key!r}: {cap.get('id')}"
        assert len(cap["surfaces"]) == 10
