"""Unit tests for the pure parts of ``bench/native_latency.py``.

These test aggregation math only — no wall-clock assertions, no Rust
binding, no built ``sutra_node.node`` required. Safe to run in any CI.

The benchmark script's module is importable without a binding: the binding
load check happens inside ``main()``, not at import time.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))

import native_latency as nl  # noqa: E402


def test_median_of_five():
    assert nl.summarize([1, 2, 3, 4, 5])["median_ms"] == 3


def test_p90_is_nearest_rank():
    # nearest-rank: rank = ceil(90/100 * 5) = ceil(4.5) = 5 -> element index 4
    result = nl.summarize([1, 2, 3, 4, 5])
    assert result["p90_ms"] == 5


def test_p90_of_ten():
    # rank = ceil(0.9 * 10) = ceil(9) = 9 -> element index 8 (value 9)
    data = list(range(1, 11))
    assert nl.summarize(data)["p90_ms"] == 9


def test_summarize_rounds_to_4_decimals():
    data = [1.00005, 2.00005, 3.00005]
    result = nl.summarize(data)
    assert result["median_ms"] == round(2.00005, 4)


def test_summarize_empty_no_divide_by_zero():
    result = nl.summarize([])
    assert result == {
        "run_count": 0,
        "median_ms": None,
        "p90_ms": None,
        "min_ms": None,
        "max_ms": None,
    }


def test_declined_path_contributes_zero_runs():
    rows = [
        {
            "path": "python-in-process",
            "name": "a",
            "times_ms": [1.0, 2.0],
            "declined": False,
        },
        {
            "path": "native",
            "name": "a",
            "times_ms": [10.0, 20.0, 30.0],
            "declined": True,
        },
        {
            "path": "subprocess",
            "name": "a",
            "times_ms": [5.0],
            "declined": False,
        },
    ]
    stats = nl.aggregate_rows(rows)
    assert stats["python-in-process"]["run_count"] == 2
    assert stats["subprocess"]["run_count"] == 1
    # declined path: run_count 0, no samples in the aggregate
    assert stats["native"]["run_count"] == 0
    assert stats["native"]["median_ms"] is None


def test_ratio_range_from_per_repetition_medians_not_pooled():
    # Pooled samples would give a different answer than per-rep medians.
    # Rep 1: in-process 10, subprocess 100 -> ratio 10x
    # Rep 2: in-process 100, subprocess 110 -> ratio 1.1x
    # Pooled: min(sub)/max(ip) ... but the correct answer is min/max of
    # per-rep medians: min=1.1, max=10.
    rep_medians = {
        "python-in-process": [10.0, 100.0],
        "native": [None, None],
        "subprocess": [100.0, 110.0],
    }
    lo, hi = nl.compute_ratio_range(rep_medians)
    assert lo == 1.1
    assert hi == 10.0


def test_ratio_range_none_when_no_valid_pairs():
    rep_medians = {
        "python-in-process": [None, 0.0],
        "native": [None, None],
        "subprocess": [None, 50.0],
    }
    assert nl.compute_ratio_range(rep_medians) == (None, None)


def test_declined_samples_land_only_in_decline_check():
    # Simulate the main() aggregation: declined native samples go to
    # native_decline_check, not to aggregated["native"].
    rows = [
        {
            "path": "native",
            "name": "a",
            "times_ms": [5.0, 6.0],
            "declined": True,
        },
    ]
    stats = nl.aggregate_rows(rows)
    assert stats["native"]["run_count"] == 0

    decline_times = []
    for r in rows:
        if r["path"] == "native" and r["declined"]:
            decline_times.extend(r["times_ms"])
    decline_check = nl.summarize(decline_times) if decline_times else None
    assert decline_check == {
        "run_count": 2,
        "median_ms": 5.5,
        "p90_ms": 6.0,
        "min_ms": 5.0,
        "max_ms": 6.0,
    }


def test_module_imports_without_binding():
    # Already imported above; just confirm no binding-dependent names leak.
    assert hasattr(nl, "summarize")
    assert hasattr(nl, "compute_ratio_range")
    assert hasattr(nl, "aggregate_rows")
    assert hasattr(nl, "discover_fixtures")
