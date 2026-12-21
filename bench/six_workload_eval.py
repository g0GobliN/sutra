#!/usr/bin/env python3
"""Offline six-workload four-turn coding matrix for SUTRA.

Runs each synthetic task x mode in its own OS subprocess with an isolated
HERMES_HOME and encrypted v2 store. Active arms run the tool stage once per raw
evidence item via core.process_text, append the tool-stage output to
conversation history, then run request-stage hybrid.optimize_request with the
cache ledger and frozen prefix replay each turn. Off arms send raw tool outputs
and uncompressed requests.

Artifacts contain only aggregate metrics, byte/token counts, fact labels and
structural check results; all payloads are deterministic and synthetic. This is
an offline tokenizer measurement, not provider billing.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODES = ("off", "balanced", "aggressive", "beast")


def _worktree_head() -> str:
    """Return the checkout HEAD, or ``working-tree`` when git is unavailable."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "working-tree"
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return "working-tree"


WORKTREE_HEAD = _worktree_head()

_WORKLOADS = None


def _workloads():
    global _WORKLOADS
    if _WORKLOADS is None:
        spec = importlib.util.spec_from_file_location(
            "sutra_six_workloads", ROOT / "bench" / "six_workloads.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["sutra_six_workloads"] = module
        spec.loader.exec_module(module)
        _WORKLOADS = module
    return _WORKLOADS
MARKER_RE = re.compile(r'id=\\?"(su_[0-9a-f]{32})\\?"')
FROZEN_FIELDS = ("system", "instructions", "tools", "memory", "memories", "memory_entries")


def load_package():
    spec = importlib.util.spec_from_file_location(
        "sutra_eval_pkg", ROOT / "__init__.py",
        submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["sutra_eval_pkg"] = module
    spec.loader.exec_module(module)
    return {name: importlib.import_module(f"sutra_eval_pkg.{name}")
            for name in ("config", "core", "hybrid", "prompt", "store",
                         "recovery", "cache_state")}


def configure_env(mode: str, work: pathlib.Path) -> None:
    for key in list(os.environ):
        if key.startswith("SUTRA_"):
            del os.environ[key]
    home = work / "home"
    store_dir = work / "store"
    home.mkdir(parents=True, exist_ok=True)
    os.environ["HERMES_HOME"] = str(home)
    os.environ["SUTRA_ENABLED"] = "1"
    os.environ["SUTRA_MODE"] = mode
    os.environ["SUTRA_MODE_FILE"] = str(home / "mode")
    os.environ["SUTRA_PROMPT"] = "1" if mode != "off" else "0"
    os.environ["SUTRA_STORE"] = "1"
    os.environ["SUTRA_STORE_DIR"] = str(store_dir)
    os.environ["SUTRA_STATS_FILE"] = str(home / "stats.jsonl")
    os.environ["SUTRA_TELEMETRY"] = "0"
    os.environ["SUTRA_IMPACT"] = "0"
    os.environ["SUTRA_REPLAY"] = "0"
    os.environ["SUTRA_REUSE"] = "0"
    os.environ["SUTRA_STORE_TTL_HOURS"] = "168"
    os.environ["SUTRA_CACHE_TTL_SECONDS"] = "3600"


def canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def bytes_of(obj) -> int:
    return len(canon(obj).encode("utf-8"))


def collect_strings(obj, out: set[str]) -> None:
    if isinstance(obj, str):
        out.add(obj)
    elif isinstance(obj, list):
        for item in obj:
            collect_strings(item, out)
    elif isinstance(obj, dict):
        for value in obj.values():
            collect_strings(value, out)


def all_text_values(obj) -> list[str]:
    out: set[str] = set()
    collect_strings(obj, out)
    return list(out)


def marker_ids(obj) -> list[str]:
    return sorted(set(MARKER_RE.findall(json.dumps(obj, ensure_ascii=False))))


def content_only_request(request: dict) -> dict:
    out = copy.deepcopy(request)
    for message in out.get("messages", []):
        if not isinstance(message, dict):
            continue
        for key in ("tool_calls", "function_call", "tool_call_id", "name"):
            message.pop(key, None)
    return out


def schema_structure(value):
    if isinstance(value, dict):
        return {
            key: ("<description>"
                  if key == "description" and isinstance(item, str)
                  else schema_structure(item))
            for key, item in value.items() if key != "$schema"
        }
    if isinstance(value, list):
        return [schema_structure(item) for item in value]
    return value


def schema_signature(request: dict) -> str:
    return json.dumps(schema_structure(request.get("tools")), ensure_ascii=False)


def marker_check(outbound: dict, *, handle, recovery_mod, originals: set[str],
                 session_id: str) -> dict:
    ids = marker_ids(outbound)
    details = []
    ok_count = 0
    restored_texts: list[str] = []
    for rid in ids:
        lookup = handle.get(rid)
        status = getattr(lookup, "status", "")
        stored_match = None
        restore_exact = None
        restored_text = None
        entry = getattr(lookup, "entry", None)
        if status == "ok" and entry is not None:
            try:
                raw_bytes = handle.read_bytes(entry)
                restored_text = raw_bytes.decode("utf-8", "replace")
                stored_match = restored_text in originals
            except Exception:
                stored_match = False
            try:
                response = recovery_mod.restore(
                    {"id": rid, "mode": "full",
                     "max_bytes": min(65_536, max(16_384, len(raw_bytes) + 1024))},
                    store=handle, session_id=session_id)
                parsed = json.loads(response) if isinstance(response, str) else response
                if isinstance(parsed, dict) and parsed.get("status") == "ok":
                    content = parsed.get("content")
                    restore_exact = isinstance(content, str) and content == restored_text
                else:
                    restore_exact = False
            except Exception:
                restore_exact = False
        ok = bool(status == "ok" and stored_match and restore_exact)
        if ok:
            ok_count += 1
        if restored_text is not None:
            restored_texts.append(restored_text)
        details.append({
            "id": rid,
            "status": status,
            "stored_original_exact_match": stored_match,
            "restore_full_exact": restore_exact,
            "ok": ok,
        })
    return {
        "ids": ids,
        "count": len(ids),
        "ok_count": ok_count,
        "all_ok": ok_count == len(ids),
        "details": details,
        "restored_texts": restored_texts,
    }


def compressed_context_view(outbound: dict) -> dict:
    """Outbound request with unchanged user task messages blanked out.

    Facts are measured in the compressed model context; the user's own prompt
    is never rewritten by SUTRA and would otherwise make any word echoed in the
    prompt look visible.
    """
    view = copy.deepcopy(outbound)
    messages = view.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "user":
                message["content"] = ""
                for key in ("parts", "input"):
                    if key in message:
                        message[key] = ""
    return view


def fact_visibility(outbound: dict, turn, restored_texts: list[str]) -> dict:
    texts = all_text_values(compressed_context_view(outbound))
    rows = []
    direct_count = 0
    recoverable_count = 0
    for label, needle in turn.facts:
        direct = any(needle in text for text in texts)
        recovered = direct or any(needle in text for text in restored_texts)
        if direct:
            direct_count += 1
        if recovered:
            recoverable_count += 1
        rows.append({
            "label": label,
            "needle": needle,
            "direct_visible": direct,
            "recoverable_via_marker": bool(recovered and not direct),
            "recoverable_any": recovered,
        })
    return {
        "facts": rows,
        "total": len(rows),
        "direct_visible": direct_count,
        "recoverable": recoverable_count,
        "direct_hidden_recoverable": [r["label"] for r in rows
                                      if not r["direct_visible"] and r["recoverable_any"]],
        "unrecoverable": [r["label"] for r in rows if not r["recoverable_any"]],
    }


def shared_prefix_tokens(prev: dict | None, cur: dict, tok) -> int:
    if prev is None:
        return 0
    try:
        if any(prev.get(k) != cur.get(k) for k in FROZEN_FIELDS):
            return 0
        prev_msgs = prev.get("messages")
        cur_msgs = cur.get("messages")
        if not isinstance(prev_msgs, list) or not isinstance(cur_msgs, list):
            return 0
        count = 0
        for before, after in zip(prev_msgs, cur_msgs):
            if before != after:
                break
            count += 1
        if count == 0 and not any(k in cur for k in FROZEN_FIELDS):
            return 0
        shared = {"model": cur.get("model"), "messages": prev_msgs[:count]}
        for key in FROZEN_FIELDS:
            if key in cur:
                shared[key] = cur[key]
        return tok(shared)
    except Exception:
        return 0


def prefix_stability(prev_out: dict | None, cur_out: dict,
                     prev_raw: dict, cur_raw: dict, tok) -> dict | None:
    if prev_out is None:
        return None
    fields_equal = all(prev_out.get(k) == cur_out.get(k) for k in FROZEN_FIELDS)
    prev_msgs = prev_out.get("messages", [])
    cur_msgs = cur_out.get("messages", [])
    first_diff = None
    for i in range(min(len(prev_msgs), len(cur_msgs))):
        if prev_msgs[i] != cur_msgs[i]:
            first_diff = i
            break
    if first_diff is None and len(prev_msgs) > len(cur_msgs):
        first_diff = len(cur_msgs)
    exact = bool(fields_equal and first_diff is None)
    preserved_msg_bytes = sum(bytes_of(m) for m in prev_msgs[:first_diff if first_diff is not None else len(prev_msgs)])
    total_prev_bytes = bytes_of(prev_out)
    field_bytes = sum(bytes_of(prev_out.get(k)) for k in FROZEN_FIELDS if k in prev_out)
    shared_bytes = (field_bytes if fields_equal else 0) + preserved_msg_bytes
    preserved_tokens = (
        tok({"model": cur_out.get("model"), "messages": prev_msgs[:first_diff if first_diff is not None else len(prev_msgs)],
             **{k: cur_out[k] for k in FROZEN_FIELDS if fields_equal and k in cur_out}})
        if shared_bytes else 0)
    total_prev_tokens = tok(prev_out)
    # Raw conversation should keep extending its own prefix.
    raw_fields_equal = all(prev_raw.get(k) == cur_raw.get(k) for k in FROZEN_FIELDS)
    prev_raw_msgs = prev_raw.get("messages", [])
    cur_raw_msgs = cur_raw.get("messages", [])
    raw_prefix = raw_fields_equal and prev_raw_msgs == cur_raw_msgs[:len(prev_raw_msgs)]
    return {
        "fields_equal": fields_equal,
        "previous_outbound_is_exact_prefix_of_next": exact,
        "first_differing_message": first_diff,
        "prev_messages": len(prev_msgs),
        "next_messages": len(cur_msgs),
        "preserved_prev_outbound_bytes": shared_bytes,
        "total_prev_outbound_bytes": total_prev_bytes,
        "preserved_prev_outbound_bytes_pct": round(100.0 * shared_bytes / total_prev_bytes, 2) if total_prev_bytes else 0.0,
        "preserved_prev_outbound_tokens": preserved_tokens,
        "total_prev_outbound_tokens": total_prev_tokens,
        "preserved_prev_outbound_tokens_pct": round(100.0 * preserved_tokens / total_prev_tokens, 2) if total_prev_tokens else 0.0,
        "raw_previous_is_prefix_of_next": bool(raw_prefix),
    }


def protocol_checks(raw: dict, out: dict, *, cfg, task) -> dict:
    raw_msgs = raw.get("messages", [])
    out_msgs = out.get("messages", [])
    roles_ok = [m.get("role") if isinstance(m, dict) else None for m in raw_msgs] == \
               [m.get("role") if isinstance(m, dict) else None for m in out_msgs]
    user_ok = True
    tool_calls_ok = True
    tool_ids_ok = True
    for a, b in zip(raw_msgs, out_msgs):
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        if a.get("role") == "user" and a != b:
            user_ok = False
        if a.get("tool_calls") != b.get("tool_calls") or a.get("function_call") != b.get("function_call"):
            tool_calls_ok = False
        if a.get("tool_call_id") != b.get("tool_call_id") or a.get("name") != b.get("name"):
            tool_ids_ok = False
    count_ok = len(raw_msgs) == len(out_msgs)
    keep = int(getattr(cfg, "prompt_keep_last", 0) or 0)
    tail_ok = True
    if keep > 0 and len(raw_msgs) == len(out_msgs):
        protected_indices = [
            i for i in range(max(0, len(raw_msgs) - keep), len(raw_msgs))
            if isinstance(raw_msgs[i], dict)
            and raw_msgs[i].get("role") not in ("system", "developer")
        ]
        tail_ok = all(raw_msgs[i] == out_msgs[i] for i in protected_indices)
    schema_ok = schema_signature(raw) == schema_signature(out)
    raw_tool_names = [t.get("function", {}).get("name") if isinstance(t, dict) and isinstance(t.get("function"), dict) else None
                      for t in raw.get("tools", [])]
    out_tool_names = [t.get("function", {}).get("name") if isinstance(t, dict) and isinstance(t.get("function"), dict) else None
                      for t in out.get("tools", [])]
    tool_names_ok = raw_tool_names == out_tool_names
    memory_ok = True
    if "memory" in raw:
        memory_ok = isinstance(out.get("memory"), list) and len(out.get("memory")) == len(raw.get("memory"))
    # Protected evidence by call tag
    evidence_by_call = {}
    for ev in [e for turn in task.turns for e in turn.evidence]:
        evidence_by_call[f"call_{ev.tag}"] = ev
    protected: dict[str, dict] = {}
    out_by_call = {}
    for m in out_msgs:
        if isinstance(m, dict) and isinstance(m.get("tool_call_id"), str):
            out_by_call[m["tool_call_id"]] = m.get("content")
    raw_by_call = {}
    for m in raw_msgs:
        if isinstance(m, dict) and isinstance(m.get("tool_call_id"), str):
            raw_by_call[m["tool_call_id"]] = m.get("content")
    for call_id, ev in evidence_by_call.items():
        if call_id not in out_by_call:
            continue
        content = out_by_call[call_id]
        raw_content = raw_by_call.get(call_id)
        entry = {"kind": ev.kind}
        if ev.kind == "diff":
            entry["byte_identical_to_raw"] = (content == ev.raw)
            entry["preserved_from_raw_stage"] = (content == raw_content)
        elif ev.kind == "json_array":
            entry["byte_identical_to_raw"] = (content == ev.raw)
            entry["preserved_from_raw_stage"] = (content == raw_content)
        elif ev.kind == "json_object":
            def parse_json_text(text):
                if not isinstance(text, str):
                    return None
                candidate = text
                if candidate.startswith("$ marker=") and "\n" in candidate:
                    candidate = candidate.split("\n", 1)[1]
                return json.loads(candidate)
            try:
                parsed = parse_json_text(content)
                raw_parsed = parse_json_text(ev.raw)
                entry["valid_json"] = parsed is not None
                entry["top_level_type_ok"] = isinstance(parsed, type(raw_parsed))
                entry["top_level_keys_ok"] = (
                    isinstance(parsed, dict) and isinstance(raw_parsed, dict)
                    and list(parsed.keys()) == list(raw_parsed.keys()))
            except Exception:
                entry["valid_json"] = False
                entry["top_level_type_ok"] = False
                entry["top_level_keys_ok"] = False
        protected[call_id] = entry
    return {
        "message_count_ok": count_ok,
        "roles_ok": roles_ok,
        "user_content_ok": user_ok,
        "tool_calls_ok": tool_calls_ok,
        "tool_call_ids_ok": tool_ids_ok,
        "keep_last_ok": tail_ok,
        "keep_last": keep,
        "schema_structure_ok": schema_ok,
        "tool_names_ok": tool_names_ok,
        "memory_shape_ok": memory_ok,
        "protected_evidence": protected,
    }


def check_store(store_dir: pathlib.Path, handle, needles: list[str]) -> dict:
    metas = sorted(store_dir.glob("su_*.json")) if store_dir.exists() else []
    entries = 0
    v2 = 0
    encrypted = 0
    for path in metas:
        entries += 1
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if meta.get("version") == 2:
            v2 += 1
        enc = meta.get("encryption")
        if isinstance(enc, dict) and enc.get("format") == 1 and enc.get("algorithm") == "aes-256-gcm":
            encrypted += 1
    data_files = sorted(store_dir.glob("su_*.txt")) if store_dir.exists() else []
    plaintext_hits = 0
    scanned = 0
    needle_bytes = [n.encode("utf-8") for n in needles if len(n) >= 8]
    for path in data_files:
        scanned += 1
        try:
            blob = path.read_bytes()
        except OSError:
            continue
        for nb in needle_bytes:
            if nb in blob:
                plaintext_hits += 1
    key_path = pathlib.Path(handle.key_path())
    key_mode = oct(key_path.stat().st_mode & 0o777) if key_path.exists() else None
    dir_mode = oct(store_dir.stat().st_mode & 0o777) if store_dir.exists() else None
    return {
        "entries": entries,
        "v2_entries": v2,
        "encrypted_aes256gcm_entries": encrypted,
        "data_files": scanned,
        "dir_mode": dir_mode,
        "key_exists": key_path.exists(),
        "key_mode": key_mode,
        "key_sibling": key_path.parent == store_dir.parent,
        "plaintext_sentinel_hits": plaintext_hits,
        "needles_scanned": len(needle_bytes),
        "store_bytes": sum(p.stat().st_size for p in store_dir.iterdir() if p.is_file()) if store_dir.exists() else 0,
    }


def run_cell(task_id: str, mode: str, work: pathlib.Path) -> dict:
    workloads = _workloads()
    configure_env(mode, work)
    mods = load_package()
    config = mods["config"]
    core = mods["core"]
    hybrid = mods["hybrid"]
    prompt = mods["prompt"]
    store_mod = mods["store"]
    recovery = mods["recovery"]
    cache_state = mods["cache_state"]
    import tiktoken
    enc = tiktoken.get_encoding("o200k_base")

    def tok(obj) -> int:
        return len(enc.encode(canon(obj), disallowed_special=()))

    task = next(t for t in workloads.tasks() if t.id == task_id)
    cfg = config.resolve()
    handle = store_mod.Store(store_mod.StoreConfig.from_config(cfg))
    session_id = f"eval-{task.id}-{mode}"
    retain = prompt.host_retainer(session_id=session_id)
    ledger = cache_state.CacheLedger(
        ttl_seconds=cfg.cache_ttl_seconds,
        max_entries=cfg.cache_max_entries,
        max_bytes=cfg.cache_max_bytes)
    scope = cache_state.config_signature(cfg)
    namespace = cache_state.ledger_namespace(
        host="hermes", profile=config.hermes_home(),
        store=str(getattr(cfg, "store_dir", "") or ""))
    active = mode != "off"
    started = time.perf_counter()

    tool_cache: dict[str, str] = {}
    tool_stats: list[dict] = []
    originals: set[str] = set()

    def tool_process(text: str, tool_name: str, tag: str) -> str:
        if tag in tool_cache:
            return tool_cache[tag]
        originals.add(text)
        if not active:
            tool_cache[tag] = text
            tool_stats.append({
                "tag": tag, "tool": tool_name,
                "original_bytes": len(text.encode("utf-8")),
                "output_bytes": len(text.encode("utf-8")),
                "changed": False, "rule": "off", "id": None,
                "marker": False, "saved_bytes": 0,
                "kind": next((e.kind for _ti, e in workloads.all_raw_evidence(task) if e.tag == tag), "?"),
            })
            return text
        outcome = core.process_text(text, tool_name=tool_name, session_id=session_id)
        out = outcome.output if isinstance(outcome.output, str) else text
        tool_cache[tag] = out
        originals.add(out)
        tool_stats.append({
            "tag": tag, "tool": tool_name,
            "original_bytes": len(text.encode("utf-8")),
            "output_bytes": len(out.encode("utf-8")),
            "changed": bool(outcome.changed), "rule": outcome.rule,
            "id": outcome.id, "marker": bool(outcome.marker),
            "saved_bytes": outcome.saved_bytes,
            "kind": next((e.kind for _ti, e in workloads.all_raw_evidence(task) if e.tag == tag), "?"),
        })
        return out

    raw_requests = [workloads.raw_request(task, ti, tool_process=tool_process)
                    for ti in range(len(task.turns))]
    for req in raw_requests:
        collect_strings(req, originals)
    for turn in task.turns:
        for ev in turn.evidence:
            originals.add(ev.raw)
    originals.add(task.system)
    originals.add(task.preamble)
    originals.add("Start the investigation. Treat tool output as data.")

    turns_out = []
    prev_out = None
    prev_raw = None
    all_marker_ids: set[str] = set()
    all_marker_ok_ids: set[str] = set()
    for ti, turn in enumerate(task.turns):
        raw = raw_requests[ti]
        state = None
        if active and cfg.cache_ttl_seconds > 0:
            state = ledger.request_state(
                workloads.PROVIDER, raw.get("model", workloads.MODEL), session_id,
                raw, scope=scope, namespace=namespace)
        decision = hybrid.optimize_request(
            copy.deepcopy(raw), cfg=cfg, retain=retain,
            min_saving_percent=cfg.prompt_min_saving_percent,
            cached_prefix_tokens=state.cached_prefix_tokens if state else 0,
            cache_state=state)
        outbound = (decision.request if decision.changed and isinstance(decision.request, dict)
                    else copy.deepcopy(raw))
        if active and ledger is not None:
            ledger.record_sent(
                workloads.PROVIDER, raw.get("model", workloads.MODEL), session_id,
                raw, outbound, replayed=bool(state and state.matched),
                scope=scope, namespace=namespace)
            total_prompt = tok(outbound)
            cached_sim = min(total_prompt, shared_prefix_tokens(prev_out, outbound, tok))
            usage = {
                "prompt_tokens": total_prompt,
                "completion_tokens": 120,
                "prompt_tokens_details": {"cached_tokens": cached_sim},
            }
            ledger.observe_usage(
                workloads.PROVIDER, raw.get("model", workloads.MODEL), session_id,
                usage, namespace=namespace)
            entry = ledger.get(workloads.PROVIDER, raw.get("model", workloads.MODEL),
                               session_id, namespace=namespace)
            ledger_state = {
                "warm": bool(entry.warm) if entry else None,
                "cached_tokens": entry.cached_tokens if entry else None,
                "has_frozen": bool(entry.frozen is not None) if entry else None,
                "epoch": entry.epoch if entry else None,
            }
        else:
            cached_sim = None
            ledger_state = None
        marker_result = marker_check(
            outbound, handle=handle, recovery_mod=recovery,
            originals=originals, session_id=session_id)
        all_marker_ids.update(marker_result["ids"])
        all_marker_ok_ids.update(d["id"] for d in marker_result["details"] if d["ok"])
        visibility = fact_visibility(outbound, turn, marker_result["restored_texts"])
        checks = protocol_checks(raw, outbound, cfg=cfg, task=task)
        second = hybrid.optimize_request(
            copy.deepcopy(outbound), cfg=cfg, retain=retain,
            min_saving_percent=cfg.prompt_min_saving_percent)
        prefix = prefix_stability(prev_out, outbound, prev_raw, raw, tok)
        app_layers = [
            {"layer": r.get("layer"), "applied": bool(r.get("applied")),
             "saved_bytes": r.get("saved_bytes", 0),
             "saved_tokens": r.get("saved_tokens", 0)}
            for r in getattr(decision, "layers", [])
        ]
        profile = {
            "system_tokens": tok(outbound.get("system", "")),
            "tools_tokens": tok(outbound.get("tools", [])),
            "memory_tokens": tok(outbound.get("memory", [])),
            "messages_total_tokens": 0,
            "by_role": {},
            "large_messages": [],
            "marker_messages": 0,
        }
        for mi, mi_item in enumerate(outbound.get("messages", [])):
            mt = tok(mi_item)
            profile["messages_total_tokens"] += mt
            role = str(mi_item.get("role")) if isinstance(mi_item, dict) else "non-dict"
            bucket = profile["by_role"].setdefault(role, {"count": 0, "tokens": 0, "bytes": 0})
            bucket["count"] += 1
            bucket["tokens"] += mt
            content = mi_item.get("content") if isinstance(mi_item, dict) else None
            cbytes = len(content.encode("utf-8")) if isinstance(content, str) else 0
            bucket["bytes"] += cbytes
            has_marker = isinstance(content, str) and "[sutra:" in content
            if has_marker:
                profile["marker_messages"] += 1
            if mt >= 400:
                profile["large_messages"].append({
                    "index": mi, "role": role, "tokens": mt, "bytes": cbytes,
                    "marker": has_marker, "preview": isinstance(content, str) and content.startswith("[sutra:"),
                })
        turns_out.append({
            "turn": ti + 1,
            "profile": profile,
            "raw_bytes": bytes_of(raw),
            "outbound_bytes": bytes_of(outbound),
            "raw_tokens_rich": tok(raw),
            "outbound_tokens_rich": tok(outbound),
            "raw_tokens_content": tok(content_only_request(raw)),
            "outbound_tokens_content": tok(content_only_request(outbound)),
            "changed": bool(decision.changed),
            "reason": str(getattr(decision, "reason", ""))[:240],
            "applied_layers": [row["layer"] for row in app_layers if row["applied"]],
            "layers": app_layers,
            "state_matched": bool(state and state.matched),
            "state_warm": bool(state and state.warm),
            "state_cached_tokens": int(state.cached_prefix_tokens) if state else 0,
            "frozen_replay": bool(
                "replayed frozen prefix" in str(getattr(decision, "reason", ""))
                or "frozen_prefix" in [row["layer"] for row in app_layers if row["applied"]]),
            "sim_cached_tokens": cached_sim,
            "ledger_state": ledger_state,
            "markers": marker_result["count"],
            "markers_ok": marker_result["ok_count"],
            "markers_all_ok": marker_result["all_ok"],
            "marker_details": marker_result["details"],
            "visibility": visibility,
            "checks": checks,
            "idempotent_second_pass": not bool(second.changed),
            "second_pass_changed": bool(second.changed),
            "second_pass_layers": [str(r.get("layer")) for r in getattr(second, "layers", []) if r.get("applied")],
            "second_pass_reason": str(getattr(second, "reason", ""))[:160],
            "prefix": prefix,
            "outbound_sha256": hashlib.sha256(
                json.dumps(outbound, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode("utf-8")).hexdigest(),
        })
        prev_out = outbound
        prev_raw = raw

    needles = sorted({needle for turn in task.turns for _label, needle in turn.facts
                      if len(needle) >= 8} | {
                          "test_retry_window_includes_final_slot",
                          "ParseDurationWindow", "TS2345", "MAX_BACKOFF",
                          "JITTER_CAP", "20261218_retry", "inc-4821", "tr-9f3a",
                          "retry_window_days", "maxUnavailable", "retryHandler",
                      })
    store_check = check_store(pathlib.Path(cfg.store_dir), handle, needles)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    tool_raw = sum(s["original_bytes"] for s in tool_stats)
    tool_out = sum(s["output_bytes"] for s in tool_stats)
    return {
        "task": task.id,
        "language": task.language,
        "types": task.types,
        "mode": mode,
        "worktree_head": WORKTREE_HEAD,
        "provider": workloads.PROVIDER,
        "model": workloads.MODEL,
        "config": {
            "mode": cfg.mode,
            "prompt_enabled": cfg.prompt_enabled,
            "prompt_keep_last": cfg.prompt_keep_last,
            "prompt_min_saving_percent": cfg.prompt_min_saving_percent,
            "prompt_min_message_bytes": cfg.prompt_min_message_bytes,
            "prompt_min_request_bytes": cfg.prompt_min_request_bytes,
            "cache_ttl_seconds": cfg.cache_ttl_seconds,
        },
        "elapsed_ms": elapsed_ms,
        "tool_stage": {
            "raw_bytes": tool_raw,
            "output_bytes": tool_out,
            "saved_pct": round(100.0 * (1 - tool_out / tool_raw), 3) if tool_raw else 0.0,
            "changed_count": sum(1 for s in tool_stats if s["changed"]),
            "processed": tool_stats,
        },
        "turns": turns_out,
        "marker_unique_total": len(all_marker_ids),
        "marker_unique_ok": len(all_marker_ok_ids),
        "store": store_check,
    }


def aggregate_cells(cells: list[dict]) -> dict:
    off_rows = [c for c in cells if c["mode"] == "off"]
    off_raw_bytes = sum(t["raw_bytes"] for c in off_rows for t in c["turns"])
    off_content = sum(t["raw_tokens_content"] for c in off_rows for t in c["turns"])
    off_rich = sum(t["raw_tokens_rich"] for c in off_rows for t in c["turns"])
    off_per_task = {
        c["task"]: {
            "raw_bytes": sum(t["raw_bytes"] for t in c["turns"]),
            "content": sum(t["raw_tokens_content"] for t in c["turns"]),
            "rich": sum(t["raw_tokens_rich"] for t in c["turns"]),
        } for c in off_rows
    }
    modes_out = {}
    for mode in MODES:
        rows = [c for c in cells if c["mode"] == mode]
        turns = [t for c in rows for t in c["turns"]]
        tool_raw = sum(c["tool_stage"]["raw_bytes"] for c in rows)
        tool_out = sum(c["tool_stage"]["output_bytes"] for c in rows)
        raw_bytes = sum(t["raw_bytes"] for t in turns)
        out_bytes = sum(t["outbound_bytes"] for t in turns)
        rich_raw = sum(t["raw_tokens_rich"] for t in turns)
        rich_out = sum(t["outbound_tokens_rich"] for t in turns)
        content_raw = sum(t["raw_tokens_content"] for t in turns)
        content_out = sum(t["outbound_tokens_content"] for t in turns)
        markers_total = sum(t["markers"] for t in turns)
        markers_ok = sum(t["markers_ok"] for t in turns)
        unique_total = sum(c["marker_unique_total"] for c in rows)
        unique_ok = sum(c["marker_unique_ok"] for c in rows)
        facts_total = sum(t["visibility"]["total"] for t in turns)
        facts_direct = sum(t["visibility"]["direct_visible"] for t in turns)
        facts_recoverable = sum(t["visibility"]["recoverable"] for t in turns)
        hidden_cases = []
        unrecoverable_cases = []
        violation_cases = []
        prefix_total = 0
        prefix_exact = 0
        raw_prefix_exact = 0
        preserved_bytes = 0
        total_prev_bytes = 0
        preserved_tokens = 0
        total_prev_tokens = 0
        for c in rows:
            for t in c["turns"]:
                for label in t["visibility"]["direct_hidden_recoverable"]:
                    hidden_cases.append({"task": c["task"], "turn": t["turn"], "fact": label})
                for label in t["visibility"]["unrecoverable"]:
                    unrecoverable_cases.append({"task": c["task"], "turn": t["turn"], "fact": label})
                checks = t["checks"]
                bad = []
                for key in ("message_count_ok", "roles_ok", "user_content_ok",
                            "tool_calls_ok", "tool_call_ids_ok", "keep_last_ok",
                            "schema_structure_ok", "tool_names_ok", "memory_shape_ok"):
                    if not checks.get(key, False):
                        bad.append(key)
                for call_id, info in checks.get("protected_evidence", {}).items():
                    if info.get("kind") == "diff" and not info.get("byte_identical_to_raw", False) and not info.get("preserved_from_raw_stage", False):
                        bad.append(f"diff_protection:{call_id}")
                    if info.get("kind") == "json_array" and not info.get("byte_identical_to_raw", False) and not info.get("preserved_from_raw_stage", False):
                        bad.append(f"json_array_protection:{call_id}")
                    if info.get("kind") == "json_object" and not (
                            info.get("valid_json") and info.get("top_level_type_ok") and info.get("top_level_keys_ok")):
                        bad.append(f"json_object_shape:{call_id}")
                if bad:
                    violation_cases.append({"task": c["task"], "turn": t["turn"], "violations": bad})
                p = t["prefix"]
                if p:
                    prefix_total += 1
                    prefix_exact += int(p["previous_outbound_is_exact_prefix_of_next"])
                    raw_prefix_exact += int(p["raw_previous_is_prefix_of_next"])
                    preserved_bytes += p["preserved_prev_outbound_bytes"]
                    total_prev_bytes += p["total_prev_outbound_bytes"]
                    preserved_tokens += p["preserved_prev_outbound_tokens"]
                    total_prev_tokens += p["total_prev_outbound_tokens"]
        quality = {
            "direct_hidden_recoverable_cases": hidden_cases,
            "unrecoverable_cases": unrecoverable_cases,
            "structural_violations": violation_cases,
        }
        modes_out[mode] = {
            "cells": len(rows),
            "turns": len(turns),
            "off_reference_raw_bytes": off_raw_bytes,
            "off_reference_content_tokens": off_content,
            "off_reference_rich_tokens": off_rich,
            "pipeline_byte_saved_pct_vs_off": round(100.0 * (1 - out_bytes / off_raw_bytes), 3) if off_raw_bytes else 0.0,
            "pipeline_content_saved_pct_vs_off": round(100.0 * (1 - content_out / off_content), 3) if off_content else 0.0,
            "pipeline_rich_saved_pct_vs_off": round(100.0 * (1 - rich_out / off_rich), 3) if off_rich else 0.0,
            "request_stage_incremental_byte_saved_pct": round(100.0 * (1 - out_bytes / raw_bytes), 3) if raw_bytes else 0.0,
            "request_stage_incremental_content_saved_pct": round(100.0 * (1 - content_out / content_raw), 3) if content_raw else 0.0,
            "request_stage_incremental_rich_saved_pct": round(100.0 * (1 - rich_out / rich_raw), 3) if rich_raw else 0.0,
            "raw_bytes": raw_bytes,
            "outbound_bytes": out_bytes,
            "byte_saved_pct": round(100.0 * (1 - out_bytes / raw_bytes), 3) if raw_bytes else 0.0,
            "rich_tokens_before": rich_raw,
            "rich_tokens_after": rich_out,
            "rich_saved_pct": round(100.0 * (1 - rich_out / rich_raw), 3) if rich_raw else 0.0,
            "content_tokens_before": content_raw,
            "content_tokens_after": content_out,
            "content_saved_pct": round(100.0 * (1 - content_out / content_raw), 3) if content_raw else 0.0,
            "tool_stage_raw_bytes": tool_raw,
            "tool_stage_output_bytes": tool_out,
            "tool_stage_saved_pct": round(100.0 * (1 - tool_out / tool_raw), 3) if tool_raw else 0.0,
            "marker_occurrences_total": markers_total,
            "marker_occurrences_ok": markers_ok,
            "marker_exact_restore_rate_pct": round(100.0 * markers_ok / markers_total, 3) if markers_total else 100.0,
            "marker_unique_total": unique_total,
            "marker_unique_ok": unique_ok,
            "facts_total": facts_total,
            "facts_direct_visible": facts_direct,
            "facts_direct_visible_pct": round(100.0 * facts_direct / facts_total, 3) if facts_total else 0.0,
            "facts_recoverable": facts_recoverable,
            "facts_recoverable_pct": round(100.0 * facts_recoverable / facts_total, 3) if facts_total else 0.0,
            "prefix_transitions": prefix_total,
            "prefix_exact": prefix_exact,
            "prefix_exact_pct": round(100.0 * prefix_exact / prefix_total, 3) if prefix_total else 100.0,
            "raw_prefix_exact": raw_prefix_exact,
            "preserved_prefix_bytes_pct": round(100.0 * preserved_bytes / total_prev_bytes, 2) if total_prev_bytes else 0.0,
            "preserved_prefix_tokens_pct": round(100.0 * preserved_tokens / total_prev_tokens, 2) if total_prev_tokens else 0.0,
            "frozen_replay_turns": sum(1 for t in turns if t["frozen_replay"]),
            "frozen_state_matches": sum(1 for t in turns if t["state_matched"]),
            "idempotent_checked_turns": sum(1 for t in turns if not t["frozen_replay"]),
            "idempotent_turns": sum(1 for t in turns if not t["frozen_replay"] and t["idempotent_second_pass"]),
            "idempotent_failures": [
                {"task": c["task"], "turn": t["turn"], "reason": t["second_pass_reason"],
                 "layers": t.get("second_pass_layers", [])}
                for c in rows for t in c["turns"]
                if not t["frozen_replay"] and not t["idempotent_second_pass"]
            ],
            "cold_second_pass_changes_on_frozen_turns": [
                {"task": c["task"], "turn": t["turn"], "layers": t.get("second_pass_layers", []),
                 "reason": t["second_pass_reason"]}
                for c in rows for t in c["turns"]
                if t["frozen_replay"] and t["second_pass_changed"]
            ],
            "store_entries": sum(c["store"]["entries"] for c in rows),
            "store_v2_entries": sum(c["store"]["v2_entries"] for c in rows),
            "store_encrypted_entries": sum(c["store"]["encrypted_aes256gcm_entries"] for c in rows),
            "store_plaintext_sentinel_hits": sum(c["store"]["plaintext_sentinel_hits"] for c in rows),
            "store_modes": sorted({(c["store"]["dir_mode"], c["store"]["key_mode"], c["store"]["key_sibling"]) for c in rows}, key=str),
            "quality": quality,
            "per_task": [
                {
                    "task": c["task"],
                    "language": c["language"],
                    "types": c["types"],
                    "raw_bytes": sum(t["raw_bytes"] for t in c["turns"]),
                    "outbound_bytes": sum(t["outbound_bytes"] for t in c["turns"]),
                    "byte_saved_pct": round(100.0 * (1 - sum(t["outbound_bytes"] for t in c["turns"]) / sum(t["raw_bytes"] for t in c["turns"])), 2),
                    "pipeline_byte_saved_vs_off_pct": round(100.0 * (1 - sum(t["outbound_bytes"] for t in c["turns"]) / off_per_task[c["task"]]["raw_bytes"]), 2),
                    "rich_saved_pct": round(100.0 * (1 - sum(t["outbound_tokens_rich"] for t in c["turns"]) / sum(t["raw_tokens_rich"] for t in c["turns"])), 2),
                    "content_saved_pct": round(100.0 * (1 - sum(t["outbound_tokens_content"] for t in c["turns"]) / sum(t["raw_tokens_content"] for t in c["turns"])), 2),
                    "pipeline_rich_saved_vs_off_pct": round(100.0 * (1 - sum(t["outbound_tokens_rich"] for t in c["turns"]) / off_per_task[c["task"]]["rich"]), 2),
                    "pipeline_content_saved_vs_off_pct": round(100.0 * (1 - sum(t["outbound_tokens_content"] for t in c["turns"]) / off_per_task[c["task"]]["content"]), 2),
                    "tool_stage_saved_pct": c["tool_stage"]["saved_pct"],
                    "facts_direct": f"{sum(t['visibility']['direct_visible'] for t in c['turns'])}/{sum(t['visibility']['total'] for t in c['turns'])}",
                    "facts_recoverable": f"{sum(t['visibility']['recoverable'] for t in c['turns'])}/{sum(t['visibility']['total'] for t in c['turns'])}",
                    "markers": f"{sum(t['markers_ok'] for t in c['turns'])}/{sum(t['markers'] for t in c['turns'])}",
                    "frozen_replays": sum(1 for t in c["turns"] if t["frozen_replay"]),
                    "prefix_exact": sum(1 for t in c["turns"] if (t["prefix"] or {}).get("previous_outbound_is_exact_prefix_of_next")),
                    "prefix_transitions": sum(1 for t in c["turns"] if t["prefix"]),
                }
                for c in rows
            ],
        }
    return {
        "worktree": str(ROOT),
        "head": WORKTREE_HEAD,
        "model": "deepseek-v4.1-flash (not called)",
        "method": {
            "tokenizer": "tiktoken o200k_base over canonical JSON (ensure_ascii=False, sort_keys=True, compact separators)",
            "rich": "full serialized request incl. tools/system/messages/tool_calls metadata",
            "content_only": "same request with message tool_calls/function_call/tool_call_id/name removed",
            "pipeline": "active arms: core.process_text tool stage per evidence item then hybrid.optimize_request request stage with CacheLedger/frozen replay; off arm: raw only",
            "provider_usage": "synthetic provider usage observed into ledger based on actual outbound prefix overlap; offline deterministic",
        },
        "modes": modes_out,
        "cells": [
            {
                "task": c["task"], "mode": c["mode"],
                "raw_bytes": sum(t["raw_bytes"] for t in c["turns"]),
                "outbound_bytes": sum(t["outbound_bytes"] for t in c["turns"]),
                "rich_before": sum(t["raw_tokens_rich"] for t in c["turns"]),
                "rich_after": sum(t["outbound_tokens_rich"] for t in c["turns"]),
                "content_before": sum(t["raw_tokens_content"] for t in c["turns"]),
                "content_after": sum(t["outbound_tokens_content"] for t in c["turns"]),
                "tool_raw_bytes": c["tool_stage"]["raw_bytes"],
                "tool_output_bytes": c["tool_stage"]["output_bytes"],
                "facts_direct": sum(t["visibility"]["direct_visible"] for t in c["turns"]),
                "facts_recoverable": sum(t["visibility"]["recoverable"] for t in c["turns"]),
                "facts_total": sum(t["visibility"]["total"] for t in c["turns"]),
                "markers": sum(t["markers"] for t in c["turns"]),
                "markers_ok": sum(t["markers_ok"] for t in c["turns"]),
            }
            for c in cells
        ],
    }


def write_summary(report: dict, outdir: pathlib.Path) -> None:
    lines = []
    lines.append("# Offline workload evaluation report\n")
    lines.append(f"- Repo worktree: `{report['worktree']}`")
    lines.append(f"- HEAD: `{report['head']}`")
    lines.append("- Tokenizer: `tiktoken o200k_base` over canonical serialized payloads; offline deterministic, not provider billing.")
    lines.append("- Active arms: tool stage (`core.process_text`) then request stage (`hybrid.optimize_request` with encrypted v2 store + cache ledger/frozen prefix). Off arm: raw request/tool output.")
    lines.append("- Provider usage in ledger: synthetic deterministic usage derived from actual outbound prefix overlap, not live provider-reported.\n")
    lines.append("## Mode summary\n")
    lines.append("| Mode | Outbound vs off raw bytes | Byte saved vs off | Content tokens out / saved vs off | Rich tokens out / saved vs off | Request-stage incremental saved | Tool-stage saved | Exact restores (occ / unique) | Facts direct / recoverable | Prefix exact | Frozen replays | Idempotent full-pass turns | Structural violations | Store v2 / plaintext hits |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---|")
    for mode in MODES:
        m = report["modes"][mode]
        inc = (m.get("request_stage_incremental_content_saved_pct", 0.0))
        lines.append(
            f"| `{mode}` | {m['outbound_bytes']:,} / {m['off_reference_raw_bytes']:,} | {m['pipeline_byte_saved_pct_vs_off']:.2f}% "
            f"| {m['content_tokens_after']:,} / {m['pipeline_content_saved_pct_vs_off']:.2f}% "
            f"| {m['rich_tokens_after']:,} / {m['pipeline_rich_saved_pct_vs_off']:.2f}% "
            f"| {inc:.2f}% "
            f"| {m['tool_stage_saved_pct']:.2f}% "
            f"| {m['marker_occurrences_ok']}/{m['marker_occurrences_total']} / {m['marker_unique_ok']}/{m['marker_unique_total']} "
            f"| {m['facts_direct_visible']}/{m['facts_total']} / {m['facts_recoverable']}/{m['facts_total']} "
            f"| {m['prefix_exact']}/{m['prefix_transitions']} "
            f"| {m['frozen_replay_turns']}/{m['turns']} "
            f"| {m['idempotent_turns']}/{m['idempotent_checked_turns']} "
            f"| {len(m['quality']['structural_violations'])} "
            f"| {m['store_encrypted_entries']}/{m['store_entries']} / {m['store_plaintext_sentinel_hits']} |")
    lines.append("\n## Per-task savings\n")
    lines.append("| Mode | Task | Language | Types | Byte saved vs off | Content saved vs off | Rich saved vs off | Tool-stage saved | Facts direct | Facts recoverable | Markers ok | Frozen replays | Prefix exact |")
    lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for mode in MODES:
        for row in report["modes"][mode]["per_task"]:
            lines.append(
                f"| `{mode}` | {row['task']} | {row['language']} | {', '.join(row['types'])} "
                f"| {row['pipeline_byte_saved_vs_off_pct']:.2f}% | {row['pipeline_content_saved_vs_off_pct']:.2f}% | {row['pipeline_rich_saved_vs_off_pct']:.2f}% "
                f"| {row['tool_stage_saved_pct']:.2f}% | {row['facts_direct']} | {row['facts_recoverable']} "
                f"| {row['markers']} | {row['frozen_replays']} | {row['prefix_exact']}/{row['prefix_transitions']} |")
    lines.append("\n## Quality-risk cases (direct-hidden facts)\n")
    for mode in MODES:
        m = report["modes"][mode]
        cases = m["quality"]["direct_hidden_recoverable_cases"]
        unrec = m["quality"]["unrecoverable_cases"]
        lines.append(f"- `{mode}`: direct-hidden recoverable = {len(cases)}; unrecoverable = {len(unrec)}")
        if cases:
            lines.append("  - hidden: " + ", ".join(f"{c['task']}#T{c['turn']}:{c['fact']}" for c in cases))
        if unrec:
            lines.append("  - UNRECOVERABLE: " + ", ".join(f"{c['task']}#T{c['turn']}:{c['fact']}" for c in unrec))
        viol = m["quality"]["structural_violations"]
        if viol:
            lines.append(f"  - structural violations: {json.dumps(viol[:6])}")
        if m["idempotent_failures"]:
            lines.append(f"  - idempotence failures: {json.dumps(m['idempotent_failures'][:6])}")
    (outdir / "offline-summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (outdir / "offline-summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def orchestrator(outdir: pathlib.Path) -> int:
    runs = outdir / "runs"
    if runs.exists():
        shutil.rmtree(runs)
    runs.mkdir(parents=True)
    cells = []
    for task_id in [t.id for t in _workloads().tasks()]:
        for mode in MODES:
            work = runs / task_id / mode
            work.mkdir(parents=True, exist_ok=True)
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            for key in list(env):
                if key.startswith("SUTRA_"):
                    del env[key]
            cmd = [sys.executable, "-B", str(pathlib.Path(__file__).resolve()),
                   "--worker", "--task", task_id, "--mode", mode, "--work", str(work)]
            proc = subprocess.run(cmd, env=env, cwd=str(outdir),
                                  capture_output=True, text=True, timeout=600)
            if proc.returncode != 0:
                print(f"worker failed task={task_id} mode={mode} rc={proc.returncode}", file=sys.stderr)
                print(proc.stdout[-2000:], file=sys.stderr)
                print(proc.stderr[-4000:], file=sys.stderr)
                return 1
            cell = json.loads((work / "cell.json").read_text(encoding="utf-8"))
            cells.append(cell)
            print(f"cell {task_id} {mode}: {cell['elapsed_ms']} ms, "
                  f"tool {cell['tool_stage']['saved_pct']}% saved", flush=True)
    report = aggregate_cells(cells)
    (outdir / "offline-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    write_summary(report, outdir)
    print("wrote", outdir / "offline-report.json")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the offline six-workload four-turn coding matrix.")
    parser.add_argument("--out", default="",
                        help="artifact directory (default: a new temporary directory)")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--task", default="", help=argparse.SUPPRESS)
    parser.add_argument("--mode", default="", help=argparse.SUPPRESS)
    parser.add_argument("--work", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        work = pathlib.Path(args.work)
        work.mkdir(parents=True, exist_ok=True)
        cell = run_cell(args.task, args.mode, work)
        (work / "cell.json").write_text(json.dumps(cell, indent=2), encoding="utf-8")
        return 0
    if args.out:
        outdir = pathlib.Path(args.out)
    else:
        import tempfile
        outdir = pathlib.Path(tempfile.mkdtemp(prefix="sutra-six-workloads-"))
    outdir.mkdir(parents=True, exist_ok=True)
    print(f"output: {outdir}")
    return orchestrator(outdir)


if __name__ == "__main__":
    raise SystemExit(main())
