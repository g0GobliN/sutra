#!/usr/bin/env python3
"""Measure the Rust paths against the Python implementations they replace.

The numbers in `docs/architecture/rust-engine.md` come from this script. It prints one
markdown table per workload and, with `--json`, the raw timings, so a release
can record what the native paths actually cost on the machine that ran the
suite. It never builds anything: if an extension is missing, the affected rows
say so instead of failing the run.

Each configuration runs in its own interpreter. The switches are read by the
plugin while it loads in some paths, so flipping `os.environ` in a running
process would measure the same code twice and report a meaningless ratio.

    python3 scripts/bench_rust_paths.py
    python3 scripts/bench_rust_paths.py --runs 9 --json

``--emit`` prints one configuration's report; ``--json`` prints
``{"configurations": ["native", "python"], "native": …, "python": …}`` so the
two configurations stay distinguishable when piped to a file.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
SWITCHES = ("SUTRA_RUST_FIND", "SUTRA_RUST_PATCH", "SUTRA_RUST_LANGUAGE",
            "SUTRA_RUST_ELIDE")


def _load_plugin():
    """Load the repository as the host loads it: by path, under its plugin name."""
    if "sutra_plugin" in sys.modules:
        raise RuntimeError("sutra_plugin was already imported by something else")
    spec = importlib.util.spec_from_file_location(
        "sutra_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)],
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the plugin from {ROOT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["sutra_plugin"] = module
    spec.loader.exec_module(module)
    return module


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
        {"items": [{"name": f"item-{i}", "note": "a value that is repeated"}
                   for i in range(40)]}, ensure_ascii=False),
    "diff": "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b",
}


def _timed(fn: Callable[[], Any], runs: int) -> tuple[list[float], Any]:
    """Time `runs` calls; one discarded warm-up keeps setup out of a multi-sample run."""
    if runs > 1:
        fn()  # warm-up: excluded, so the first allocation never lands in a sample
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


def _expected_switch(mode: str, name: str) -> str:
    """The value a mode forces for one switch."""
    if mode == "native":
        return "1"
    if mode == "python":
        return "0"
    raise ValueError(f"unknown mode {mode!r}; expected 'native' or 'python'")


def measure(runs: int, mode: str) -> dict[str, Any]:
    if mode not in ("native", "python"):
        raise ValueError(f"unknown mode {mode!r}; expected 'native' or 'python'")
    for name in SWITCHES:
        expected = _expected_switch(mode, name)
        actual = os.environ.get(name)
        if actual != expected:
            raise RuntimeError(
                f"{name}={actual!r} in a {mode!r} run, expected {expected!r}; the "
                "child environment was not set before the plugin loaded")
    _load_plugin()
    engine = importlib.import_module("sutra_plugin.engine")
    language = importlib.import_module("sutra_plugin.language")
    parsers = importlib.import_module("sutra_plugin.parsers")
    core = importlib.import_module("sutra_plugin.core")
    process_text = core.process_text

    scanner = getattr(parsers, "_RUST_SCANNER", None)
    report: dict[str, Any] = {
        "runs": runs,
        "mode": mode,
        "switches": {name: os.environ.get(name) for name in SWITCHES},
        "extensions": {
            "parser_scanner": scanner is not None,
            "patch_detector": getattr(engine, "_RUST_PATCH", None) is not None,
            "language": getattr(language, "_RUST_LANGUAGE", None) is not None,
        },
        "workloads": {},
    }
    for label, text in WORKLOADS.items():
        rows: list[dict[str, Any]] = []
        samples, _ = _timed(lambda text=text: engine.compress(text), runs)
        rows.append(_row("engine.compress", samples))
        samples, _ = _timed(lambda text=text: process_text(text), runs)
        rows.append(_row("core.process_text", samples))
        samples, _ = _timed(lambda text=text: language.compress_text(text), runs)
        rows.append(_row("language.compress_text", samples))
        if scanner is not None:
            samples, _ = _timed(lambda text=text: scanner.find(text), runs)
            rows.append(_row("parsers_rs.find", samples))
        else:
            rows.append({"name": "parsers_rs.find", "p50_ms": None, "best_ms": None})
        report["workloads"][label] = {
            "bytes": len(text.encode("utf-8")),
            "rows": rows,
        }
    return report


def _run_configuration(runs: int, mode: str) -> dict[str, Any]:
    env = dict(os.environ)
    for name in SWITCHES:
        env[name] = "1" if mode == "native" else "0"
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--json", "--runs", str(runs),
         "--emit", mode],
        capture_output=True, text=True, env=env, timeout=900,
    )
    if result.returncode != 0:
        raise SystemExit(f"{mode} run failed:\n{result.stderr}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        # Imports may print; keep the outermost JSON object and drop the framing.
        start, end = result.stdout.find("{"), result.stdout.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(result.stdout[start:end + 1])
            except json.JSONDecodeError as exc:
                raise SystemExit(
                    f"{mode} run did not return JSON: {exc}\n{result.stdout[-400:]}") from exc
        raise SystemExit(f"{mode} run did not return JSON:\n{result.stdout[-400:]}") from None


def render(native: dict[str, Any], python: dict[str, Any]) -> str:
    lines: list[str] = []
    missing = [name for name, built in native["extensions"].items() if not built]
    if missing:
        lines.append(f"_Not built on this machine: {', '.join(missing)}._")
        lines.append("")
    for label, data in native["workloads"].items():
        lines.append(f"### {label} ({data['bytes']:,} B)")
        lines.append("")
        lines.append("| call | p50 ms | best ms |")
        lines.append("|---|---|---|")
        for row in data["rows"]:
            if row["p50_ms"] is None:
                lines.append(f"| `{row['name']}` | not built | not built |")
            else:
                lines.append(f"| `{row['name']}` | {row['p50_ms']} | {row['best_ms']} |")
        lines.append("")
    payload = "mixed-700-lines"
    try:
        native_ms = next(row["p50_ms"] for row in native["workloads"][payload]["rows"]
                         if row["name"] == "core.process_text")
        python_ms = next(row["p50_ms"] for row in python["workloads"][payload]["rows"]
                         if row["name"] == "core.process_text")
    except (KeyError, StopIteration):
        return "\n".join(lines)
    if native_ms:
        ratio = python_ms / native_ms
        lines.append(f"### Switches, {payload}")
        lines.append("")
        lines.append("| configuration | `core.process_text` p50 ms |")
        lines.append("|---|---|")
        lines.append(f"| all native (`SUTRA_RUST_*=1`) | {native_ms} |")
        lines.append(f"| all Python (`SUTRA_RUST_*=0`) | {python_ms} |")
        lines.append("")
        lines.append(f"`core.process_text` speed-up: **{ratio:.2f}x** (Python p50 / "
                     "native p50; below 1.0 means the native path is slower).")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=7, help="samples per call (default 7)")
    parser.add_argument("--json", action="store_true", help="print the raw report as JSON")
    parser.add_argument("--emit", choices=("native", "python"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.emit is not None:
        print(json.dumps(measure(args.runs, args.emit), indent=2))
        return 0
    native = _run_configuration(args.runs, "native")
    python = _run_configuration(args.runs, "python")
    if args.json:
        print(json.dumps({"configurations": ["native", "python"],
                          "native": native, "python": python}, indent=2))
    else:
        print(render(native, python))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
