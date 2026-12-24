#!/usr/bin/env python3
"""Native latency benchmark: compare the three process-result paths.

Measures, for every fixture over the eligibility line (``SUTRA_MAX_BYTES``,
default 24,576 bytes), the wall-clock cost of processing one tool result:

  1. Python engine in process -- ``sutra.core.process_text``. The timed region
     is the ``process_text`` call only; process start is excluded because the
     engine is already loaded in this process.
  2. napi native -- ``sutra_node.processResult`` via Node. A small Node worker
     stays up for the whole run so Node startup and binding load are excluded;
     the timed region is each ``processResult`` call only.
  3. Subprocess seam -- ``python -m sutra process-result`` as a child process.
     The timed region includes process start (interpreter, import, compression)
     because that is what the OpenClaw / OpenCode / dsh hosts pay per call.

The first call of each path is warmup and is excluded. Reports median and p90
wall-clock per call, the run count, bytes in/out, per payload and aggregated.
A native decline (``processResult`` returns ``None``) is reported as a
decline, never as 0 ms. Prints a table and writes raw JSON.

Two corpora are supported:

* ``--corpus fixtures`` (default) -- ``benchmarks/fixtures/``, the real-tool
  output corpus the effectiveness suite uses. Writes ``proof/T19/...``.
* ``--corpus large`` -- ``benchmarks/large/``, the synthetic 60-400 KB corpus
  from ``benchmarks/large/generate.py``. Writes ``proof/T20/...``.

For the large corpus the report adds, per payload, whether native answered or
declined and the output sizes, plus a summary table with the native answer
rate and the in-process vs subprocess ratio per payload *shape* (not one
aggregate).

No new dependencies: standard library only. The Node binding must already be
built (``./scripts/build_node_binding.sh``).

Reproduce:
    python3 bench/native_latency.py --corpus large
"""

from __future__ import annotations

import argparse
import difflib
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "benchmarks" / "fixtures"
LARGE = ROOT / "benchmarks" / "large"
PROOF_T19 = ROOT / "proof" / "T19"
PROOF_T20 = ROOT / "proof" / "T20"

# Eligibility line: payloads larger than this are compressed; smaller ones are
# kept as-is (no compression work). From config.DEFAULT_MAX_BYTES.
MAX_BYTES = 24_576
HEAD_BYTES = 6_144
TAIL_BYTES = 3_072
TTL_HOURS = 168

NODE_INDEX = ROOT / "rust" / "sutra-node" / "index.js"

# Native-reproducible settings (see pipeline.configuration_is_reproducible).
NATIVE_ARGS_TAIL = [
    "balanced",  # mode
    "off",  # policy_mode
    "off",  # search_mode
    4,  # search_passes
    50,  # search_budget_ms
    "nominal",  # search_overhead
    0,  # json_items
    True,  # reuse
    None,  # max_tokens (native declines when set)
    None,  # store_max_entry_bytes
    None,  # store_max_bytes
    None,  # store_max_entries
]

# One measurement shape per large-corpus payload, used for the per-shape
# in-process vs subprocess ratio table. Fixtures-dir payloads carry no shape.
SHAPE_BY_NAME = {
    "compiler_build_log": "compiler/build log",
    "git_diff_large": "git diff",
    "pytest_failure": "pytest failure",
    "repetition_log": "repetition log",
    "single_field_json": "single-field JSON",
    "multi_field_json": "multi-field JSON",
    "source_listing": "source listing",
    "ansi_coloured_output": "ANSI-coloured output",
}

CORPORA = {
    "fixtures": FIXTURES,
    "large": LARGE,
}

NODE_WORKER = r"""
const m = require(process.argv[2]);
const fs = require("fs");
const input = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const N = parseInt(process.argv[4], 10);
const store = process.argv[5];
const maxBytes = parseInt(process.argv[6], 10);
const headBytes = parseInt(process.argv[7], 10);
const tailBytes = parseInt(process.argv[8], 10);
const ttlHours = parseInt(process.argv[9], 10);
const warmup = parseInt(process.argv[10], 10) || 1;
const results = [];
for (const p of input.payloads) {
  const text = p.text;
  const inBytes = Buffer.byteLength(text, "utf8");
  // Warmup (excluded).
  for (let w = 0; w < warmup; w++) {
    m.processResult(text, maxBytes, headBytes, tailBytes, store, ttlHours,
      p.tool || "bench", p.session || "bench",
      "balanced", "off", "off", 4, 50, "nominal", 0, true,
      null, null, null, null);
  }
  const timesMs = [];
  let declined = false;
  let changed = false;
  let outBytes = null;
  let outText = null;
  let id = null;
  for (let i = 0; i < N; i++) {
    const t0 = process.hrtime.bigint();
    const r = m.processResult(text, maxBytes, headBytes, tailBytes, store, ttlHours,
      p.tool || "bench", p.session || "bench",
      "balanced", "off", "off", 4, 50, "nominal", 0, true,
      null, null, null, null);
    const t1 = process.hrtime.bigint();
    timesMs.push(Number(t1 - t0) / 1e6);
    if (r === null || r === undefined) {
      declined = true;
    } else {
      changed = r.changed === true;
      outText = r.text === null ? null : r.text;
      outBytes = outText === null ? null : Buffer.byteLength(outText, "utf8");
      id = r.id || null;
    }
  }
  results.push({
    name: p.name,
    path: "native",
    inBytes,
    timesMs,
    declined,
    changed,
    outBytes,
    outText,
    id,
    runCount: N,
  });
}
process.stdout.write(JSON.stringify({ results }));
"""


def percentile(sorted_times, pct):
    """Nearest-rank percentile of an already-sorted list (0-100)."""
    if not sorted_times:
        return None
    n = len(sorted_times)
    rank = max(1, math.ceil(pct / 100.0 * n))
    return sorted_times[rank - 1]


def summarize(times_ms):
    if not times_ms:
        return {"run_count": 0, "median_ms": None, "p90_ms": None,
                "min_ms": None, "max_ms": None}
    s = sorted(times_ms)
    return {
        "run_count": len(s),
        "median_ms": round(statistics.median(s), 4),
        "p90_ms": round(percentile(s, 90), 4),
        "min_ms": round(s[0], 4),
        "max_ms": round(s[-1], 4),
    }


def compute_ratio_range(rep_medians):
    """Return (min, max) of subprocess/in-process ratios from per-repetition
    medians.

    Ratios are computed from the per-repetition medians, not from pooled
    samples. Entries where either median is None (e.g. native declined) or
    the in-process median is falsy are skipped.
    """
    ratios = []
    for i in range(len(rep_medians.get("python-in-process", []))):
        p1 = rep_medians["python-in-process"][i]
        p3 = rep_medians["subprocess"][i]
        if p1 and p3:
            ratios.append(p3 / p1)
    if not ratios:
        return None, None
    return min(ratios), max(ratios)


def aggregate_rows(rows):
    """Aggregate timed rows into per-path stats.

    A declined path (native returned None before doing compression work)
    contributes ``run_count == 0`` here; its decline-check samples live in
    ``native_decline_check`` instead, so they are never mistaken for
    compression timings.
    """
    grouped = {"python-in-process": [], "native": [], "subprocess": []}
    for r in rows:
        # A declined path produced no compression results: its samples are
        # decline-check samples, not compression timings, so they belong in
        # native_decline_check, not in the per-path aggregate.
        if r["declined"]:
            continue
        grouped[r["path"]].extend(r["times_ms"])
    return {
        path: summarize(times) for path, times in grouped.items()
    }


def discover_fixtures(directory=FIXTURES, over_line_only=True):
    """Return list of {name, path, text, in_bytes, shape} for *.txt fixtures.

    ``directory`` defaults to the fixtures corpus; pass ``LARGE`` for the
    large corpus. Each payload gets a ``shape`` from SHAPE_BY_NAME when the
    name matches (large corpus), otherwise ``None``.
    """
    out = []
    directory = Path(directory)
    if not directory.is_dir():
        return out
    for txt in sorted(directory.rglob("*.txt")):
        if txt.is_dir():
            continue
        text = txt.read_text(encoding="utf-8", errors="replace")
        in_bytes = len(text.encode("utf-8", "replace"))
        if over_line_only and in_bytes <= MAX_BYTES:
            continue
        out.append({
            "name": str(txt.relative_to(directory)),
            "path": str(txt),
            "text": text,
            "in_bytes": in_bytes,
            "shape": SHAPE_BY_NAME.get(txt.stem),
        })
    return out


# ---------------------------------------------------------------------------
# Path 1: Python engine in process
# ---------------------------------------------------------------------------

def run_path1(payloads, runs, store_dir, warmup=1):
    """Time sutra.core.process_text in this process.

    Timed region: the process_text call only. Process start excluded.
    Reuse disabled so repeated calls measure real compression work.
    Captures the output text for native-parity comparison.
    """
    os.environ["SUTRA_STORE_DIR"] = store_dir
    os.environ["SUTRA_REUSE"] = "0"
    import sutra.core as core  # noqa: E402  (env must be set first)

    per_payload = []
    all_times = []
    all_changed = []
    all_out = []
    for p in payloads:
        times = []
        changed = False
        out_bytes = None
        out_text = None
        # Warmup (excluded).
        for _ in range(warmup):
            core.process_text(p["text"], tool_name="bench",
                              session_id="bench-warmup")
        for i in range(runs):
            t0 = time.perf_counter()
            outcome = core.process_text(
                p["text"], tool_name="bench",
                session_id=f"bench-run-{i}")
            t1 = time.perf_counter()
            times.append((t1 - t0) * 1000.0)
            changed = changed or bool(outcome.changed)
            out_bytes = outcome.compressed_bytes if outcome.compressed_bytes \
                is not None else len(p["text"].encode("utf-8", "replace"))
            out_text = outcome.output
        per_payload.append({
            "name": p["name"],
            "path": "python-in-process",
            "in_bytes": p["in_bytes"],
            "times_ms": times,
            "declined": False,
            "changed": changed,
            "out_bytes": out_bytes,
            "out_text": out_text,
            "run_count": runs,
            "shape": p.get("shape"),
        })
        all_times.extend(times)
        all_changed.append(changed)
        all_out.append(out_bytes)
    return per_payload, all_times, {
        "changed": any(all_changed),
        "out_bytes": all_out,
    }


# ---------------------------------------------------------------------------
# Path 2: napi native (Node worker stays up; startup excluded)
# ---------------------------------------------------------------------------

def run_path2(payloads, runs, store_dir, warmup=1):
    """Time sutra_node.processResult via a persistent Node worker.

    Timed region: each processResult call only. Node startup excluded.
    Captures the output text for native-parity comparison.
    """
    worker = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         dir=str(ROOT / "bench"))
    worker.write(NODE_WORKER)
    worker.close()
    worker_path = worker.name
    try:
        payload_desc = [{
            "name": p["name"],
            "text": p["text"],
            "tool": "bench",
            "session": "bench",
        } for p in payloads]
        input_path = tempfile.NamedTemporaryFile("w", suffix=".json",
                                                 delete=False, dir=str(ROOT / "bench"))
        json.dump({"payloads": payload_desc}, input_path)
        input_path.close()
        input_path_name = input_path.name
        try:
            proc = subprocess.run(
                ["node", str(worker_path), str(NODE_INDEX),
                 input_path_name, str(runs), store_dir,
                 str(MAX_BYTES), str(HEAD_BYTES), str(TAIL_BYTES),
                 str(TTL_HOURS), str(warmup)],
                capture_output=True, text=True, check=True)
            data = json.loads(proc.stdout)
        finally:
            os.unlink(input_path_name)
    finally:
        os.unlink(worker_path)

    per_payload = []
    all_times = []
    all_out = []
    any_declined = False
    any_changed = False
    for r in data["results"]:
        declined = bool(r.get("declined"))
        any_declined = any_declined or declined
        any_changed = any_changed or bool(r.get("changed"))
        per_payload.append({
            "name": r["name"],
            "path": "native",
            "in_bytes": r["inBytes"],
            "times_ms": r["timesMs"],
            "declined": declined,
            "changed": bool(r.get("changed")),
            "out_bytes": r.get("outBytes"),
            "out_text": r.get("outText"),
            "run_count": r["runCount"],
            "shape": SHAPE_BY_NAME.get(Path(r["name"]).stem),
        })
        if not declined:
            all_times.extend(r["timesMs"])
            all_out.append(r.get("outBytes"))
    return per_payload, all_times, {
        "declined": any_declined,
        "changed": any_changed,
        "out_bytes": all_out,
    }


# ---------------------------------------------------------------------------
# Path 3: subprocess seam (python -m sutra process-result, start included)
# ---------------------------------------------------------------------------

def run_path3(payloads, runs, store_dir, python="python3", warmup=1):
    """Time python -m sutra process-result as a child process.

    Timed region: from process spawn to exit -- includes interpreter start,
    package import, and compression. That is the per-call cost hosts pay.
    Captures the output text for native-parity comparison.
    """
    env = dict(os.environ)
    env["SUTRA_STORE_DIR"] = store_dir
    env["SUTRA_REUSE"] = "0"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    per_payload = []
    all_times = []
    all_out = []
    any_changed = False
    for p in payloads:
        payload = {"texts": [p["text"]], "tool_name": "bench",
                   "session_id": "bench"}
        stdin_bytes = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        times = []
        changed = False
        out_bytes = None
        out_text = None
        # Warmup (excluded).
        for _ in range(warmup):
            subprocess.run([python, "-m", "sutra", "process-result"],
                           input=stdin_bytes, capture_output=True, check=True,
                           env=env, cwd=str(ROOT))
        for i in range(runs):
            t0 = time.perf_counter()
            proc = subprocess.run(
                [python, "-m", "sutra", "process-result"],
                input=stdin_bytes, capture_output=True, check=True,
                env=env, cwd=str(ROOT))
            t1 = time.perf_counter()
            times.append((t1 - t0) * 1000.0)
            out = json.loads(proc.stdout.decode("utf-8", "replace"))
            changed = changed or bool(out.get("changed"))
            texts = out.get("texts") or []
            out_text = texts[0] if texts else None
            out_bytes = len(out_text.encode("utf-8", "replace")) \
                if out_text is not None else p["in_bytes"]
        per_payload.append({
            "name": p["name"],
            "path": "subprocess",
            "in_bytes": p["in_bytes"],
            "times_ms": times,
            "declined": False,
            "changed": changed,
            "out_bytes": out_bytes,
            "out_text": out_text,
            "run_count": runs,
            "shape": p.get("shape"),
        })
        all_times.extend(times)
        all_out.append(out_bytes)
    return per_payload, all_times, {
        "changed": any_changed,
        "out_bytes": all_out,
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def build_table(rows):
    lines = []
    n_payload = len({r["name"] for r in rows})
    lines.append(f"(n={n_payload} payloads over the {MAX_BYTES:,}-byte eligibility "
                 f"line; warmup call excluded per path)")
    lines.append(f"{'payload':<46} {'path':<20} {'runs':>5} "
                 f"{'median_ms':>10} {'p90_ms':>10} {'min_ms':>10} {'max_ms':>10} "
                 f"{'inB':>9} {'outB':>9} {'status'}")
    lines.append("-" * 135)
    for row in rows:
        name = row["name"]
        declined = bool(row["declined"])
        if declined:
            # A declined path did no compression work: show 0 timed runs and
            # dashes so the row is never mistaken for a compression timing.
            # Its decline-check cost is reported in a separate table below.
            lines.append(f"{name:<46} {row['path']:<20} {0:>5} "
                         f"{'—':>10} {'—':>10} {'—':>10} {'—':>10} "
                         f"{row['in_bytes']:>9} {'—':>9} decline")
        else:
            s = summarize(row["times_ms"])
            status = "changed" if row["changed"] else "kept"
            lines.append(f"{name:<46} {row['path']:<20} {s['run_count']:>5} "
                         f"{str(s['median_ms']):>10} {str(s['p90_ms']):>10} "
                         f"{str(s['min_ms']):>10} {str(s['max_ms']):>10} "
                         f"{row['in_bytes']:>9} {str(row['out_bytes']):>9} {status}")
    return lines


def build_decline_check_table(rows):
    """Small table: cost of asking native and being told no.

    Only rows whose path declined (native returned None before doing any
    compression work) appear here, with the decline-check timings the binding
    actually took. These are not compression timings.
    """
    declined = [r for r in rows if bool(r["declined"])]
    if not declined:
        return []
    lines = []
    lines.append("")
    lines.append("Cost of asking native and being told no (decline-check, not compression):")
    lines.append(f"{'payload':<46} {'path':<20} {'runs':>5} "
                 f"{'median_ms':>10} {'p90_ms':>10} {'min_ms':>10} {'max_ms':>10}")
    lines.append("-" * 100)
    for r in declined:
        s = summarize(r["times_ms"])
        lines.append(f"{r['name']:<46} {r['path']:<20} {s['run_count']:>5} "
                     f"{str(s['median_ms']):>10} {str(s['p90_ms']):>10} "
                     f"{str(s['min_ms']):>10} {str(s['max_ms']):>10}")
    return lines


def build_shape_ratio_table(rows, rep_medians_by_shape):
    """Per-shape in-process vs subprocess ratio table.

    Each payload belongs to one shape; ratios come from the per-shape
    per-repetition medians, not pooled samples.
    """
    shapes = []
    for r in rows:
        shape = r.get("shape")
        if shape and shape not in shapes:
            shapes.append(shape)
    if not shapes:
        return []
    lines = []
    lines.append("")
    lines.append("In-process vs subprocess ratio per payload shape (median ms):")
    lines.append(f"{'shape':<26} {'payloads':>10} "
                 f"{'in-process':>12} {'subprocess':>13} {'ratio':>9}")
    lines.append("-" * 72)
    for shape in shapes:
        payloads_in_shape = [r for r in rows if r.get("shape") == shape]
        # per-repetition medians for this shape, across its payloads
        ip_medians = rep_medians_by_shape.get(shape, {}).get("python-in-process", [])
        sp_medians = rep_medians_by_shape.get(shape, {}).get("subprocess", [])
        ratios = []
        for i in range(min(len(ip_medians), len(sp_medians))):
            p1 = ip_medians[i]
            p3 = sp_medians[i]
            if p1 and p3:
                ratios.append(p3 / p1)
        ip = round(sum(ip_medians) / len(ip_medians), 1) if ip_medians else None
        sp = round(sum(sp_medians) / len(sp_medians), 1) if sp_medians else None
        if ratios:
            ratio_str = f"{min(ratios):.1f}x - {max(ratios):.1f}x"
        else:
            ratio_str = "n/a"
        ip_str = f"{ip}" if ip is not None else "—"
        sp_str = f"{sp}" if sp is not None else "—"
        lines.append(f"{shape:<26} {len(payloads_in_shape):>10} "
                     f"{ip_str:>12} {sp_str:>13} {ratio_str:>9}")
    return lines


def check_native_parity(rows):
    """Where native answers, its output must match Python's byte-for-byte.

    Returns (ok, defect_report). If any payload where native answered
    differs from Python's output, returns (False, report-with-diff) and the
    caller must stop rather than average over it.
    """
    by_name_path = {(r["name"], r["path"]): r for r in rows}
    names = sorted({r["name"] for r in rows})
    for name in names:
        py = by_name_path.get((name, "python-in-process"))
        nat = by_name_path.get((name, "native"))
        if not py or not nat or nat["declined"]:
            continue  # native declined: nothing to compare
        py_text = py.get("out_text")
        nat_text = nat.get("out_text")
        if py_text != nat_text:
            report = []
            report.append("NATIVE PARITY DEFECT: native output differs from Python")
            report.append(f"payload: {name}")
            report.append(
                f"python out_bytes={py.get('out_bytes')} "
                f"native out_bytes={nat.get('out_bytes')}"
            )
            diff = list(
                difflib.unified_diff(
                    py_text.splitlines(keepends=True) if py_text else [],
                    nat_text.splitlines(keepends=True) if nat_text else [],
                    fromfile="python-in-process",
                    tofile="native",
                    lineterm="",
                )
            )
            report.append("--- unified diff (first 60 lines):")
            report.extend(diff[:60])
            return False, "\n".join(report)
    return True, None


def _apply_resolved_limits() -> None:
    """Use the config's mode-specific head/tail defaults, not stale constants."""
    global MAX_BYTES, HEAD_BYTES, TAIL_BYTES
    try:
        from sutra import config as _config
        resolved = _config.resolve()
        MAX_BYTES = int(resolved.max_bytes)
        HEAD_BYTES = int(resolved.head_bytes)
        TAIL_BYTES = int(resolved.tail_bytes)
    except Exception as exc:
        print(f"native_latency: could not resolve mode limits "
              f"({type(exc).__name__}: {exc}); using defaults", file=sys.stderr)


def main(argv=None):
    _apply_resolved_limits()
    ap = argparse.ArgumentParser(
        description="Benchmark native vs Python vs subprocess process-result "
                    "latency on fixtures over the eligibility line.")
    ap.add_argument("--runs", type=int, default=50,
                    help="timed runs per path per payload (warmup excluded)")
    ap.add_argument("--warmup", type=int, default=1,
                    help="warmup calls per path per payload (excluded)")
    ap.add_argument("--repetitions", type=int, default=3,
                    help="full timing-loop repetitions per path for the ratio range")
    ap.add_argument("--corpus", choices=sorted(CORPORA), default="fixtures",
                    help="corpus to measure: fixtures (default) or large")
    ap.add_argument("--out", default=None,
                    help="JSON output path (default proof/T<n>/native_latency.json)")
    args = ap.parse_args(argv)

    runs = max(1, args.runs)
    repetitions = max(1, args.repetitions)
    corpus = args.corpus
    directory = CORPORA[corpus]
    default_name = "native_latency_large.json" if corpus == "large" \
        else "native_latency.json"
    default_proof = (PROOF_T20 if corpus == "large" else PROOF_T19)

    fixtures = discover_fixtures(directory, over_line_only=True)
    if not fixtures:
        print("No fixtures found over the eligibility line "
              f"({MAX_BYTES} bytes) in {directory}. Nothing to measure.")
        return 0

    rep_medians = {"python-in-process": [], "native": [], "subprocess": []}
    rows = []
    aggregated = {"python-in-process": [], "native": [], "subprocess": []}

    # The napi binding must be loadable before timing. A missing binding
    # is an environment artifact, not a native decline; fail loudly so
    # the two are never confused.
    binding = NODE_INDEX.with_name("sutra_node.node")
    if not binding.is_file():
        raise SystemExit(
            f"napi binding not built at {binding}; "
            "run ./scripts/build_node_binding.sh before timing")

    with tempfile.TemporaryDirectory(prefix="sutra-latency-store-") as store_dir:
        by_key = {}
        for rep in range(repetitions):
            # Path 1: Python in process.
            p1_rows, p1_times, p1_meta = run_path1(fixtures, runs, store_dir,
                                                   warmup=args.warmup)
            for r in p1_rows:
                key = (r["path"], r["name"])
                if key in by_key:
                    by_key[key]["times_ms"].extend(r["times_ms"])
                    by_key[key]["run_count"] += r["run_count"]
                else:
                    by_key[key] = dict(r)
            aggregated["python-in-process"].extend(p1_times)
            rep_medians["python-in-process"].append(
                summarize(p1_times)["median_ms"])

            # Path 2: napi native.
            p2_rows, p2_times, p2_meta = run_path2(fixtures, runs, store_dir,
                                                   warmup=args.warmup)
            for r in p2_rows:
                key = (r["path"], r["name"])
                if key in by_key:
                    by_key[key]["times_ms"].extend(r["times_ms"])
                    by_key[key]["run_count"] += r["run_count"]
                else:
                    by_key[key] = dict(r)
            aggregated["native"].extend(p2_times)
            rep_medians["native"].append(
                summarize(p2_times)["median_ms"] if p2_times else None)

            # Path 3: subprocess.
            p3_rows, p3_times, p3_meta = run_path3(fixtures, runs, store_dir,
                                                   warmup=args.warmup)
            for r in p3_rows:
                key = (r["path"], r["name"])
                if key in by_key:
                    by_key[key]["times_ms"].extend(r["times_ms"])
                    by_key[key]["run_count"] += r["run_count"]
                else:
                    by_key[key] = dict(r)
            aggregated["subprocess"].extend(p3_times)
            rep_medians["subprocess"].append(summarize(p3_times)["median_ms"])

        rows = [by_key[k] for k in sorted(by_key)]
        # A declined path produced no compression results: report 0 timed
        # runs in the row (its decline-check calls live in
        # native_decline_check.run_count, not here).
        for r in rows:
            if r["declined"]:
                r["run_count"] = 0

        # Native-parity check: native output must match Python's wherever
        # native answers. Any difference is a defect, not an average.
        ok, defect = check_native_parity(rows)
        if not ok:
            print(defect)
            return 1

        table = build_table(rows)
        decline_table = build_decline_check_table(rows)
        print("\n".join(table + decline_table))

        # Per-shape ratio table (large corpus). Each shape appears once with
        # one payload; its three path-rows share the same repetition counts,
        # so the aggregate median per path is the per-shape figure.
        if corpus == "large":
            print("")
            print("Per-shape summary (native answer rate and in-process vs subprocess):")
            print(f"{'shape':<26} {'payloads':>9} {'native answered':>15} "
                  f"{'in-process ms':>15} {'subprocess ms':>15} {'ratio':>9}")
            print("-" * 92)
            for shape in sorted(SHAPE_BY_NAME.values()):
                shape_rows = [r for r in rows if r.get("shape") == shape]
                if not shape_rows:
                    continue
                native_rows_sh = [r for r in shape_rows if r["path"] == "native"]
                answered = sum(1 for r in native_rows_sh if not r["declined"])
                total = len(native_rows_sh)
                ip_rows = [r for r in shape_rows if r["path"] == "python-in-process" and not r["declined"]]
                sp_rows = [r for r in shape_rows if r["path"] == "subprocess" and not r["declined"]]
                ip_med = summarize([t for r in ip_rows for t in r["times_ms"]])
                sp_med = summarize([t for r in sp_rows for t in r["times_ms"]])
                ip = ip_med["median_ms"]
                sp = sp_med["median_ms"]
                ratio = f"{(sp / ip):.1f}x" if (ip and sp) else "n/a"
                answered_rate = f"{answered}/{total}"
                ip_str = f"{ip}" if ip is not None else "—"
                sp_str = f"{sp}" if sp is not None else "—"
                print(f"{shape:<26} {len(shape_rows)//3:>9} {answered_rate:>15} "
                      f"{ip_str:>15} {sp_str:>15} {ratio:>9}")

        # Aggregate stats per path (across all repetitions' raw calls).
        print("\nAggregated (all over-line payloads combined):")
        print(f"{'path':<20} {'runs':>6} {'median_ms':>11} {'p90_ms':>11} "
              f"{'min_ms':>11} {'max_ms':>11}")
        for path in ("python-in-process", "native", "subprocess"):
            times = aggregated[path]
            s = summarize(times)
            path_rows = [r for r in rows if r["path"] == path]
            declined = any(r["declined"] for r in path_rows)
            total = len(path_rows)
            answered = total - sum(1 for r in path_rows if r["declined"])
            if path == "native" and total:
                label = f"{answered}/{total} answered"
                if answered == 0:
                    label += "  DECLINED"
            elif declined:
                label = "  DECLINED"
            else:
                label = ""
            print(f"{path:<20} {s['run_count']:>6} "
                  f"{str(s['median_ms']):>11} {str(s['p90_ms']):>11} "
                  f"{str(s['min_ms']):>11} {str(s['max_ms']):>11} {label}")

        # Per-repetition medians and the subprocess/in-process ratio range.
        # Ratios come from per-repetition medians, not pooled samples.
        print("\nPer-repetition medians (ms):")
        ratios = []
        for rep in range(repetitions):
            p1 = rep_medians["python-in-process"][rep]
            p3 = rep_medians["subprocess"][rep]
            n2 = rep_medians["native"][rep]
            ratio = (p3 / p1) if (p1 and p3) else None
            if ratio:
                ratios.append(ratio)
            native_str = f"{n2:.1f}" if n2 is not None else "declined"
            ratio_str = f"ratio {ratio:.1f}x" if ratio else "ratio n/a"
            print(f"  rep {rep+1}: python-in-process {p1:.1f} native "
                  f"{native_str} subprocess {p3:.1f} {ratio_str}")
        ratio_min, ratio_max = compute_ratio_range(rep_medians)
        if ratios:
            print(f"Subprocess/in-process ratio range: {ratio_min:.1f}x - "
                  f"{ratio_max:.1f}x")

        native_rows = [r for r in rows if r["path"] == "native"]
        native_declined = sum(1 for r in native_rows if r["declined"])
        native_total = len(native_rows)
        decline_rate = (native_declined / native_total * 100) if native_total else 0.0
        answer_rate = ((native_total - native_declined) / native_total * 100) \
            if native_total else 0.0
        print(f"\nNative answer rate: {native_total - native_declined}/{native_total} "
              f"payloads ({answer_rate:.0f}%) -- "
              f"{native_declined}/{native_total} declined ({decline_rate:.0f}%). "
              "Declined payloads are reported as decline, not 0 ms.")

        # Aggregate decline-check timings (what the binding took to say no).
        decline_times = []
        for r in rows:
            if r["path"] == "native" and r["declined"]:
                decline_times.extend(r["times_ms"])
        decline_check = summarize(decline_times) if decline_times else None

        aggregated_stats = aggregate_rows(rows)
        result = {
            "corpus": corpus,
            "directory": (
                str(directory.relative_to(ROOT))
                if directory.is_relative_to(ROOT)
                else str(directory)
            ),
            "eligibility_line_bytes": MAX_BYTES,
            "fixtures_over_line": [f["name"] for f in fixtures],
            "fixtures_total": len(discover_fixtures(directory, over_line_only=False)),
            "runs_per_path": runs,
            "repetitions": repetitions,
            "warmup_excluded": True,
            "rep_medians_ms": rep_medians,
            "ratio_min": round(ratio_min, 2) if ratio_min is not None else None,
            "ratio_max": round(ratio_max, 2) if ratio_max is not None else None,
            "timed_region": {
                "python-in-process": "process_text call only; process start excluded",
                "native": "processResult call only; Node/binding startup excluded "
                          "(worker stays up)",
                "subprocess": "full child-process run including interpreter start "
                              "and import",
            },
            "rows": rows,
            "aggregated": aggregated_stats,
            "native_declined": native_declined,
            "native_total": native_total,
            "native_decline_rate_percent": round(decline_rate, 2),
            "native_answer_rate_percent": round(answer_rate, 2),
            "native_decline_check": decline_check,
            "parity_checked": True,
        }
        out_path = Path(args.out) if args.out else default_proof / default_name
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"\nRaw JSON written to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
