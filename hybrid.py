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
import hashlib
import json
import logging
import math
import os
import re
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
    for key in ("memory", "memories", "memory_entries"):
        if key in request:
            total += sum(len(s.encode("utf-8"))
                         for s in _strings_in(request[key]))
    return total


def _request_digest(request: object) -> str:
    try:
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()
    except Exception:
        return ""


def _replace_text(value: object, old: str, new: str) -> object:
    if isinstance(value, str):
        return value.replace(old, new) if old in value else value
    if isinstance(value, list):
        return [_replace_text(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_text(item, old, new)
                for key, item in value.items()}
    return value


def _reserved_marker(index: int = 0) -> str:
    """Marker placeholder of the final marker length, unique per pending item."""
    return prompt._host_marker("su_" + f"{index + 1:032x}")


def _request_recovery_ids(request: object) -> set[str]:
    """Collect recovery ids already present anywhere in a request value."""
    found: set[str] = set()
    stack: list[object] = [request]
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            if "sutra:" in value:
                found.update(prompt._recovery_ids(value))
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return found


def _compact_string(value: str, level: str, *, tool: bool) -> tuple[str, int, int]:
    new = (prose.compact_tool_description(value, level=level) if tool
           else prose.compact_instructions(value, level=level))
    if isinstance(new, str) and new != value:
        return new, 1, max(0, len(value.encode("utf-8")) - len(new.encode("utf-8")))
    return value, 0, 0


def _compact_value(value: object, level: str, *, tool: bool = False
                   ) -> tuple[object, int, int]:
    """Return (new_value, changed_segments, bytes_saved).

    Top-level strings and text blocks are compacted; lists and nested
    containers are traversed without changing keys, block types or metadata.
    """
    if isinstance(value, str):
        return _compact_string(value, level, tool=tool)
    if isinstance(value, list):
        out: list[object] = []
        changed = 0
        saved = 0
        for item in value:
            new_item, count, delta = _compact_value(item, level, tool=tool)
            out.append(new_item)
            changed += count
            saved += delta
        if changed:
            return out, changed, saved
        return value, 0, 0
    if isinstance(value, dict):
        out_dict: dict[object, object] | None = None
        changed = 0
        saved = 0
        for key, item in value.items():
            if key == "text" and isinstance(item, str):
                new_item, count, delta = _compact_string(item, level, tool=tool)
            elif isinstance(item, (dict, list)):
                new_item, count, delta = _compact_value(item, level, tool=tool)
            else:
                continue
            if count:
                if out_dict is None:
                    out_dict = dict(value)
                out_dict[key] = new_item
                changed += count
                saved += delta
        if out_dict is None:
            return value, 0, 0
        return out_dict, changed, saved
    return value, 0, 0


def _cap_description(text: str, cap: int) -> str:
    """Cap text at a sentence boundary else word boundary, deterministic."""
    if not isinstance(text, str) or cap <= 0:
        return text
    if len(text.encode("utf-8")) <= cap:
        return text
    raw = text.encode("utf-8")[:cap]
    prefix = raw.decode("utf-8", "ignore")
    if not prefix:
        return text
    for index in range(len(prefix) - 1, -1, -1):
        if prefix[index] in ".!?" and (
                index + 1 == len(prefix) or prefix[index + 1].isspace()):
            candidate = prefix[:index + 1].rstrip()
            if candidate:
                return candidate
    space = prefix.rfind(" ")
    candidate = prefix[:space].rstrip() if space > 0 else prefix.rstrip()
    if not candidate:
        return text
    return candidate if len(candidate.encode("utf-8")) < len(
        text.encode("utf-8")) else text


def _strip_schema_annotations(value: object) -> tuple[object, int]:
    """Remove only ``$schema`` keys recursively from a schema value."""
    if isinstance(value, list):
        out_list: list[object] = []
        changed = 0
        for item in value:
            new_item, count = _strip_schema_annotations(item)
            out_list.append(new_item)
            changed += count
        return out_list, changed
    if isinstance(value, dict):
        out: dict[object, object] = {}
        changed = 0
        for key, item in value.items():
            if key == "$schema":
                changed += 1
                continue
            new_item, count = _strip_schema_annotations(item)
            out[key] = new_item
            changed += count
        return (out, changed) if changed else (value, 0)
    return value, 0


def _schema_json_bytes(value: object) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8"))
    except Exception:
        return 0


def _compact_descriptions(value: object, level: str, *, cap: int = 0
                          ) -> tuple[object, int, int, int]:
    """Compact only string values under a ``description`` key, recursively.

    Returns (new_value, changed_count, bytes_saved, bytes_evaluated). All
    other keys, values, list order and container types are preserved exactly.
    """
    if isinstance(value, list):
        out_list: list[object] = []
        changed = saved = evaluated = 0
        for item in value:
            new_item, count, delta, seen = _compact_descriptions(
                item, level, cap=cap)
            out_list.append(new_item)
            changed += count
            saved += delta
            evaluated += seen
        return (out_list if changed else value), changed, saved, evaluated
    if isinstance(value, dict):
        out_dict: dict[object, object] | None = None
        changed = saved = evaluated = 0
        for key, item in value.items():
            if key == "description" and isinstance(item, str) and item:
                new = prose.compact_tool_description(item, level=level)
                if cap > 0:
                    new = _cap_description(new, cap)
                if (isinstance(new, str) and new != item
                        and len(new.encode("utf-8")) < len(item.encode("utf-8"))):
                    if out_dict is None:
                        out_dict = dict(value)
                    out_dict[key] = new
                    changed += 1
                    saved += len(item.encode("utf-8")) - len(new.encode("utf-8"))
                    evaluated += len(item.encode("utf-8"))
                continue
            if isinstance(item, (dict, list)):
                new_item, count, delta, seen = _compact_descriptions(
                    item, level, cap=cap)
                if count:
                    if out_dict is None:
                        out_dict = dict(value)
                    out_dict[key] = new_item
                    changed += count
                    saved += delta
                    evaluated += seen
        if out_dict is None:
            return value, 0, 0, 0
        return out_dict, changed, saved, evaluated
    return value, 0, 0, 0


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
    top_cap = max(0, int(getattr(hp, "top_description_cap", 0) or 0))
    nested_cap = max(0, int(getattr(hp, "nested_description_cap", 0) or 0))
    strip_schema = bool(getattr(hp, "strip_schema_annotations", True))
    for tool in candidate.get("tools", []):
        if not isinstance(tool, dict):
            continue
        holder = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = holder.get("name") or tool.get("name")
        tool_changed_before = changed
        desc = holder.get("description")
        if isinstance(desc, str) and desc:
            new = prose.compact_tool_description(desc, level=cfg.mode)
            if top_cap > 0:
                new = _cap_description(new, top_cap)
            if (isinstance(new, str) and new != desc
                    and len(new.encode()) < len(desc.encode())):
                holder["description"] = new
                changed += 1
                saved += len(desc.encode()) - len(new.encode())
                evaluated += len(desc.encode())
        owners = [holder]
        if holder is not tool:
            owners.append(tool)
        seen_schemas: set[int] = set()
        for owner in owners:
            for schema_field in ("parameters", "input_schema"):
                if schema_field not in owner:
                    continue
                schema = owner.get(schema_field)
                if not isinstance(schema, (dict, list)):
                    continue
                marker = id(schema)
                if marker in seen_schemas:
                    continue
                seen_schemas.add(marker)
                if strip_schema:
                    before_bytes = _schema_json_bytes(schema)
                    stripped, removed = _strip_schema_annotations(schema)
                    if removed:
                        after_bytes = _schema_json_bytes(stripped)
                        schema = stripped
                        owner[schema_field] = schema
                        changed += removed
                        saved += max(0, before_bytes - after_bytes)
                        evaluated += before_bytes
                new_schema, count, delta, seen = _compact_descriptions(
                    schema, cfg.mode, cap=nested_cap)
                if count:
                    owner[schema_field] = new_schema
                    changed += count
                    saved += delta
                    evaluated += seen
        if changed > tool_changed_before and isinstance(name, str):
            names.append(name)
    if not changed:
        return None, {"layer": "tool_catalog", "name": "tool_catalog",
                      "changed": False, "saved_bytes": 0, "reason": "no description saving"}
    # Schema description text and $schema annotations are compacted without a
    # recovery marker: the schema contract (names, types, enums, required,
    # defaults and order) is unchanged, and only prose/annotations are capped.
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


def _history_cutoff(item_count: int, cfg: config.Config,
                    message_groups: list[int] | None,
                    message_count: int | None) -> int:
    """First position of the protected tail, respecting protocol groups."""
    keep_last = max(0, cfg.prompt_keep_last)
    if message_groups is None:
        return max(0, item_count - keep_last)
    count = message_count if message_count is not None else item_count
    cutoff = count - keep_last
    if cutoff <= 0:
        return 0
    for position, group in enumerate(message_groups):
        if group >= cutoff:
            return position
    return item_count


def _later_text(items: list, index: int) -> str:
    parts: list[str] = []
    for item in items[index + 1:]:
        if isinstance(item, dict):
            for text in _strings_in(item):
                parts.append(text)
    return "\n".join(parts)


def _referenced_by_later(original: str, later: str) -> bool:
    """True when later text cites a recovery id or a name-like token.

    Trailing sentence punctuation is stripped before the distinctive-token
    check so ordinary prose words that end a sentence do not pin a message,
    while dotted filenames remain protected even when a later sentence puts a
    period after them.
    """
    if not later:
        return False
    for rid in prompt._recovery_ids(original):
        if rid in later:
            return True
    for token in prompt._identifiers(original):
        core = token.rstrip(".,;:!?")
        if core and prompt._distinctive(core) and core in later:
            return True
    return False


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


_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE = re.compile(r"^\s*(`{3,}|~{3,})\s*$")
_PREVIEW_NOTICE = (
    f"{prompt.NOTICE_PREFIX} preview; call sutra_restore with the id below "
    "to read the original]"
)
_CITED_MAX_LINES = 12
_CITED_MAX_BYTES = 2_048
_MARKER_MAX_LINES = 4
_MARKER_MAX_BYTES = 1_024
_SALIENT_MAX_BYTES = 2_048


def _preview_fences(lines: list[str]) -> list[tuple[int, int, bool]]:
    """Return (start, end, closed) line ranges for fenced blocks."""
    blocks: list[tuple[int, int, bool]] = []
    index = 0
    count = len(lines)
    while index < count:
        match = _FENCE_OPEN.match(lines[index])
        if not match:
            index += 1
            continue
        marker = match.group(1)
        char = marker[0]
        end = index + 1
        closed = False
        while end < count:
            close = _FENCE_CLOSE.match(lines[end])
            if (close and close.group(1)[0] == char
                    and len(close.group(1)) >= len(marker)):
                closed = True
                break
            end += 1
        if not closed:
            blocks.append((index, count - 1, False))
            break
        blocks.append((index, end, True))
        index = end + 1
    return blocks


def _preview_fence_map(lines: list[str]) -> tuple[
        list[tuple[int, int, bool]], list[int], dict[int, int], dict[int, bool]]:
    fences = _preview_fences(lines)
    fence_of = [-1] * len(lines)
    fence_bytes: dict[int, int] = {}
    fence_closed: dict[int, bool] = {}
    for seg, (start, end, closed) in enumerate(fences):
        fence_bytes[seg] = len(
            "\n".join(lines[start:end + 1]).encode("utf-8"))
        fence_closed[seg] = closed
        for line_index in range(start, end + 1):
            fence_of[line_index] = seg
    return fences, fence_of, fence_bytes, fence_closed


def _preview_cited_indices(lines: list[str], later: str) -> list[int]:
    tokens = {token for token in prompt._identifiers(later)
              if prompt._distinctive(token)} if later else set()
    cores = {token.rstrip(".,;:!?") for token in tokens}
    cores = {token for token in cores if token and prompt._distinctive(token)}
    return [i for i, line in enumerate(lines)
            if cores and any(token in line for token in cores)]


def _fence_allowed(seg: int, fences: list[tuple[int, int, bool]],
                   closed: dict[int, bool], sizes: dict[int, int],
                   budget: int) -> bool:
    return (0 <= seg < len(fences) and closed.get(seg, False)
            and sizes.get(seg, 0) <= budget)


def _add_fence(fences: list[tuple[int, int, bool]], selected: set[int],
               seg: int) -> None:
    start, end, _closed = fences[seg]
    selected.update(range(start, end + 1))


def _preview_edges(lines: list[str], fences: list[tuple[int, int, bool]],
                   fence_of: list[int], sizes: dict[int, int],
                   closed: dict[int, bool], budget: int, head_n: int,
                   tail_n: int) -> set[int]:
    selected: set[int] = set()
    remaining = head_n
    index = 0
    while index < len(lines) and remaining > 0:
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            if (_fence_allowed(seg, fences, closed, sizes, budget)
                    and sizes[seg] + 1 <= remaining):
                _add_fence(fences, selected, seg)
                remaining -= sizes[seg] + 1
            index = end + 1
            continue
        cost = len(lines[index].encode("utf-8")) + 1
        if cost > remaining:
            break
        selected.add(index)
        remaining -= cost
        index += 1
    remaining = tail_n
    index = len(lines) - 1
    while index >= 0 and remaining > 0:
        if index in selected:
            break
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            if (_fence_allowed(seg, fences, closed, sizes, budget)
                    and sizes[seg] + 1 <= remaining):
                _add_fence(fences, selected, seg)
                remaining -= sizes[seg] + 1
            index = start - 1
            continue
        cost = len(lines[index].encode("utf-8")) + 1
        if cost > remaining:
            break
        selected.add(index)
        remaining -= cost
        index -= 1
    return selected


def _preview_add_fences(selected: set[int],
                        fences: list[tuple[int, int, bool]],
                        fence_of: list[int], sizes: dict[int, int],
                        closed: dict[int, bool], budget: int) -> None:
    fence_used = 0
    for start, end, fence_closed in fences:
        seg = fence_of[start]
        if not fence_closed or not _fence_allowed(
                seg, fences, closed, sizes, budget):
            continue
        if all(i in selected for i in range(start, end + 1)):
            fence_used += sizes[seg] + 1
            continue
        cost = sizes[seg] + 1
        if fence_used + cost <= budget:
            _add_fence(fences, selected, seg)
            fence_used += cost


def _preview_add_cited(selected: set[int], lines: list[str],
                       fences: list[tuple[int, int, bool]], fence_of: list[int],
                       sizes: dict[int, int], closed: dict[int, bool],
                       budget: int, cited_indices: list[int]) -> bool:
    cited_count = 0
    cited_used = 0
    for line_index in cited_indices:
        if line_index in selected:
            continue
        seg = fence_of[line_index]
        if seg >= 0:
            if not _fence_allowed(seg, fences, closed, sizes, budget):
                return False
            if cited_count >= _CITED_MAX_LINES:
                continue
            _add_fence(fences, selected, seg)
            cited_count += 1
            cited_used += sizes[seg]
            continue
        line_bytes = len(lines[line_index].encode("utf-8"))
        if (cited_count >= _CITED_MAX_LINES
                or cited_used + line_bytes > _CITED_MAX_BYTES):
            continue
        selected.add(line_index)
        cited_count += 1
        cited_used += line_bytes
    return True


def _preview_add_markers_salient(selected: set[int], lines: list[str],
                                 fences: list[tuple[int, int, bool]],
                                 fence_of: list[int], sizes: dict[int, int],
                                 closed: dict[int, bool], budget: int,
                                 marker_indices: list[int]
                                 ) -> list[str]:
    marker_count = 0
    marker_used = 0
    for line_index in marker_indices:
        if line_index in selected:
            continue
        seg = fence_of[line_index]
        if seg >= 0:
            if _fence_allowed(seg, fences, closed, sizes, budget):
                _add_fence(fences, selected, seg)
            continue
        line_bytes = len(lines[line_index].encode("utf-8"))
        if (marker_count >= _MARKER_MAX_LINES
                or marker_used + line_bytes > _MARKER_MAX_BYTES):
            continue
        selected.add(line_index)
        marker_count += 1
        marker_used += line_bytes

    salient_extra: list[str] = []
    salient_used = 0
    for salient in _salient_middle("\n".join(lines)):
        match_index = None
        for line_index, line in enumerate(lines):
            if line_index in selected or fence_of[line_index] >= 0:
                continue
            stripped = line.strip()
            if stripped[:200] == salient or salient in stripped:
                match_index = line_index
                break
        if match_index is not None:
            line_bytes = len(lines[match_index].encode("utf-8"))
            if salient_used + line_bytes > _SALIENT_MAX_BYTES:
                continue
            selected.add(match_index)
            salient_used += line_bytes
        elif (salient_used + len(salient.encode("utf-8"))
              <= _SALIENT_MAX_BYTES):
            salient_extra.append(salient)
            salient_used += len(salient.encode("utf-8")) + 1
    return salient_extra


def _preview_additions(selected: set[int], lines: list[str],
                       fences: list[tuple[int, int, bool]], fence_of: list[int],
                       sizes: dict[int, int], closed: dict[int, bool],
                       budget: int, cited_indices: list[int],
                       marker_indices: list[int]) -> tuple[set[int], list[str]] | None:
    _preview_add_fences(selected, fences, fence_of, sizes, closed, budget)
    if not _preview_add_cited(
            selected, lines, fences, fence_of, sizes, closed, budget,
            cited_indices):
        return None
    salient_extra = _preview_add_markers_salient(
        selected, lines, fences, fence_of, sizes, closed, budget,
        marker_indices)
    return selected, salient_extra


def _history_preview(text: str, hp, marker: str, *, later: str = "",
                     head: int | None = None,
                     tail: int | None = None) -> str | None:
    """Return a strictly smaller citation-preserving preview, or ``None``.

    Whole lines are selected from the head and tail, the cited distinctive
    lines of later text, existing ``[sutra:`` marker lines and salient lines.
    Complete code fences are kept as a unit; an oversized or unclosed fence is
    omitted so a preview can never split one. The notice and retainer marker
    are always present and only a preview smaller than ``text`` is accepted.
    """
    if not isinstance(text, str) or not text:
        return None
    if prompt.NOTICE_PREFIX in text or "[sutra: elided for this request" in text:
        return None
    if not isinstance(marker, str) or 'id="' not in marker or "\n" in marker:
        return None
    text_bytes = len(text.encode("utf-8"))
    lines = text.splitlines()
    if not lines:
        return None
    fences, fence_of, sizes, closed = _preview_fence_map(lines)
    cited_indices = _preview_cited_indices(lines, later)
    marker_indices = [i for i, line in enumerate(lines) if "[sutra:" in line]
    base_head = max(0, int(head if head is not None else hp.preview_head))
    base_tail = max(0, int(tail if tail is not None else hp.preview_tail))
    fence_budget = max(128, base_head + base_tail)

    # A cited line inside a fence can only stay visible if the whole fence can
    # be kept. Refuse the preview rather than hide the line or split the fence.
    for line_index in cited_indices:
        seg = fence_of[line_index]
        if seg >= 0 and not _fence_allowed(
                seg, fences, closed, sizes, fence_budget):
            return None

    for scale in (1.0, 0.75, 0.5, 0.25, 0.0):
        selected = _preview_edges(
            lines, fences, fence_of, sizes, closed, fence_budget,
            int(base_head * scale), int(base_tail * scale))
        added = _preview_additions(
            selected, lines, fences, fence_of, sizes, closed, fence_budget,
            cited_indices, marker_indices)
        if added is None:
            return None
        selected, salient_extra = added
        ordered = [lines[i] for i in sorted(selected)]
        ordered.extend(salient_extra)
        parts = [_PREVIEW_NOTICE, *ordered, marker]
        preview = "\n".join(parts)
        if (len(preview.encode("utf-8")) < text_bytes
                and 'id="' in preview and prompt.NOTICE_PREFIX in preview):
            return preview
    return None


def _layer_assistant_history(request: dict, cfg: config.Config, hp,
                             retain, *, _message_groups: list[int] | None = None,
                             _message_count: int | None = None,
                             _placeholder_factory=None
                             ) -> tuple[dict | None, dict]:
    candidate = copy.deepcopy(request)
    changed_messages: list[int] = []
    pending_retains: list[tuple[str, str]] = []
    total_saved = 0
    evaluated = 0

    def _next_marker() -> str:
        if _placeholder_factory is not None:
            return _placeholder_factory()
        return _reserved_marker(len(pending_retains))

    def _eligible_position(index: int, item_count: int) -> bool:
        return index < _history_cutoff(
            item_count, cfg, _message_groups, _message_count)

    for key in ("messages", "input"):
        items = candidate.get(key)
        if not isinstance(items, list) or not items:
            continue
        for index in range(len(items)):
            if len(changed_messages) >= max(1, hp.max_history_messages):
                break
            if not _eligible_position(index, len(items)):
                continue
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
            if (prompt.NOTICE_PREFIX in original
                    or "[sutra: elided for this request" in original):
                continue
            later = _later_text(items, index)
            cited = _referenced_by_later(original, later)
            new = prose.compact_text(original, level=cfg.mode)
            preview_marker: str | None = None
            if cited:
                # Cited messages stay recoverable and keep cited lines visible.
                if callable(retain):
                    marker = _next_marker()
                    preview = _history_preview(
                        original, hp, marker, later=later)
                    if (preview is not None
                            and len(preview.encode("utf-8"))
                            < len(original.encode("utf-8"))):
                        new = preview
                        preview_marker = marker
                if preview_marker is None:
                    continue
            elif isinstance(new, str) and callable(retain):
                # Reserve a unique marker of the final marker length now; the
                # store write happens only after the greedy controller selects
                # this candidate and the final floor accepts it.
                marker = _next_marker()
                preview = _history_preview(new, hp, marker, later=later)
                if (preview is not None
                        and len(preview.encode("utf-8"))
                        < len(new.encode("utf-8"))):
                    new = preview
                    preview_marker = marker
                else:
                    fallback = _history_preview(
                        original, hp, marker, later=later)
                    if (fallback is not None
                            and len(fallback.encode("utf-8"))
                            < len(original.encode("utf-8"))):
                        new = fallback
                        preview_marker = marker
            if not isinstance(new, str) or new == original:
                continue
            if len(new.encode("utf-8")) >= len(original.encode("utf-8")):
                continue
            holder[field] = new
            if preview_marker is not None:
                pending_retains.append((preview_marker, original))
            changed_messages.append(index)
            total_saved += len(original.encode("utf-8")) - len(new.encode("utf-8"))
            evaluated += len(original.encode("utf-8"))
        if changed_messages:
            break
    if not changed_messages:
        return None, {"layer": "assistant_history", "name": "assistant_history",
                      "changed": False, "saved_bytes": 0,
                      "reason": "no eligible older assistant message"}
    info: dict[str, object] = {
        "layer": "assistant_history", "name": "assistant_history",
        "changed": True, "saved_bytes": total_saved,
        "evaluated_bytes": max(total_saved, evaluated),
        "reason": f"compacted {len(changed_messages)} older assistant message(s)",
        "messages": changed_messages,
    }
    if pending_retains:
        info["_pending_retains"] = pending_retains
    return candidate, info


def _preview_payload_texts(payload: object) -> list[str]:
    if isinstance(payload, str):
        return [payload]
    if not isinstance(payload, list):
        return []
    texts: list[str] = []
    for part in payload:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            if isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif part.get("type") == "tool_result":
                texts.extend(_preview_payload_texts(part.get("content")))
    return texts


def _preview_rewrite_payload(payload: object, rewrite) -> tuple[object, int]:
    """Rewrite text payload segments while preserving the container shape."""
    if isinstance(payload, str):
        new = rewrite(payload)
        if new is None:
            return payload, 0
        return new, len(payload.encode("utf-8")) - len(new.encode("utf-8"))
    if not isinstance(payload, list):
        return payload, 0
    changed = False
    saved = 0
    parts: list[object] = []
    for part in payload:
        if isinstance(part, str):
            new = rewrite(part)
            if new is not None:
                parts.append(new)
                changed = True
                saved += len(part.encode("utf-8")) - len(new.encode("utf-8"))
            else:
                parts.append(part)
            continue
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            new = rewrite(part["text"])
            if new is not None:
                parts.append({**part, "text": new})
                changed = True
                saved += (len(part["text"].encode("utf-8"))
                          - len(new.encode("utf-8")))
            else:
                parts.append(part)
            continue
        parts.append(part)
    return (parts, saved) if changed else (payload, 0)


def _preview_rewrite_result_item(shape: str, item: dict, rewrite
                                 ) -> tuple[dict, int]:
    """Rewrite one tool-result item, keeping roles, ids, keys and blocks."""
    if shape == "messages":
        if item.get("role") == "tool":
            payload = item.get("content")
            new_payload, saved = _preview_rewrite_payload(payload, rewrite)
            if saved <= 0:
                return item, 0
            return {**item, "content": new_payload}, saved
        content = item.get("content")
        if not isinstance(content, list):
            return item, 0
        changed = False
        saved = 0
        blocks: list[object] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                new_payload, delta = _preview_rewrite_payload(
                    block.get("content"), rewrite)
                if delta > 0:
                    blocks.append({**block, "content": new_payload})
                    changed = True
                    saved += delta
                    continue
            blocks.append(block)
        return ({**item, "content": blocks}, saved) if changed else (item, 0)
    payload = item.get("output")
    new_payload, saved = _preview_rewrite_payload(payload, rewrite)
    if saved <= 0:
        return item, 0
    return {**item, "output": new_payload}, saved


def _layer_tool_history(request: dict, cfg: config.Config, hp, retain, *,
                        _message_groups: list[int] | None = None,
                        _message_count: int | None = None,
                        _placeholder_factory=None
                        ) -> tuple[dict | None, dict]:
    """Trim older tool results the mode's request caps left untouched.

    The first pass reuses ``prompt.prepare`` unchanged, with the profile's
    smaller byte floor, larger message budget and smaller previews. A second
    pass compacts older tool results that prompt stage left unchanged because
    they were cited, dependency-protected or beyond its caps, using the
    citation-preserving preview. It is a no-op unless a retainer is available:
    without retention there is no way to make an untouched host result
    recoverable, and existing caps-only behavior must stay intact.
    """
    layer = "tool_history"
    if not callable(retain):
        return None, {"layer": layer, "name": layer, "changed": False,
                      "saved_bytes": 0,
                      "reason": "retention unavailable for extra tool history"}
    max_messages = max(0, int(getattr(hp, "extra_tool_max_messages", 0) or 0))
    if max_messages <= 0:
        return None, {"layer": layer, "name": layer, "changed": False,
                      "saved_bytes": 0, "reason": "tool-history layer disabled"}
    try:
        prepared = prompt.prepare(
            copy.deepcopy(request),
            keep_last=cfg.prompt_keep_last,
            min_message_bytes=max(
                0, int(getattr(hp, "extra_tool_min_bytes", 0) or 0)),
            min_request_bytes=0,
            max_messages=max_messages,
            head_bytes=max(
                0, int(getattr(hp, "extra_tool_preview_head", 0) or 0)),
            tail_bytes=max(
                0, int(getattr(hp, "extra_tool_preview_tail", 0) or 0)),
            min_saving_percent=0,
            retain=retain,
            _message_groups=_message_groups,
            _message_count=_message_count,
        )
    except Exception as exc:
        return None, {"layer": layer, "name": layer, "changed": False,
                      "saved_bytes": 0,
                      "reason": f"{type(exc).__name__}: {exc}"[:200]}
    candidate = (prepared.request
                 if prepared.changed and isinstance(prepared.request, dict)
                 else copy.deepcopy(request))
    min_bytes = max(0, int(getattr(hp, "extra_tool_min_bytes", 0) or 0))
    head = max(0, int(getattr(hp, "extra_tool_preview_head", 0) or 0))
    tail = max(0, int(getattr(hp, "extra_tool_preview_tail", 0) or 0))
    second_changed: list[int] = []
    pending_retains: list[tuple[str, str]] = []
    first_pass_changed = (set(int(x) for x in prepared.messages
                              if isinstance(x, int))
                          if prepared.changed else set())
    try:
        conversation = prompt._conversation(candidate)
        if conversation is not None:
            shape, items = conversation
            cutoff = _history_cutoff(
                len(items), cfg, _message_groups, _message_count)
            for index, item in enumerate(items):
                if len(second_changed) >= max(1, max_messages):
                    break
                if index >= cutoff or index in first_pass_changed:
                    continue
                if not isinstance(item, dict):
                    continue
                if not prompt._is_result(shape, item):
                    continue
                payload = prompt._payload(shape, item)
                texts = _preview_payload_texts(payload)
                if not texts:
                    continue
                if sum(len(text.encode("utf-8")) for text in texts) < min_bytes:
                    continue
                if any(prompt.NOTICE_PREFIX in text
                       or "[sutra: elided for this request" in text
                       for text in texts):
                    continue
                later = _later_text(items, index)

                def _rewrite(text: str) -> str | None:
                    if not isinstance(text, str) or not text:
                        return None
                    if (prompt.NOTICE_PREFIX in text
                            or "[sutra: elided for this request" in text):
                        return None
                    marker = (_placeholder_factory()
                              if _placeholder_factory is not None
                              else _reserved_marker(len(pending_retains)))
                    preview = _history_preview(
                        text, hp, marker, later=later,
                        head=head if head > 0 else None,
                        tail=tail if tail > 0 else None)
                    if (preview is None
                            or len(preview.encode("utf-8"))
                            >= len(text.encode("utf-8"))):
                        return None
                    pending_retains.append((marker, text))
                    return preview

                new_item, saved_item = _preview_rewrite_result_item(
                    shape, item, _rewrite)
                if saved_item > 0 and new_item is not item:
                    items[index] = new_item
                    second_changed.append(index)
    except Exception as exc:
        return None, {"layer": layer, "name": layer, "changed": False,
                      "saved_bytes": 0,
                      "reason": f"{type(exc).__name__}: {exc}"[:200]}
    if not prepared.changed and not second_changed:
        return None, {"layer": layer, "name": layer, "changed": False,
                      "saved_bytes": 0,
                      "reason": prepared.reason or "no older tool result left"}
    bytes_before = _request_text_bytes(request)
    bytes_after = _request_text_bytes(candidate)
    saved = bytes_before - bytes_after
    if saved <= 0 or _serialized_bytes(candidate) >= _serialized_bytes(request):
        return None, {"layer": layer, "name": layer, "changed": False,
                      "saved_bytes": 0,
                      "reason": "no strictly smaller tool-history candidate"}
    changed_indexes = sorted(set(
        list(prepared.messages if prepared.changed else []) + second_changed))
    evaluated = 0
    for key in ("messages", "input"):
        before_items = request.get(key)
        after_items = candidate.get(key)
        if not isinstance(before_items, list) or not isinstance(after_items, list):
            continue
        for index in changed_indexes:
            if not (0 <= index < len(before_items)
                    and index < len(after_items)):
                continue
            before_item = before_items[index]
            if not isinstance(before_item, dict):
                continue
            if before_item == after_items[index]:
                continue
            evaluated += sum(
                len(text.encode("utf-8")) for text in _strings_in(before_item))
    info: dict[str, object] = {
        "layer": layer, "name": layer, "changed": True,
        "saved_bytes": saved,
        "saved_tokens": max(0, request_tokens(request) - request_tokens(candidate)),
        "evaluated_bytes": max(saved, evaluated),
        "reason": (f"trimmed {prepared.elided if prepared.changed else 0} "
                   f"additional older tool result(s) with tool_history and "
                   f"previewed {len(second_changed)} cited/protected result(s)"),
        "messages": changed_indexes,
        "elided": ((prepared.elided if prepared.changed else 0)
                   + len(second_changed)),
    }
    if pending_retains:
        info["_pending_retains"] = pending_retains
    return candidate, info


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
                        # Unmodeled content (for example a provider-native
                        # structured block) is never overwritten.
                        continue
                    return candidate, {"layer": "policy", "name": "policy",
                                       "changed": True, "saved_bytes": 0,
                                       "reason": "appended policy guidance"}
    if isinstance(candidate.get("messages"), list):
        candidate["messages"].insert(0, {"role": "system", "content": text})
        return candidate, {"layer": "policy", "name": "policy",
                           "changed": True, "saved_bytes": 0,
                           "reason": "inserted policy guidance"}
    if isinstance(candidate.get("input"), list):
        existing = candidate.get("instructions")
        if isinstance(existing, str):
            candidate["instructions"] = existing.rstrip() + "\n\n" + text
        elif existing is None:
            candidate["instructions"] = text
        elif isinstance(existing, list):
            existing.append({"type": "text", "text": text})
        else:
            candidate["input"].insert(0, {"role": "system", "content": text})
        return candidate, {"layer": "policy", "name": "policy",
                           "changed": True, "saved_bytes": 0,
                           "reason": "inserted policy guidance"}
    existing = candidate.get("instructions")
    if isinstance(existing, str):
        candidate["instructions"] = existing.rstrip() + "\n\n" + text
    elif existing is None:
        candidate["instructions"] = text
    elif isinstance(existing, list):
        existing.append({"type": "text", "text": text})
    else:
        return None, {"layer": "policy", "name": "policy", "changed": False,
                      "saved_bytes": 0,
                      "reason": "unmodeled instructions content; not replaced"}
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
        tokenizer_name = str(getattr(cfg, "tokenizer", "") or "") or "byte-estimate"
        baseline = copy.deepcopy(request)
        baseline_digest = _request_digest(baseline)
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
        current = (tool_decision.request
                   if tool_decision.changed and isinstance(tool_decision.request, dict)
                   else baseline)
        hp = cfg.mode_policy.hybrid
        layers = tuple(hp.layers) if hp.enabled else ()
        records: list[dict[str, object]] = []
        applied: set[str] = set()
        extra_messages: list[int] = []
        selected_pending: list[tuple[str, str]] = []
        tool_applied = bool(tool_decision.changed)
        total_output_benefit = 0.0
        total_cache_penalty = 0.0

        if layers:
            reserved_ids = (_request_recovery_ids(baseline)
                            | _request_recovery_ids(current))
            placeholder_counter = [0]

            def _next_placeholder() -> str:
                while True:
                    placeholder_counter[0] += 1
                    marker = _reserved_marker(placeholder_counter[0] - 1)
                    ids = prompt._recovery_ids(marker)
                    if ids and not (ids & reserved_ids):
                        reserved_ids.update(ids)
                        return marker

            layer_fns = {
                "instructions": lambda req: _layer_instructions(req, cfg, hp),
                "tool_catalog": lambda req: _layer_tool_catalog(req, cfg, hp),
                "assistant_history": lambda req: _layer_assistant_history(
                    req, cfg, hp, retain,
                    _message_groups=_message_groups,
                    _message_count=_message_count,
                    _placeholder_factory=_next_placeholder),
                "tool_history": lambda req: _layer_tool_history(
                    req, cfg, hp, retain,
                    _message_groups=_message_groups,
                    _message_count=_message_count,
                    _placeholder_factory=_next_placeholder),
                "memory": lambda req: _layer_memory(req, cfg, hp, retain),
                "policy": lambda req: _layer_policy(req, cfg, hp),
            }
            policy_allowed = bool(inject_policy or hp.policy_inject
                                  or (expected_output_tokens > 0
                                      and output_saving_fraction > 0))
            for _round in range(max(1, int(hp.max_rounds))):
                candidates: list[tuple] = []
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
                        pending_retains = []
                        if isinstance(info, dict):
                            pending_retains = list(
                                info.pop("_pending_retains", []) or [])
                    except Exception as exc:
                        records.append({"layer": layer, "name": layer,
                                        "applied": False, "changed": False,
                                        "saved_bytes": 0, "saved_tokens": 0,
                                        "net_weighted_cost": 0.0,
                                        "cache_penalty": 0.0,
                                        "output_benefit": 0.0,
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
                        rec["output_benefit"] = 0.0
                        records.append(rec)
                        continue
                    before_tokens = request_tokens(current, tokenizer=tokenizer_name)
                    after_tokens = request_tokens(cand, tokenizer=tokenizer_name)
                    before_cost = weighted_cost(
                        input_tokens=before_tokens, restores=restores,
                        retries=retries, weights=w)
                    after_cost = weighted_cost(
                        input_tokens=after_tokens, restores=restores,
                        retries=retries, weights=w)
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
                    rec["output_benefit"] = round(output_benefit, 6)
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
                        candidates.append((net, order, layer, cand, rec,
                                           cache_penalty, output_benefit,
                                           pending_retains))
                if not candidates:
                    break
                candidates.sort(key=lambda item: (-item[0], item[1]))
                (_net, _order, best_layer, best_req, best_rec,
                 best_cpen, best_ob, best_pending) = candidates[0]
                best_rec["applied"] = True
                current = best_req
                applied.add(best_layer)
                total_cache_penalty += best_cpen
                total_output_benefit += best_ob
                if best_pending:
                    selected_pending.extend(best_pending)
                if (best_layer in ("assistant_history", "tool_history")
                        and isinstance(best_rec.get("messages"), list)):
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
        bytes_before = _request_text_bytes(baseline)
        bytes_after = _request_text_bytes(current)
        tokens_before = request_tokens(baseline, tokenizer=tokenizer_name)
        tokens_after = request_tokens(current, tokenizer=tokenizer_name)
        weighted_before = weighted_cost(
            input_tokens=tokens_before, restores=restores,
            retries=retries, weights=w)
        weighted_after = weighted_cost(
            input_tokens=tokens_after, restores=restores,
            retries=retries, weights=w)
        baseline_objective = weighted_before
        final_objective = (weighted_after - total_output_benefit
                           + total_cache_penalty)
        if not final_objective < baseline_objective:
            return prompt.Decision(
                reason=("candidate does not lower weighted cost after output "
                        "benefit and cache penalty"))
        policy_only = not tool_applied and applied == {"policy"}
        floor = (min_saving_percent if min_saving_percent is not None
                 else cfg.prompt_min_saving_percent)
        if floor and bytes_before > 0 and not policy_only:
            pct = 100.0 * (bytes_before - bytes_after) / bytes_before
            if pct < float(floor):
                return prompt.Decision(
                    reason=(f"only {pct:.1f}% of this request could be removed, "
                            f"below the {floor}% floor"))
        if selected_pending:
            placeholder_ids: set[str] = set()
            for placeholder, _original in selected_pending:
                ids = prompt._recovery_ids(placeholder)
                if len(ids) != 1:
                    return prompt.Decision(reason="retention unavailable")
                placeholder_id = next(iter(ids))
                if placeholder_id in placeholder_ids:
                    return prompt.Decision(reason="placeholder collision")
                placeholder_ids.add(placeholder_id)
            replacements: list[tuple[str, str]] = []
            for placeholder, original in selected_pending:
                marker = retain(original) if callable(retain) else None
                if (not isinstance(marker, str)
                        or 'id="' not in marker
                        or len(marker.encode("utf-8"))
                        > len(placeholder.encode("utf-8"))):
                    return prompt.Decision(reason="retention unavailable")
                marker_ids = prompt._recovery_ids(marker)
                if len(marker_ids) != 1 or next(iter(marker_ids)) in placeholder_ids:
                    return prompt.Decision(
                        reason="retained id collides with placeholder")
                replacements.append((placeholder, marker))
            for placeholder, marker in replacements:
                current = _replace_text(current, placeholder, marker)
            bytes_after = _request_text_bytes(current)
            tokens_after = request_tokens(current, tokenizer=tokenizer_name)
            weighted_after = weighted_cost(
                input_tokens=tokens_after, restores=restores,
                retries=retries, weights=w)
            final_objective = (weighted_after - total_output_benefit
                               + total_cache_penalty)
            if not final_objective < baseline_objective:
                return prompt.Decision(
                    reason=("candidate does not lower weighted cost after output "
                            "benefit and cache penalty"))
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
            tokenizer=tokenizer_name,
            weights=w.as_dict(),
            baseline_sha256=baseline_digest,
            output_benefit=round(total_output_benefit, 6),
            cache_penalty=round(total_cache_penalty, 6),
            restores=restores,
            retries=retries,
        )
    except Exception as exc:  # fail open: never break a request
        logger.debug("sutra: hybrid optimizer failed open", exc_info=True)
        return prompt.Decision(reason=f"optimizer error: {type(exc).__name__}")


__all__ = ["CostWeights", "weighted_cost", "request_tokens", "optimize_request"]
