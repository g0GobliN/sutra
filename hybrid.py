"""Request-wide, mode-controlled greedy cost optimizer.

One controller evaluates composable layers over a copy of the outbound provider
request: existing recoverable tool-result trimming, deterministic prose
compaction of system/developer instructions, tool description compaction, older
assistant-history compaction, memory-entry compaction and conditional policy
guidance. Costs are relative token weights (not currency prices); every layer
is preserve-gated or recoverable, the baseline request is never mutated, and
any error fails open to the original request.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
from dataclasses import dataclass

from . import config, policy, prompt, prose

logger = logging.getLogger(__name__)
_WARNED: set[str] = set()


@dataclass(frozen=True)
class CostWeights:
    """Relative token-cost weights, not provider currency prices."""

    uncached_input: float = 1.0
    cached_input: float = 0.1
    cache_write: float = 1.25
    output: float = 5.0
    restore: float = 1.0
    retry: float = 1.0

    def __post_init__(self) -> None:
        for name in ("uncached_input", "cached_input", "cache_write",
                     "output", "restore", "retry"):
            value = getattr(self, name)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(float(value)) or float(value) < 0):
                raise ValueError(f"{name} must be a finite non-negative number")
            object.__setattr__(self, name, float(value))

    def as_dict(self) -> dict[str, float]:
        return {
            "uncached_input": self.uncached_input,
            "cached_input": self.cached_input,
            "cache_write": self.cache_write,
            "output": self.output,
            "restore": self.restore,
            "retry": self.retry,
        }

    @classmethod
    def from_env(cls) -> "CostWeights":
        names = {
            "uncached_input": "SUTRA_COST_WEIGHT_UNCACHED_INPUT",
            "cached_input": "SUTRA_COST_WEIGHT_CACHED_INPUT",
            "cache_write": "SUTRA_COST_WEIGHT_CACHE_WRITE",
            "output": "SUTRA_COST_WEIGHT_OUTPUT",
            "restore": "SUTRA_COST_WEIGHT_RESTORE",
            "retry": "SUTRA_COST_WEIGHT_RETRY",
        }
        values: dict[str, float] = {}
        base = cls()
        for field, env_name in names.items():
            raw = os.environ.get(env_name)
            default = getattr(base, field)
            if raw is None or not str(raw).strip():
                values[field] = default
                continue
            try:
                number = float(str(raw).strip())
                if not math.isfinite(number) or number < 0:
                    raise ValueError
            except (TypeError, ValueError):
                message = (f"{env_name}={raw!r} is not a finite non-negative "
                           f"number; using {default}")
                if message not in _WARNED:
                    _WARNED.add(message)
                    logger.warning("sutra: %s", message)
                number = default
            values[field] = float(number)
        return cls(**values)


def _count(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative int")
    return value


def weighted_cost(*, input_tokens: int, output_tokens: int = 0,
                  cached_input_tokens: int = 0, cache_write_tokens: int = 0,
                  restores: int = 0, retries: int = 0,
                  weights: CostWeights | None = None) -> float:
    """Weighted token cost; cached and cache-write counts are subsets of input."""
    inputs = _count(input_tokens, "input_tokens")
    outputs = _count(output_tokens, "output_tokens")
    cached = _count(cached_input_tokens, "cached_input_tokens")
    written = _count(cache_write_tokens, "cache_write_tokens")
    restores = _count(restores, "restores")
    retries = _count(retries, "retries")
    if cached + written > inputs:
        raise ValueError(
            f"cached_input_tokens + cache_write_tokens exceed input_tokens: "
            f"{cached} + {written} > {inputs}")
    w = weights or CostWeights()
    uncached = inputs - cached - written
    return (uncached * w.uncached_input
            + cached * w.cached_input
            + written * w.cache_write
            + outputs * w.output
            + restores * w.restore
            + retries * w.retry)


def request_tokens(request: object, *, tokenizer: str = "byte-estimate") -> int:
    """Deterministic token estimate for one serialized request."""
    try:
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"))
        return int(config.estimated_tokens(encoded, tokenizer))
    except Exception:
        return 0


def _serialized_bytes(request: object) -> int:
    try:
        return len(json.dumps(request, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8"))
    except Exception:
        return 0


def _strings_in(value: object) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, list):
        for item in value:
            out.extend(_strings_in(item))
    elif isinstance(value, dict):
        for key in ("content", "text", "output", "arguments"):
            if key in value:
                out.extend(_strings_in(value[key]))
    return out


def _request_text_bytes(request: dict) -> int:
    total = 0
    for key in ("system", "instructions"):
        if key in request:
            total += sum(len(s.encode("utf-8")) for s in _strings_in(request[key]))
    tools = request.get("tools")
    if isinstance(tools, list):
        for tool in tools:
            if isinstance(tool, dict):
                desc = tool.get("description")
                if isinstance(tool.get("function"), dict):
                    desc = tool["function"].get("description", desc)
                if isinstance(desc, str):
                    total += len(desc.encode("utf-8"))
    for key in ("messages", "input"):
        items = request.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                total += sum(len(s.encode("utf-8")) for s in _strings_in(item))
    return total


def _compact_value(value: object, level: str, *, tool: bool = False
                   ) -> tuple[object, int, int]:
    """Return (new_value, changed_segments, bytes_saved)."""
    if isinstance(value, str):
        new = (prose.compact_tool_description(value, level=level) if tool
               else prose.compact_instructions(value, level=level))
        if isinstance(new, str) and new != value:
            return new, 1, max(0, len(value.encode("utf-8")) - len(new.encode("utf-8")))
        return value, 0, 0
    if isinstance(value, list):
        out: list[object] = []
        changed = 0
        saved = 0
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                old = item["text"]
                new = (prose.compact_tool_description(old, level=level) if tool
                       else prose.compact_instructions(old, level=level))
                if isinstance(new, str) and new != old:
                    out.append({**item, "text": new})
                    changed += 1
                    saved += max(0, len(old.encode("utf-8")) - len(new.encode("utf-8")))
                else:
                    out.append(item)
            else:
                out.append(item)
        return out, changed, saved
    return value, 0, 0


def _layer_instructions(request: dict, cfg: config.Config, hp) -> tuple[dict | None, dict]:
    candidate = copy.deepcopy(request)
    changed_segments = 0
    saved = 0
    evaluated = 0
    for key in ("system", "instructions"):
        if key in candidate:
            new, count, delta = _compact_value(candidate[key], cfg.mode)
            if count:
                candidate[key] = new
                changed_segments += count
                saved += delta
                evaluated += delta + sum(len(x.encode("utf-8")) for x in _strings_in(new))
    for key in ("messages", "input"):
        items = candidate.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            is_system = item.get("role") in ("system", "developer")
            if key == "input" and item.get("type") == "message":
                is_system = item.get("role") in ("system", "developer")
            if not is_system or "content" not in item:
                continue
            new, count, delta = _compact_value(item.get("content"), cfg.mode)
            if count:
                item["content"] = new
                changed_segments += count
                saved += delta
                evaluated += delta + sum(len(x.encode("utf-8")) for x in _strings_in(new))
    if not changed_segments:
        return None, {"layer": "instructions", "name": "instructions",
                      "changed": False, "saved_bytes": 0, "reason": "no prose saving"}
    return candidate, {"layer": "instructions", "name": "instructions",
                       "changed": True, "saved_bytes": saved,
                       "evaluated_bytes": max(saved, evaluated),
                       "reason": f"compacted {changed_segments} instruction text segment(s)"}


def _layer_tool_catalog(request: dict, cfg: config.Config, hp) -> tuple[dict | None, dict]:
    tools = request.get("tools")
    if not isinstance(tools, list):
        return None, {"layer": "tool_catalog", "name": "tool_catalog",
                      "changed": False, "saved_bytes": 0, "reason": "no tools list"}
    candidate = copy.deepcopy(request)
    changed = 0
    saved = 0
    evaluated = 0
    names: list[str] = []
    for tool in candidate.get("tools", []):
        if not isinstance(tool, dict):
            continue
        holder = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        desc = holder.get("description")
        if not isinstance(desc, str) or not desc:
            continue
        new = prose.compact_tool_description(desc, level=cfg.mode)
        if isinstance(new, str) and new != desc and len(new.encode()) < len(desc.encode()):
            holder["description"] = new
            changed += 1
            saved += len(desc.encode()) - len(new.encode())
            evaluated += len(desc.encode())
            name = holder.get("name") or tool.get("name")
            if isinstance(name, str):
                names.append(name)
    if not changed:
        return None, {"layer": "tool_catalog", "name": "tool_catalog",
                      "changed": False, "saved_bytes": 0, "reason": "no description saving"}
    return candidate, {"layer": "tool_catalog", "name": "tool_catalog",
                       "changed": True, "saved_bytes": saved,
                       "evaluated_bytes": max(saved, evaluated),
                       "reason": f"compacted {changed} description(s)",
                       "tools": names}


def _assistant_text_holder(item: dict) -> tuple[object | None, str | None, object | None]:
    """Return (holder, key, block) identifying one text payload of a message."""
    content = item.get("content")
    if isinstance(content, str) and content:
        return item, "content", None
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str) and block["text"]:
                return block, "text", block
    return None, None, None


def _is_assistant_item(key: str, item: object) -> bool:
    if not isinstance(item, dict):
        return False
    if key == "messages":
        return item.get("role") == "assistant"
    return item.get("role") == "assistant" and item.get("type", "message") == "message"


def _later_text(items: list, index: int) -> str:
    parts: list[str] = []
    for item in items[index + 1:]:
        if isinstance(item, dict):
            for text in _strings_in(item):
                parts.append(text)
    return "\n".join(parts)


def _salient_middle(text: str, limit: int = 10) -> list[str]:
    markers = ("Traceback", "Error", "ERROR", "FAIL", "failed", "assert", "#")
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(m in stripped for m in markers):
            out.append(stripped[:200])
            if len(out) >= limit:
                break
    return out


def _layer_assistant_history(request: dict, cfg: config.Config, hp,
                             retain) -> tuple[dict | None, dict]:
    candidate = copy.deepcopy(request)
    changed_messages: list[int] = []
    total_saved = 0
    evaluated = 0
    for key in ("messages", "input"):
        items = candidate.get(key)
        if not isinstance(items, list) or not items:
            continue
        cutoff = max(0, len(items) - max(0, cfg.prompt_keep_last))
        for index in range(cutoff):
            if len(changed_messages) >= max(1, hp.max_history_messages):
                break
            item = items[index]
            if not _is_assistant_item(key, item):
                continue
            if item.get("tool_calls") or item.get("function_call"):
                continue
            holder, field, block = _assistant_text_holder(item)
            if holder is None or field is None:
                continue
            original = holder[field]
            if len(original.encode("utf-8")) < hp.history_min_bytes:
                continue
            later = _later_text(items, index)
            if later:
                ids = prompt._recovery_ids(original)
                if any(rid in later for rid in ids):
                    continue
                toks = prompt._identifiers(original)
                if any(prompt._distinctive(tok) and tok in later for tok in toks):
                    continue
            new = prose.compact_text(original, level=cfg.mode)
            elided = False
            if (isinstance(new, str) and len(new.encode("utf-8")) >= hp.history_min_bytes
                    and callable(retain) and "```" not in new and "~~~" not in new):
                marker = retain(original)
                if isinstance(marker, str) and 'id="' in marker:
                    head = new[:max(0, hp.preview_head)]
                    tail = new[-hp.preview_tail:] if hp.preview_tail > 0 else ""
                    middle = new[len(head): len(new) - len(tail) if tail else len(new)]
                    salient = _salient_middle(middle)
                    parts = [head, *salient, marker]
                    if tail:
                        parts.append(tail)
                    preview = "\n".join(part for part in parts if part)
                    if len(preview.encode("utf-8")) < len(new.encode("utf-8")):
                        new = preview
                        elided = True
            if not isinstance(new, str) or new == original:
                continue
            if len(new.encode("utf-8")) >= len(original.encode("utf-8")):
                continue
            holder[field] = new
            changed_messages.append(index)
            total_saved += len(original.encode("utf-8")) - len(new.encode("utf-8"))
            evaluated += len(original.encode("utf-8"))
            if elided:
                # marker already references the retained original; count once
                pass
        if changed_messages:
            break
    if not changed_messages:
        return None, {"layer": "assistant_history", "name": "assistant_history",
                      "changed": False, "saved_bytes": 0,
                      "reason": "no eligible older assistant message"}
    return candidate, {"layer": "assistant_history", "name": "assistant_history",
                       "changed": True, "saved_bytes": total_saved,
                       "evaluated_bytes": max(total_saved, evaluated),
                       "reason": f"compacted {len(changed_messages)} older assistant message(s)",
                       "messages": changed_messages}


def _layer_memory(request: dict, cfg: config.Config, hp, retain) -> tuple[dict | None, dict]:
    candidate = copy.deepcopy(request)
    limit = max(1, hp.max_history_messages)
    changed = 0
    saved = 0
    evaluated = 0
    for key in ("memory", "memories", "memory_entries"):
        entries = candidate.get(key)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries[:limit]):
            if isinstance(entry, str):
                new = prose.compact_text(entry, level=cfg.mode)
                if new != entry:
                    entries[index] = new
                    changed += 1
                    saved += len(entry.encode()) - len(new.encode())
                    evaluated += len(entry.encode())
            elif isinstance(entry, dict):
                for field in ("content", "text"):
                    value = entry.get(field)
                    if isinstance(value, str):
                        new = prose.compact_text(value, level=cfg.mode)
                        if new != value:
                            entry[field] = new
                            changed += 1
                            saved += len(value.encode()) - len(new.encode())
                            evaluated += len(value.encode())
    for key in ("messages", "input"):
        items = candidate.get(key)
        if not isinstance(items, list):
            continue
        count = 0
        for item in items:
            if count >= limit:
                break
            if not isinstance(item, dict) or item.get("role") != "memory":
                continue
            holder, field, _block = _assistant_text_holder(item)
            if holder is None or field is None:
                continue
            original = holder[field]
            new = prose.compact_text(original, level=cfg.mode)
            if new != original:
                holder[field] = new
                changed += 1
                saved += len(original.encode()) - len(new.encode())
                evaluated += len(original.encode())
                count += 1
    if not changed:
        return None, {"layer": "memory", "name": "memory", "changed": False,
                      "saved_bytes": 0, "reason": "no memory saving"}
    return candidate, {"layer": "memory", "name": "memory", "changed": True,
                       "saved_bytes": saved,
                       "evaluated_bytes": max(saved, evaluated),
                       "reason": f"compacted {changed} memory entr(ies)"}


def _request_contains(request: dict, needle: str) -> bool:
    for key in ("system", "instructions"):
        if any(needle in s for s in _strings_in(request.get(key))):
            return True
    for key in ("messages", "input"):
        items = request.get(key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("role") in ("system", "developer"):
                    if any(needle in s for s in _strings_in(item.get("content"))):
                        return True
    return False


def _layer_policy(request: dict, cfg: config.Config, hp) -> tuple[dict | None, dict]:
    text = policy.section(cfg)
    if not isinstance(text, str) or not text.strip():
        return None, {"layer": "policy", "name": "policy", "changed": False,
                      "saved_bytes": 0, "reason": "no policy text in this mode"}
    if _request_contains(request, "SUTRA cost policy"):
        return None, {"layer": "policy", "name": "policy", "changed": False,
                      "saved_bytes": 0, "reason": "policy already present"}
    candidate = copy.deepcopy(request)
    # Prefer top-level system/instructions, then first system message, then create one.
    for key in ("instructions", "system"):
        if isinstance(candidate.get(key), str) and candidate[key].strip():
            candidate[key] = candidate[key].rstrip() + "\n\n" + text
            return candidate, {"layer": "policy", "name": "policy",
                               "changed": True, "saved_bytes": 0,
                               "reason": "appended policy guidance"}
        if isinstance(candidate.get(key), list):
            for block in candidate[key]:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    block["text"] = block["text"].rstrip() + "\n\n" + text
                    return candidate, {"layer": "policy", "name": "policy",
                                       "changed": True, "saved_bytes": 0,
                                       "reason": "appended policy guidance"}
            candidate[key].append({"type": "text", "text": text})
            return candidate, {"layer": "policy", "name": "policy",
                               "changed": True, "saved_bytes": 0,
                               "reason": "appended policy guidance"}
    for key in ("messages", "input"):
        items = candidate.get(key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("role") in ("system", "developer"):
                    content = item.get("content")
                    if isinstance(content, str):
                        item["content"] = content.rstrip() + "\n\n" + text
                    elif isinstance(content, list):
                        content.append({"type": "text", "text": text})
                    else:
                        item["content"] = text
                    return candidate, {"layer": "policy", "name": "policy",
                                       "changed": True, "saved_bytes": 0,
                                       "reason": "appended policy guidance"}
    if isinstance(candidate.get("messages"), list):
        candidate["messages"].insert(0, {"role": "system", "content": text})
    elif isinstance(candidate.get("input"), list):
        candidate.setdefault("instructions", text)
    else:
        candidate["instructions"] = text
    return candidate, {"layer": "policy", "name": "policy", "changed": True,
                       "saved_bytes": 0, "reason": "inserted policy guidance"}


def optimize_request(request: dict, *, cfg: config.Config | None = None,
                     retain=None, weights: CostWeights | None = None,
                     cached_prefix_tokens: int = 0,
                     expected_output_tokens: int = 0,
                     output_saving_fraction: float = 0.0,
                     expected_output_confidence: float = 1.0,
                     restores: int = 0, retries: int = 0,
                     min_saving_percent: int | None = None,
                     inject_policy: bool = False,
                     _message_groups: list[int] | None = None,
                     _message_count: int | None = None) -> prompt.Decision:
    """Run the configured hybrid optimization over one request; fail open."""
    try:
        if not isinstance(request, dict):
            return prompt.Decision(reason="the request is not a mapping")
        cfg = cfg or config.resolve()
        if not cfg.enabled or not cfg.prompt_enabled or cfg.mode == "off":
            return prompt.Decision(reason="the request stage is disabled")
        w = weights or CostWeights.from_env()
        baseline = copy.deepcopy(request)
        tool_decision = prompt.prepare(
            copy.deepcopy(baseline),
            keep_last=cfg.prompt_keep_last,
            min_message_bytes=cfg.prompt_min_message_bytes,
            min_request_bytes=cfg.prompt_min_request_bytes,
            max_messages=cfg.prompt_max_messages,
            head_bytes=cfg.prompt_preview_head if cfg.prompt_preview else 0,
            tail_bytes=cfg.prompt_preview_tail if cfg.prompt_preview else 0,
            min_saving_percent=0,
            retain=retain,
            _message_groups=_message_groups,
            _message_count=_message_count,
        )
        current = tool_decision.request if tool_decision.changed and isinstance(tool_decision.request, dict) else baseline
        hp = cfg.mode_policy.hybrid
        layers = tuple(hp.layers) if hp.enabled else ()
        records: list[dict[str, object]] = []
        applied: set[str] = set()
        extra_messages: list[int] = []
        tool_applied = bool(tool_decision.changed)

        if layers:
            layer_fns = {
                "instructions": lambda req: _layer_instructions(req, cfg, hp),
                "tool_catalog": lambda req: _layer_tool_catalog(req, cfg, hp),
                "assistant_history": lambda req: _layer_assistant_history(req, cfg, hp, retain),
                "memory": lambda req: _layer_memory(req, cfg, hp, retain),
                "policy": lambda req: _layer_policy(req, cfg, hp),
            }
            policy_allowed = bool(inject_policy or hp.policy_inject
                                  or (expected_output_tokens > 0 and output_saving_fraction > 0))
            for _round in range(max(len(layers), int(hp.max_rounds))):
                candidates: list[tuple[float, int, str, dict, dict]] = []
                for order, layer in enumerate(layers):
                    if layer in applied:
                        continue
                    if layer == "policy" and not policy_allowed:
                        continue
                    fn = layer_fns.get(layer)
                    if fn is None:
                        continue
                    try:
                        cand, info = fn(current)
                    except Exception as exc:
                        records.append({"layer": layer, "name": layer,
                                        "applied": False, "changed": False,
                                        "saved_bytes": 0, "saved_tokens": 0,
                                        "net_weighted_cost": 0.0,
                                        "cache_penalty": 0.0,
                                        "reason": f"{type(exc).__name__}: {exc}"[:200]})
                        continue
                    if cand is None or not info.get("changed"):
                        rec = dict(info)
                        rec.setdefault("layer", layer)
                        rec.setdefault("name", layer)
                        rec["applied"] = False
                        rec["saved_tokens"] = 0
                        rec["net_weighted_cost"] = 0.0
                        rec["cache_penalty"] = 0.0
                        records.append(rec)
                        continue
                    before_tokens = request_tokens(current)
                    after_tokens = request_tokens(cand)
                    before_cost = weighted_cost(input_tokens=before_tokens, weights=w)
                    after_cost = weighted_cost(input_tokens=after_tokens, weights=w)
                    changed_now = cand != current
                    cache_penalty = 0.0
                    if changed_now and cached_prefix_tokens > 0 and hp.cache_guard:
                        cache_penalty = float(cached_prefix_tokens) * max(
                            0.0, w.cache_write - w.cached_input)
                    output_benefit = 0.0
                    if layer == "policy":
                        output_benefit = (max(0, expected_output_tokens)
                                          * max(0.0, output_saving_fraction)
                                          * max(0.0, min(1.0, expected_output_confidence))
                                          * w.output)
                    net = before_cost - (after_cost + cache_penalty - output_benefit)
                    saved_bytes = int(info.get("saved_bytes") or 0)
                    before_bytes = _request_text_bytes(current)
                    evaluated_bytes = int(info.get("evaluated_bytes") or before_bytes or 0)
                    ratio = (saved_bytes / evaluated_bytes) if evaluated_bytes else 0.0
                    rec = dict(info)
                    rec["layer"] = layer
                    rec["name"] = layer
                    rec["applied"] = False
                    rec["saved_bytes"] = saved_bytes
                    rec["saved_tokens"] = max(0, before_tokens - after_tokens)
                    rec["net_weighted_cost"] = round(net, 6)
                    rec["cache_penalty"] = round(cache_penalty, 6)
                    records.append(rec)
                    ok = net > 0
                    if layer != "policy":
                        ok = ok and after_tokens <= before_tokens
                        ok = ok and _serialized_bytes(cand) <= _serialized_bytes(current)
                        ok = ok and saved_bytes >= hp.min_layer_bytes
                        ok = ok and (ratio >= hp.min_layer_ratio or before_bytes < 32)
                    else:
                        ok = ok and changed_now
                    if ok:
                        candidates.append((net, order, layer, cand, rec))
                if not candidates:
                    break
                candidates.sort(key=lambda item: (-item[0], item[1]))
                _net, _order, best_layer, best_req, best_rec = candidates[0]
                best_rec["applied"] = True
                current = best_req
                applied.add(best_layer)
                if best_layer == "assistant_history" and isinstance(best_rec.get("messages"), list):
                    extra_messages.extend(int(x) for x in best_rec["messages"]
                                          if isinstance(x, int))
        # Determine final change and byte accounting.
        changed = bool(tool_applied or applied)
        if not changed or current == baseline:
            reasons = [str(r.get("reason") or "") for r in records
                       if not r.get("applied") and r.get("reason")]
            reason = tool_decision.reason if tool_applied else (
                reasons[0] if reasons else "no layer produced a net positive validated saving")
            return prompt.Decision(reason=reason)
        if tool_applied and not applied:
            bytes_before = tool_decision.bytes_before
            bytes_after = tool_decision.bytes_after
        else:
            bytes_before = _request_text_bytes(baseline)
            bytes_after = _request_text_bytes(current)
        floor = (min_saving_percent if min_saving_percent is not None
                 else cfg.prompt_min_saving_percent)
        if floor and bytes_before > 0:
            pct = 100.0 * (bytes_before - bytes_after) / bytes_before
            if pct < float(floor):
                return prompt.Decision(
                    reason=(f"only {pct:.1f}% of this request could be removed, "
                            f"below the {floor}% floor"))
        tokens_before = request_tokens(baseline)
        tokens_after = request_tokens(current)
        weighted_before = weighted_cost(input_tokens=tokens_before, weights=w)
        weighted_after = weighted_cost(input_tokens=tokens_after, weights=w)
        parts: list[str] = []
        if tool_applied and tool_decision.reason:
            parts.append(tool_decision.reason)
        if applied:
            parts.append("hybrid layers: " + ", ".join(sorted(applied)))
        messages = list(tool_decision.messages) if tool_applied else []
        messages = sorted(set(messages + extra_messages))
        elided = (tool_decision.elided if tool_applied else 0) + len(extra_messages)
        return prompt.Decision(
            request=current,
            elided=elided,
            bytes_before=bytes_before,
            bytes_after=bytes_after,
            reason="; ".join(parts) + "; originals still in the session and in the store",
            messages=messages,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            weighted_before=round(weighted_before, 6),
            weighted_after=round(weighted_after, 6),
            layers=records,
        )
    except Exception as exc:  # fail open: never break a request
        logger.debug("sutra: hybrid optimizer failed open", exc_info=True)
        return prompt.Decision(reason=f"optimizer error: {type(exc).__name__}")


__all__ = ["CostWeights", "weighted_cost", "request_tokens", "optimize_request"]
