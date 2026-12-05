#!/usr/bin/env python3
"""Measure the Rust paths against the Python implementations they replace.

The numbers in `docs/rust-engine.md` come from this script. It prints one
markdown table per workload and, with `--json`, the raw timings, so a release
can record what the native paths actually cost on the machine that ran the
suite. It never builds anything: if an extension is missing, the affected rows
say `not built` instead of failing the run.

    python3 scripts/bench_rust_paths.py
    python3 scripts/bench_rust_paths.py --runs 9 --json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable

# The repository root is a host plugin, not an importable top-level module:
# load it by path under the package name the tests use, so `.engine` resolves.
ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "sutra_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)],
)
_plugin = importlib.util.module_from_spec(_spec)
sys.modules["sutra_plugin"] = _plugin
assert _spec.loader is not None
_spec.loader.exec_module(_plugin)

from sutra_plugin import engine, language, parsers  # noqa: E402
from sutra_plugin.core import process_text  # noqa: E402


WORKLOADS: dict[str, str] = {
    "mixed-700-lines": "".join(
        f"{i:04d} | ordinary log row for the benchmark\n" for i in range(700)),
    "prose-300-lines": "".join(
        "Note that this is due to the fact that it is cold.\n" for _ in range(300)),
    "traceback-700-lines": "Traceback (most recent call last):\n"
                 + "".join(f'  File "/app/mod{i}.py", line {i * 7}, in handler\n'
                           f"    result = call({i})\n" for i in range(600))
                 + "ValueError: boom\n",
    "json-document": json.dumps(
        {"items": [{"name": f"item-{i}", "note": "a value that is repeated"} for i in range(40)]},
        ensure_ascii=False),
    "diff": "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b",
}


def _timed(fn: Callable[[], Any], runs: int) -> tuple[list[float], Any]:
    # One warm-up call keeps the first allocation out of the sample.
    result = fn()
    samples: list[float] = []
    for _ in range(runs):
        start = time.perf_counter()
        result = fn()
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples, result


def _row(name: str, samples: list[float]) -> dict[str, Any]:
    return {
        "name": name,
        "p50_ms": round(statistics.median(samples), 3),
        "best_ms": round(min(samples), 3),
    }


def measure(runs: int) -> dict[str, Any]:
    report: dict[str, Any] = {"runs": runs, "workloads": {}, "switches": {}}
    has_parser_extension = getattr(parsers, "_RUST_SCANNER", None) is not None
    has_patch_extension = getattr(engine, "_RUST_PATCH", None) is not None
    has_language_extension = getattr(language, "_RUST_LANGUAGE", None) is not None
    report["extensions"] = {
        "parser_scanner": has_parser_extension,
        "patch_detector": has_patch_extension,
        "language": has_language_extension,
    }

    for label, text in WORKLOADS.items():
        rows = []
        samples, _ = _timed(lambda text=text: engine.compress(text), runs)
        rows.append(_row("engine.compress", samples))
        samples, _ = _timed(lambda text=text: process_text(text), runs)
        rows.append(_row("core.process_text", samples))
        report["workloads"][label] = {
            "bytes": len(text.encode("utf-8")),
            "rows": rows,
        }

    # The three switches exist to A/B the implementations; flip them for the
    # same payload so the table shows what the native path is worth.
    payload = WORKLOADS["mixed-700-lines"]
    rust_off = {"SUTRA_RUST_FIND": "0", "SUTRA_RUST_PATCH": "0", "SUTRA_RUST_LANGUAGE": "0"}
    previous = {key: os.environ.get(key) for key in rust_off}
    try:
        samples, _ = _timed(lambda: process_text(payload), runs)
        report["switches"]["all_native"] = _row("core.process_text", samples)
        os.environ.update(rust_off)
        samples, _ = _timed(lambda: process_text(payload), runs)
        report["switches"]["all_python"] = _row("core.process_text", samples)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    return report


def render(report: dict[str, Any]) -> str:
    lines: list[str] = []
    missing = [name for name, built in report["extensions"].items() if not built]
    if missing:
        lines.append(f"_Not built on this machine: {', '.join(missing)}._")
        lines.append("")
    for label, data in report["workloads"].items():
        lines.append(f"### {label} ({data['bytes']:,} B)")
        lines.append("")
        lines.append("| call | p50 ms | best ms |")
        lines.append("|---|---|---|")
        for row in data["rows"]:
            lines.append(f"| `{row['name']}` | {row['p50_ms']} | {row['best_ms']} |")
        lines.append("")
    native = report["switches"].get("all_native")
    python = report["switches"].get("all_python")
    if native and python:
        ratio = python["p50_ms"] / native["p50_ms"] if native["p50_ms"] else 0.0
        lines.append("### Switches, mixed-700-lines")
        lines.append("")
        lines.append("| configuration | p50 ms |")
        lines.append("|---|---|")
        lines.append(f"| all native | {native['p50_ms']} |")
        lines.append(f"| `SUTRA_RUST_*=0` | {python['p50_ms']} |")
        lines.append(f"| speed-up | {ratio:.2f}x |")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=7, help="samples per call (default 7)")
    parser.add_argument("--json", action="store_true", help="print the raw report as JSON")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    report = measure(args.runs)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
