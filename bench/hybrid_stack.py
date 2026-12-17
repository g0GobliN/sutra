#!/usr/bin/env python3
"""Measure SUTRA's request-wide hybrid optimizer end to end, offline.

Builds one representative provider request (verbose instructions, a tool
catalog with nested schema descriptions, older assistant history including
short/medium replies, old tool results beyond the request-stage cap, memory
and a protected task), runs every mode through ``hybrid.optimize_request`` with a fresh store,
and reports bytes, ``o200k_base`` tokens, relative weighted cost, applied
layers, recovery verification and unchanged-field checks. Deterministic and
offline: no provider call or billing claim.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODES = ("off", "balanced", "aggressive", "beast")


def _load():
    spec = importlib.util.spec_from_file_location(
        "sutra_bench_pkg", ROOT / "__init__.py",
        submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["sutra_bench_pkg"] = module
    spec.loader.exec_module(module)
    return {name: importlib.import_module(f"sutra_bench_pkg.{name}")
            for name in ("config", "hybrid", "prompt", "store", "recovery")}


def _verbose(tag: str, count: int, verbs=("inspect", "verify", "update", "review",
                                          "measure", "document", "compare",
                                          "validate", "render", "check")) -> str:
    return "\n".join(
        f"Note that you should {verbs[i % len(verbs)]} {tag}_{i} in order to "
        f"confirm behavior at this point in time without guessing."
        for i in range(count))


def build_request() -> dict:
    assistant_old = _verbose("history", 180)
    assistant_fenced = ("Note that this snippet is exact in order to preserve it.\n"
                        "```\n" + "result = compute(41)\n" * 220 + "```")
    assistant_short = _verbose("shortnote", 4)
    assistant_medium = _verbose("brief", 14)
    tool_old = ('[sutra: partial · 120 bytes elided · id="old0001"]\n'
                + "line of output that the model has already read\n" * 650)
    messages = [
        {"role": "assistant", "content": assistant_old},
        {"role": "assistant", "content": assistant_fenced},
        {"role": "user", "content": "Fix /etc/hosts; never drop the command https://example.com/x and keep 3 retries."},
        {"role": "tool", "tool_call_id": "c1", "content": tool_old},
        {"role": "assistant", "content": assistant_short},
        {"role": "assistant", "content": assistant_medium},
    ]
    for i in range(10):
        messages.append({
            "role": "tool", "tool_call_id": f"e{i}",
            "content": (f"older tool result {i}\n"
                        + "line of output that the model has already read\n" * 40)})
    for i in range(4):
        messages.append({
            "role": "tool", "tool_call_id": f"s{i}",
            "content": (f"short tool result {i}\n"
                        + "line of output that the model has already read\n" * 30)})
    for i in range(6):
        messages.append({"role": "assistant", "content": f"step {i}"})
        messages.append({"role": "user", "content": f"continue {i}"})
    return {
        "model": "benchmark",
        "system": _verbose("instruction", 120),
        "tools": [{"type": "function", "function": {
            "name": "read_file",
            "description": (
                "Note that this tool reads one file in order to inspect its contents. "
                "It is worth noting that the path must be exact and never guessed. "
                "Please return the parsed structure in a compact form for review. "
                "Simply put, keep the schema stable for callers."),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "enum": ["/etc/hosts"],
                        "description": (
                            "Note that this path identifies one file in order to "
                            "inspect its contents exactly without guessing."),
                    },
                    "limit": {
                        "type": "integer",
                        "default": 200,
                        "description": (
                            "It is worth noting that the limit bounds the number of "
                            "lines simply put in order to avoid excessive output."),
                    },
                    "options": {
                        "type": "object",
                        "properties": {
                            "follow": {
                                "type": "boolean",
                                "default": False,
                                "description": (
                                    "Note that this option decides in order to "
                                    "continue reading at this point in time without guessing."),
                            },
                        },
                        "required": ["follow"],
                        "description": (
                            "Simply put, these options tune one read operation in "
                            "order to keep behavior stable for callers."),
                    },
                    "filters": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "pattern": {
                                    "type": "string",
                                    "description": (
                                        "Note that this pattern selects matching "
                                        "lines in order to reduce noise for review."),
                                },
                            },
                        },
                    },
                },
                "required": ["path", "limit"],
                "additionalProperties": False,
            },
        }}],
        "messages": messages,
        "memory": [_verbose("memory", 2, verbs=("remember",)) + f" entry {i}"
                   for i in range(12)],
    }


def _schema_structure(value):
    """Schema shape with every string description replaced by a sentinel."""
    if isinstance(value, dict):
        return {key: ("<description>"
                      if key == "description" and isinstance(item, str)
                      else _schema_structure(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [_schema_structure(item) for item in value]
    return value


def _changed_descriptions(before, after, prefix=""):
    """Paths of description strings that changed between two schemas."""
    changed = []
    if isinstance(before, dict) and isinstance(after, dict):
        for key in before:
            if key not in after:
                continue
            if key == "description" and isinstance(before[key], str) \
                    and isinstance(after[key], str):
                if before[key] != after[key]:
                    changed.append(f"{prefix}.{key}")
            else:
                changed.extend(_changed_descriptions(
                    before[key], after[key], f"{prefix}.{key}"))
    elif isinstance(before, list) and isinstance(after, list):
        for index, (left, right) in enumerate(zip(before, after)):
            changed.extend(_changed_descriptions(
                left, right, f"{prefix}[{index}]"))
    return changed


def _tokens(text: str):
    try:
        import tiktoken
        enc = tiktoken.get_encoding("o200k_base")
        return len(enc.encode(text)), "o200k_base"
    except Exception:
        return None, "unavailable"


def _cfg(config, mode, directory):
    import dataclasses
    base = config.resolve()
    return dataclasses.replace(
        base, enabled=True, mode=mode, mode_source="explicit",
        prompt_enabled=(mode != "off"), prompt_keep_last=4,
        prompt_min_message_bytes=64, prompt_min_request_bytes=0,
        prompt_min_saving_percent=0, prompt_store_host=True,
        store_dir=str(directory), store_enabled=True, reuse=False)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    mods = _load()
    config, hybrid, prompt, store_mod, recovery = (
        mods["config"], mods["hybrid"], mods["prompt"], mods["store"], mods["recovery"])
    request = build_request()
    before_text = json.dumps(request, ensure_ascii=False, sort_keys=True)
    baseline_bytes = len(before_text.encode("utf-8"))
    rows = []
    estimator = "unavailable"
    for mode in MODES:
        with tempfile.TemporaryDirectory(prefix="sutra-hybrid-bench-") as tmp:
            handle = store_mod.Store(store_mod.StoreConfig(directory=tmp))
            retain = prompt.host_retainer(store=handle, session_id=f"bench-{mode}")
            cfg = _cfg(config, mode, pathlib.Path(tmp))
            decision = hybrid.optimize_request(
                request, cfg=cfg, retain=retain, min_saving_percent=0)
            output = decision.request if decision.changed else request
            out_text = json.dumps(output, ensure_ascii=False, sort_keys=True)
            after_bytes = len(out_text.encode("utf-8"))
            before_tokens, estimator = _tokens(before_text)
            after_tokens, _ = _tokens(out_text)
            import re
            ids = sorted(set(re.findall(r'id=\\"?(su_[0-9a-f]{32})\\"?', out_text)))
            recovered = 0
            for rid in ids:
                entry = handle.get(rid)
                if entry.status == "ok":
                    recovery.restore({"id": rid, "mode": "full"}, store=handle,
                                     session_id=f"bench-{mode}")
                    recovered += 1
            applied = [{"layer": r.get("layer"), "saved_bytes": r.get("saved_bytes", 0),
                        "saved_tokens": r.get("saved_tokens", 0),
                        "net_weighted_cost": r.get("net_weighted_cost", 0)}
                       for r in decision.layers if r.get("applied")]
            rows.append({
                "mode": mode,
                "changed": decision.changed,
                "bytes_before": baseline_bytes,
                "bytes_after": after_bytes,
                "percent_saved": round(
                    100.0 * (1 - after_bytes / max(1, baseline_bytes)), 3),
                "tokens_before": before_tokens,
                "tokens_after": after_tokens,
                "token_percent_saved": (round(100.0 * (1 - after_tokens / before_tokens), 3)
                                        if before_tokens and after_tokens is not None else None),
                "weighted_before": decision.weighted_before,
                "weighted_after": decision.weighted_after,
                "applied_layers": applied,
                "marker_ids": len(ids),
                "recovered": recovered,
                "user_task_unchanged": (
                    not decision.changed
                    or output["messages"][2] == request["messages"][2]),
                "tool_schema_structure_unchanged": (
                    not decision.changed
                    or _schema_structure(output["tools"][0]["function"]["parameters"])
                    == _schema_structure(request["tools"][0]["function"]["parameters"])),
                "nested_descriptions_compacted": (
                    0 if not decision.changed else len(_changed_descriptions(
                        request["tools"][0]["function"]["parameters"],
                        output["tools"][0]["function"]["parameters"]))),
                "fenced_code_intact": (
                    not decision.changed
                    or (output["messages"][1]["content"].count("```") >= 2)),
            })
    report = {
        "method": "deterministic offline request-level measurement; no provider call or billing claim",
        "tokenizer": estimator,
        "request_bytes": baseline_bytes,
        "rows": rows,
    }
    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"request bytes: {baseline_bytes:,}; tokenizer: {estimator}")
        for row in rows:
            print(f"{row['mode']:<11} bytes {row['bytes_before']:,}->{row['bytes_after']:,} "
                  f"({row['percent_saved']:.1f}%) tokens {row['tokens_before']}->{row['tokens_after']} "
                  f"layers={[x['layer'] for x in row['applied_layers']]} recovered={row['recovered']}/{row['marker_ids']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
