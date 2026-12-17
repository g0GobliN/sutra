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
    assistant_fenced = (
        "Note that this snippet is exact in order to preserve it.\n"
        + _verbose("fencecontext", 10)
        + "\n```python\nresult = compute_cached(41)\nprint(result)\n```\n"
        + _verbose("fencetail", 10))
    assistant_cited = (
        _verbose("citedcontext", 50)
        + "\nThe decisive failure is in src/engine/core.py at resolve_cache.\n"
        + _verbose("citedtail", 50))
    assistant_short = _verbose("shortnote", 4)
    assistant_medium = _verbose("brief", 14)
    tool_old = ('[sutra: partial · 120 bytes elided · id="old0001"]\n'
                + "line of output that the model has already read\n" * 650)
    filler = "\n".join(
        f"line {i} of output that the model has already read" for i in range(160))
    tool_cited = (
        '[sutra: partial · 120 bytes elided · id="cited0001"]\n'
        + filler
        + "\nConfiguration key lives in config/runtime.yaml at max_workers.\n"
        + filler)
    previewed_old = (
        "[sutra: request copy · 9,000 bytes were removed from the middle of "
        "this older tool result; call sutra_restore with the id below]\n"
        + _verbose("previewedbody", 80)
        + '\n[sutra: partial · 10 bytes elided · id="prev0001"]')
    single_line_cited = (
        "single-line tool output " + ("x" * 240)
        + " points at src/single/line/module.py inside run_single "
        + ("y" * 240))
    oversized_fence = (
        _verbose("fencehead", 4)
        + "\n```python\n"
        + "\n".join(
            f"value_{i} = compute({i})" + (
                "  # src/oversized/fence.py" if i == 60 else "")
            for i in range(120))
        + "\n```\n"
        + _verbose("fencetail", 4))
    messages = [
        {"role": "assistant", "content": assistant_old},
        {"role": "assistant", "content": assistant_fenced},
        {"role": "user", "content": "Fix /etc/hosts; never drop the command https://example.com/x and keep 3 retries."},
        {"role": "tool", "tool_call_id": "c1", "content": tool_old},
        {"role": "assistant", "content": assistant_short},
        {"role": "assistant", "content": assistant_medium},
        {"role": "assistant", "content": assistant_cited},
        {"role": "tool", "tool_call_id": "cited1", "content": tool_cited},
        {"role": "tool", "tool_call_id": "previewed1", "content": previewed_old},
        {"role": "tool", "tool_call_id": "single1",
         "content": single_line_cited},
        {"role": "assistant", "content": oversized_fence},
        {"role": "user", "content":
         "Check config/runtime.yaml and old0001, inspect src/engine/core.py "
         "and compute_cached and resolve_cache; also check "
         "src/single/line/module.py, run_single and src/oversized/fence.py."},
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
    top_description = (
        "Note that this tool reads one file in order to inspect its contents. "
        "It is worth noting that the path must be exact and never guessed. "
        "Please return the parsed structure in a compact form for review. "
        "Simply put, keep the schema stable for callers. "
        "Use it when a previous edit changed several files in order to verify "
        "the exact state at this point in time without guessing. "
        "Never pass a directory or a wildcard when a single path is requested. "
        "Prefer the returned structure over printing the whole file again.")
    nested_description = (
        "Note that this field identifies one value in order to inspect its "
        "contents exactly without guessing. It is worth noting that the value "
        "must be exact and never guessed. Simply put, keep behavior stable for "
        "callers and avoid reformatting values at this point in time.")
    return {
        "model": "benchmark",
        "system": ("# Operating rules\nAlways preserve exact bytes; never "
                   "guess.\n## Details\n" + _verbose("instruction", 120)),
        "tools": [{"type": "function", "function": {
            "name": "read_file",
            "description": top_description,
            "parameters": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "properties": {
                    "path": {
                        "$schema": "https://json-schema.org/draft/2020-12/schema",
                        "type": "string",
                        "enum": ["/etc/hosts"],
                        "description": nested_description,
                    },
                    "limit": {
                        "type": "integer",
                        "default": 200,
                        "description": nested_description,
                    },
                    "options": {
                        "type": "object",
                        "properties": {
                            "follow": {
                                "type": "boolean",
                                "default": False,
                                "description": nested_description,
                            },
                        },
                        "required": ["follow"],
                        "description": nested_description,
                    },
                    "filters": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "pattern": {
                                    "type": "string",
                                    "description": nested_description,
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
    """Schema shape with descriptions sentinel and $schema annotations ignored."""
    if isinstance(value, dict):
        return {key: ("<description>"
                      if key == "description" and isinstance(item, str)
                      else _schema_structure(item))
                for key, item in value.items() if key != "$schema"}
    if isinstance(value, list):
        return [_schema_structure(item) for item in value]
    return value


def _message_index(messages, role, needle):
    for index, item in enumerate(messages):
        if not isinstance(item, dict) or item.get("role") != role:
            continue
        if needle in str(item.get("content", "")):
            return index
    return None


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


def _restores_exact(handle, prompt_module, text, original):
    if not isinstance(text, str) or not isinstance(original, str):
        return False
    for entry_id in prompt_module._recovery_ids(text):
        lookup = handle.get(entry_id)
        if lookup.status != "ok":
            continue
        try:
            if handle.read_bytes(lookup.entry) == original.encode("utf-8"):
                return True
        except Exception:
            continue
    return False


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
    repreview_index = _message_index(
        request["messages"], "tool", 'id="prev0001"')
    single_line_index = _message_index(
        request["messages"], "tool", "src/single/line/module.py")
    oversized_fence_index = _message_index(
        request["messages"], "assistant", "src/oversized/fence.py")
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
            import re
            # Marker ids are keyed per local store; normalize them to one
            # fixed same-length placeholder so token counts stay reproducible.
            fixed_id = "su_1b32c28cb38c05480eccc1bd60ff9702"
            stable_before = re.sub(r"su_[0-9a-f]{32}", fixed_id, before_text)
            stable_after = re.sub(r"su_[0-9a-f]{32}", fixed_id, out_text)
            before_tokens, estimator = _tokens(stable_before)
            after_tokens, _ = _tokens(stable_after)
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
            cited_assistant = _message_index(
                request["messages"], "assistant", "src/engine/core.py")
            cited_tool = _message_index(
                request["messages"], "tool", "config/runtime.yaml")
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
                "schema_annotations_removed": (
                    not decision.changed
                    or "$schema" not in json.dumps(output["tools"])),
                "nested_descriptions_compacted": (
                    0 if not decision.changed else len(_changed_descriptions(
                        request["tools"][0]["function"]["parameters"],
                        output["tools"][0]["function"]["parameters"]))),
                "fenced_code_intact": (
                    not decision.changed
                    or (output["messages"][1]["content"].count("```") >= 2)),
                "cited_assistant_line_visible": (
                    not decision.changed or cited_assistant is None
                    or "src/engine/core.py" in output["messages"][cited_assistant]["content"]),
                "cited_tool_line_visible": (
                    not decision.changed or cited_tool is None
                    or "config/runtime.yaml" in output["messages"][cited_tool]["content"]),
                "instructions_previewed": (
                    not decision.changed
                    or (prompt.NOTICE_PREFIX in output.get("system", "")
                        and len(output["system"].encode("utf-8"))
                        < len(request["system"].encode("utf-8")))),
                "instructions_restored_exact": (
                    not decision.changed
                    or _restores_exact(handle, prompt, output.get("system", ""),
                                       request["system"])),
                "instructions_directive_visible": (
                    not decision.changed
                    or ("# Operating rules" in output.get("system", "")
                        and "Always preserve exact bytes" in output.get("system", ""))),
                "repreview_shrunk": (
                    not decision.changed or repreview_index is None
                    or (prompt.NOTICE_PREFIX
                        in output["messages"][repreview_index]["content"]
                        and len(output["messages"][repreview_index]["content"].encode())
                        < len(request["messages"][repreview_index]["content"].encode()))),
                "repreview_marker_preserved": (
                    not decision.changed or repreview_index is None
                    or '[sutra: partial · 10 bytes elided · id="prev0001"]'
                    in output["messages"][repreview_index]["content"]),
                "single_line_cited_visible": (
                    not decision.changed or single_line_index is None
                    or ("src/single/line/module.py"
                        in output["messages"][single_line_index]["content"]
                        and len(output["messages"][single_line_index]["content"].encode())
                        < len(request["messages"][single_line_index]["content"].encode()))),
                "single_line_cited_restored_exact": (
                    not decision.changed or single_line_index is None
                    or _restores_exact(
                        handle, prompt,
                        output["messages"][single_line_index]["content"],
                        request["messages"][single_line_index]["content"])),
                "oversized_fence_closed_and_cited": (
                    not decision.changed or oversized_fence_index is None
                    or (output["messages"][oversized_fence_index]["content"].count("```") >= 2
                        and output["messages"][oversized_fence_index]["content"].count("```") % 2 == 0
                        and "src/oversized/fence.py"
                        in output["messages"][oversized_fence_index]["content"])),
                "oversized_fence_restored_exact": (
                    not decision.changed or oversized_fence_index is None
                    or _restores_exact(
                        handle, prompt,
                        output["messages"][oversized_fence_index]["content"],
                        request["messages"][oversized_fence_index]["content"])),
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
