#!/usr/bin/env python3
"""Generate the large-payload performance corpus under ``benchmarks/large/``.

The corpus exists because the effectiveness suite's fixtures are almost all
under the 24,576-byte eligibility line, so the native path and the latency
benchmark have almost nothing real to measure. These payloads are deliberately
*large* (60-400 KB each) and span the shapes the three process-result paths
actually see:

- a compiler/build log with warnings and repeats                    (plain text)
- a multi-thousand-line real git diff                               (declined: looks_like_patch)
- a pytest failure with one traceback in the middle                 (plain/traceback)
- a plain text log with heavy repetition                            (dedupe shape)
- a large single-field JSON document                                (native answers)
- a large multi-field JSON document                                 (native declines)
- a large source listing                                            (plain text)
- mixed ANSI-coloured output                                        (plain text)

Everything here is synthetic: generated in-process with a fixed seed, no real
user data, no network. Run this script twice and `git status` stays clean --
the bytes are deterministic.

Each ``*.txt`` ships next to a ``*.sidecar.json`` in the existing style
(``benchmarks/fixtures/**/*.sidecar.json``). Sidecars say they are synthetic
and how they were generated.

These live under ``benchmarks/large/`` (not ``benchmarks/fixtures/``) so the
effectiveness suite and its ``--check`` are untouched.
"""

from __future__ import annotations

import difflib
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
LARGE = ROOT / "benchmarks" / "large"
RNG = random.Random(20261214)  # fixed seed -> byte-identical regeneration

MIN_BYTES = 60 * 1024
MAX_BYTES = 400 * 1024

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def pad_to(text: str, target_bytes: int, pad_line: str) -> str:
    """Pad ``text`` with ``pad_line`` until it is at least ``target_bytes``."""
    data = text.encode("utf-8")
    while len(data) < target_bytes:
        text += pad_line + "\n"
        data = text.encode("utf-8")
    return text


def write_pair(name: str, text: str, sidecar: dict) -> None:
    """Write ``name.txt`` and ``name.sidecar.json`` deterministically."""
    txt_path = LARGE / f"{name}.txt"
    side_path = LARGE / f"{name}.sidecar.json"
    txt_path.write_text(text, encoding="utf-8")
    side_path.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")


def sidecar(name: str, description: str, evidence: list[str], notes: str) -> dict:
    return {
        "fixture": f"large/{name}.txt",
        "provenance": "synthetic",
        "source_tool": "benchmarks/large/generate.py",
        "source_command": "python3 benchmarks/large/generate.py",
        "description": description,
        "category": f"large/{name}",
        "expected_evidence": evidence,
        "critical_evidence": evidence[:1],
        "toolchain_available": False,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 1. Compiler / build log with warnings and repeats
# ---------------------------------------------------------------------------

def build_compiler_log() -> str:
    warnings = [
        "cc1: warning: 'struct Point' declared inside parameter list",
        "cc1: warning: its scope is only this definition or declaration",
        "cc1: warning: unused parameter 'fd' [-Wunused-parameter]",
        "cc1: warning: comparison between signed and unsigned integer",
        "ld: warning: object file built for newer macOS version than being linked",
    ]
    lines = [
        "make: Entering directory '/tmp/build/tooltrim-0.6.3'",
        "gcc -O2 -Wall -Wextra -Iinclude -Isrc -c src/main.c -o build/main.o",
        "gcc -O2 -Wall -Wextra -Iinclude -Isrc -c src/engine.c -o build/engine.o",
        "",
    ]
    for unit in range(120):
        lines.append(f"gcc -O2 -Wall -Wextra -Iinclude -Isrc -c src/module_{unit:03d}.c -o build/module_{unit:03d}.o")
        for w in warnings:
            lines.append(f"src/module_{unit:03d}.c:42: {w}")
        lines.append(f"src/module_{unit:03d}.c:127: note: each warning above repeats for every compilation unit")
        if unit % 7 == 0:
            lines.append("")
            lines.append("cc1: note: this block repeats to simulate a noisy, warning-heavy build log")
    lines.append("gcc -shared -o build/libtooltrim.so build/*.o")
    lines.append("make: Leaving directory '/tmp/build/tooltrim-0.6.3'")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 2. Multi-thousand-line real git diff (unified diff, hunks and all)
# ---------------------------------------------------------------------------

def build_git_diff() -> str:
    """Produce a real unified diff between two generated file trees."""
    old_files = {}
    new_files = {}
    for i in range(40):
        old_lines = [f"// module {i}\n"]
        for j in range(60):
            old_lines.append(f"    int field_{j} = {j * (i + 1)};\n")
        old_lines.append("}\n")
        old_files[f"src/module_{i:03d}.c"] = "".join(old_lines)

        new_lines = [f"// module {i} (revised)\n"]
        for j in range(60):
            val = j * (i + 1)
            if j % 3 == 0:
                new_lines.append(f"    int field_{j} = {val + 1};  // adjusted\n")
            else:
                new_lines.append(f"    int field_{j} = {val};\n")
        new_lines.append("}\n")
        new_files[f"src/module_{i:03d}.c"] = "".join(new_lines)

    diff_parts = []
    for name in sorted(old_files):
        old_text = old_files[name]
        new_text = new_files[name]
        if old_text == new_text:
            continue
        diff = list(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{name}",
                tofile=f"b/{name}",
            )
        )
        diff_parts.append("".join(diff))

    header = (
        "diff --git a/src b/src\n"
        "index 1111111..2222222 100644\n"
        "--- a/src\n"
        "+++ b/src\n"
        "Large synthetic refactor: 40 modules, ~2400 hunks, real unified diff.\n"
        "\n"
    )
    return header + "\n".join(diff_parts) + "\n"


# ---------------------------------------------------------------------------
# 3. pytest / unittest failure output with one traceback in the middle
# ---------------------------------------------------------------------------

def build_pytest_failure() -> str:
    head = [
        "======================================================================",
        "FAIL: tests/test_feature_flags.py::test_rollout_gradual (pytest 8.3.1)",
        "----------------------------------------------------------------------",
        "Traceback (most recent call last):",
        "  File \"/tmp/tests/test_feature_flags.py\", line 112, in test_rollout_gradual",
        "    assert client.is_enabled('beta-dashboard') is True",
        "AssertionError: False is not True",
        "",
        "During handling of the above exception, another exception occurred:",
        "",
        "----------------------------------------------------------------------",
        "Traceback (most recent call last):",
        "  File \"/tmp/tests/test_feature_flags.py\", line 118, in test_rollout_gradual",
        "    raise FeatureFlagError(\"beta-dashboard unexpectedly off\")",
        "  File \"/tmp/src/feature_flags.py\", line 44, in rollout",
        "    if context.user_id not in eligible:",
        "  File \"/tmp/src/feature_flags.py\", line 89, in eligible",
        "    return self.store.get(key)",
        "feature_flags.FeatureFlagError: beta-dashboard unexpectedly off",
        "======================================================================",
        "",
    ]
    body = []
    for case in range(90):
        body.append(f"test_feature_flags.py::test_case_{case:03d} PASSED")
    # one traceback in the middle
    body.append("")
    body.extend(head)
    body.append("")
    for case in range(91, 200):
        body.append(f"test_feature_flags.py::test_case_{case:03d} PASSED")
    body.append("")
    body.append("Ran 200 tests in 12.345s")
    body.append("")
    body.append("FAILED (failures=1)")
    return "\n".join(body) + "\n"


# ---------------------------------------------------------------------------
# 4. Plain text log with heavy repetition (the dedupe shape)
# ---------------------------------------------------------------------------

def build_repetition_log() -> str:
    lines = [
        "2026-12-14T17:44:01Z INFO  [worker-01] job started",
        "2026-12-14T17:44:01Z INFO  [worker-01] loading config from /etc/tooltrim/config.yaml",
        "2026-12-14T17:44:02Z INFO  [worker-01] config loaded: 384 entries",
        "",
    ]
    # Heavy repetition: the same request line thousands of times -> dedupe shape.
    for i in range(4000):
        lines.append(
            "2026-12-14T17:44:02Z INFO  [worker-01] "
            f"GET /api/v1/items?limit=50&offset={i*50} HTTP/1.1 200 1240ms"
        )
        if i % 500 == 0:
            lines.append("2026-12-14T17:44:02Z WARN  [worker-01] upstream latency spike, retrying in 200ms")
    lines.append("2026-12-14T17:45:10Z INFO  [worker-01] job finished: 4000 requests served")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 5. Large single-field JSON document (native answers)
# ---------------------------------------------------------------------------

def build_single_field_json() -> str:
    # One big string field, object root, no floats, over the eligibility line.
    # Native's JSON planner models exactly one qualifying field and answers.
    blob = "".join(
        f"log line {i}: request processed, trace id {RNG.randint(0, 10**9)}, "
        "payload ok\n"
        for i in range(3000)
    )
    doc = {"content": blob}
    return json.dumps(doc, indent=2) + "\n"


# ---------------------------------------------------------------------------
# 6. Large multi-field JSON document (native declines)
# ---------------------------------------------------------------------------

def build_multi_field_json() -> str:
    # Many top-level fields -> native declines (shares budget between fields;
    # that shape stays on the Python seam). Object root, no floats.
    fields = {}
    for i in range(60):
        fields[f"field_{i:03d}"] = {
            "id": f"id-{i:05d}",
            "status": "ok",
            "data": "x" * 1200,
            "count": i,
        }
    doc = {"root": fields, "summary": {"total": 60, "generated": True}}
    return json.dumps(doc, indent=2) + "\n"


# ---------------------------------------------------------------------------
# 7. Large source listing
# ---------------------------------------------------------------------------

def build_source_listing() -> str:
    lines = ["// tooltrim source listing (synthetic)\n"]
    for i in range(80):
        lines.append(f"/* file: src/component_{i:03d}.rs */")
        lines.append(f"pub struct Component{i:03d} {{")
        for j in range(25):
            lines.append(f"    field_{j:03d}: u32 = {j * (i + 1)},")
        lines.append("}")
        lines.append("")
        lines.append(f"impl Component{i:03d} {{")
        lines.append(f"    pub fn process_{i:03d}(&self, input: &str) -> Result<String, Error> {{")
        lines.append("        let trimmed = input.trim();")
        lines.append("        if trimmed.is_empty() {")
        lines.append("            return Err(Error::EmptyInput);")
        lines.append("        }")
        lines.append("        Ok(trimmed.to_string())")
        lines.append("    }")
        lines.append("}")
        lines.append("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 8. Mixed ANSI-coloured output
# ---------------------------------------------------------------------------

def build_ansi_output() -> str:
    RED = "\x1b[31m"
    GREEN = "\x1b[32m"
    YELLOW = "\x1b[33m"
    BOLD = "\x1b[1m"
    RESET = "\x1b[0m"
    lines = []
    for i in range(1500):
        color = [RED, GREEN, YELLOW][i % 3]
        lines.append(
            f"{BOLD}{color}[{i:04d}] test_module::test_case_{i} "
            f"{'PASS' if i % 4 else 'FAIL'}{RESET} "
            f"(elapsed {RNG.randint(1, 999)}ms)"
        )
    lines.append(f"\n{BOLD}Summary: 1125 passed, 375 failed{RESET}\n")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

FIXTURES = [
    (
        "compiler_build_log",
        build_compiler_log,
        "Compiler/build log with warnings and repeated lines (120 modules, "
        "5 warnings each). Plain text over the eligibility line.",
        ["make: Entering", "cc1: warning", "unused parameter", "module_"],
        "Synthetic build log. Repeated warning lines simulate a noisy "
        "compiler output; no real project or user data.",
    ),
    (
        "git_diff_large",
        build_git_diff,
        "Real unified diff between two generated file trees: 40 modules, "
        "multi-thousand-line diff with diff --git headers and @@ hunks.",
        ["diff --git", "@@ -", "-    int field_", "+    int field_"],
        "Synthetic git diff produced with difflib.unified_diff between two "
        "generated source trees. Looks like a patch to every path; native "
        "declines it (looks_like_patch), the Python seam answers.",
    ),
    (
        "pytest_failure",
        build_pytest_failure,
        "Pytest failure output (200 tests) with one traceback in the middle "
        "and a second chained traceback.",
        ["FAIL:", "Traceback", "AssertionError", "FeatureFlagError"],
        "Synthetic pytest output. One traceback sits in the middle of a "
        "passing suite; no real test run or user data.",
    ),
    (
        "repetition_log",
        build_repetition_log,
        "Plain text log with heavy repetition: 4000 near-identical request "
        "lines plus periodic warnings (the dedupe shape).",
        ["GET /api/v1/items", "200", "upstream latency spike", "job finished"],
        "Synthetic access log. Repeated lines exercise the dedupe path; "
        "no real requests or user data.",
    ),
    (
        "single_field_json",
        build_single_field_json,
        "Large single-field JSON document (object root, one content field, "
        "no floats). Native's JSON planner models exactly one qualifying "
        "field and answers.",
        ['"content"', "log line", "trace id"],
        "Synthetic JSON. Single large string field; native answers because "
        "the JSON planner models exactly one qualifying field.",
    ),
    (
        "multi_field_json",
        build_multi_field_json,
        "Large multi-field JSON document (60 top-level fields). Native "
        "declines: Python shares the per-field budget between fields, that "
        "shape stays on the seam.",
        ['"field_', '"status": "ok"', '"data"'],
        "Synthetic JSON. Multiple top-level fields; native declines because "
        "Python splits the budget between fields.",
    ),
    (
        "source_listing",
        build_source_listing,
        "Large source listing: 80 generated components with structs and "
        "impl blocks. Plain text over the eligibility line.",
        ["pub struct Component", "impl Component", "pub fn process"],
        "Synthetic source listing. No real repository or user data.",
    ),
    (
        "ansi_coloured_output",
        build_ansi_output,
        "Mixed ANSI-coloured test output (red/green/yellow pass/fail lines).",
        ["PASS", "FAIL", "Summary:", "\x1b[31m"],
        "Synthetic coloured terminal output. ANSI escapes are real content, "
        "no real test run or user data.",
    ),
]


def main() -> int:
    LARGE.mkdir(parents=True, exist_ok=True)
    for name, builder, description, evidence, notes in FIXTURES:
        text = builder()
        n_bytes = len(text.encode("utf-8"))
        if not (MIN_BYTES <= n_bytes <= MAX_BYTES):
            # Bring into range deterministically by padding or trimming.
            if n_bytes < MIN_BYTES:
                text = pad_to(text, MIN_BYTES, f"// padding line for {name}\n")
            else:
                data = text.encode("utf-8")
                text = data[:MAX_BYTES].decode("utf-8", errors="replace")
                if not text.endswith("\n"):
                    text = text.rsplit("\n", 1)[0] + "\n"
            n_bytes = len(text.encode("utf-8"))
        write_pair(
            name,
            text,
            sidecar(name, description, evidence,
                    f"{notes} Size {n_bytes:,} bytes "
                    f"({n_bytes/1024:.1f} KB)."),
        )
        print(f"{name:26s} {n_bytes:>7,} bytes ({n_bytes/1024:5.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
