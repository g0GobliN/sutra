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
import logging
import math
import os
import re
import secrets
from dataclasses import dataclass

from . import cache_state as _cache_state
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


def _native_engine_helper(name: str):
    """The required compiled helper on engine-rs."""
    from . import engine

    binding = engine._RUST_PATCH
    fn = getattr(binding, name, None)
    if fn is None:
        raise RuntimeError(
            f"sutra requires the engine-rs native helper {name!r}; "
            "reinstall a supported native wheel")
    return fn


def request_tokens(request: object, *, tokenizer: str = "byte-estimate") -> int:
    """Deterministic token estimate for one serialized request."""
    try:
        name = tokenizer or config.DEFAULT_TOKENIZER
        if name not in config.TOKENIZERS:
            name = config.DEFAULT_TOKENIZER
        if name == "tiktoken":
            try:
                import tiktoken  # noqa: F401  (exact count path below)
            except ImportError:
                name = "byte-estimate"
        if name == "byte-estimate":
            size = _native_engine_helper("canonical_json_len")(request)
            if size is None:
                return 0
            step = config.BYTES_PER_TOKEN_ESTIMATE
            return (int(size) + step - 1) // step
        encoded = _native_engine_helper("canonical_json_text")(request)
        if encoded is None:
            return 0
        return int(config.estimated_tokens(str(encoded), tokenizer))
    except Exception:
        return 0


def _serialized_bytes(request: object) -> int:
    try:
        size = _native_engine_helper("canonical_json_len")(request)
        return 0 if size is None else int(size)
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
        digest = _native_engine_helper("canonical_json_sha256")(request)
        return "" if digest is None else str(digest)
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
    """Opaque marker placeholder of final marker length for a pending item."""
    del index
    return prompt._host_marker("su_" + secrets.token_hex(16))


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
        size = _native_engine_helper("canonical_json_len")(value)
        return 0 if size is None else int(size)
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


def _instruction_directive_priority(line: str) -> int | None:
    """Return 0 for headings/hard directives, 1 for softer directives."""
    if not isinstance(line, str) or not line.strip():
        return None
    if _HEADING_RE.match(line):
        return 0
    if _HARD_DIRECTIVE_RE.search(line):
        return 0
    if _SOFT_DIRECTIVE_RE.search(line):
        return 1
    return None


def _is_instruction_directive(line: str) -> bool:
    return _instruction_directive_priority(line) is not None


def _instruction_select_edges(
        lines: list[str], fences: list[tuple[int, int, bool]],
        fence_of: list[int], sizes: dict[int, int], closed: dict[int, bool],
        head_bytes: int, tail_bytes: int, fence_cap: int) -> set[int]:
    selected: set[int] = set()
    remaining = head_bytes
    index = 0
    while index < len(lines) and remaining > 0:
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            size = sizes[seg]
            if (closed.get(seg, False) and fence_cap > 0
                    and size <= fence_cap and size + 1 <= remaining):
                selected.update(range(start, end + 1))
                remaining -= size + 1
                index = end + 1
                continue
            break
        cost = len(lines[index].encode("utf-8")) + 1
        if cost > remaining:
            break
        selected.add(index)
        remaining -= cost
        index += 1

    remaining = tail_bytes
    index = len(lines) - 1
    while index >= 0 and remaining > 0:
        if index in selected:
            break
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            if any(i in selected for i in range(start, end + 1)):
                break
            size = sizes[seg]
            if (closed.get(seg, False) and fence_cap > 0
                    and size <= fence_cap and size + 1 <= remaining):
                selected.update(range(start, end + 1))
                remaining -= size + 1
                index = start - 1
                continue
            break
        cost = len(lines[index].encode("utf-8")) + 1
        if cost > remaining:
            break
        selected.add(index)
        remaining -= cost
        index -= 1
    return selected


def _instruction_select_directives(
        lines: list[str], fences: list[tuple[int, int, bool]],
        fence_of: list[int], sizes: dict[int, int], closed: dict[int, bool],
        fence_cap: int, directive_budget: int, selected: set[int]) -> None:
    """Select directive lines/fence blocks once, hard directives first.

    Each fence segment is inspected once so a large unselected fence stays
    linear in total line count.
    """
    if directive_budget <= 0:
        return
    selected_segments = {fence_of[index] for index in selected
                         if fence_of[index] >= 0}
    candidates: list[tuple[int, int, int, str, int]] = []
    index = 0
    while index < len(lines):
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            if seg in selected_segments:
                index = end + 1
                continue
            if closed.get(seg, False) and fence_cap > 0 and sizes[seg] <= fence_cap:
                priority: int | None = None
                for line_index in range(start, end + 1):
                    found = _instruction_directive_priority(lines[line_index])
                    if found is not None and (priority is None or found < priority):
                        priority = found
                if priority is not None:
                    candidates.append((priority, start, sizes[seg] + 1,
                                       "fence", seg))
            index = end + 1
            continue
        if index not in selected:
            priority = _instruction_directive_priority(lines[index])
            if priority is not None:
                cost = len(lines[index].encode("utf-8")) + 1
                candidates.append((priority, index, cost, "line", index))
        index += 1
    candidates.sort(key=lambda item: (item[0], item[1]))
    used = 0
    for _priority, _position, cost, kind, ref in candidates:
        if used + cost > directive_budget:
            continue
        if kind == "fence":
            start, end, _closed = fences[ref]
            selected.update(range(start, end + 1))
        else:
            selected.add(ref)
        used += cost


def _instruction_preview(text: str, hp, marker: str) -> str | None:
    """Return a strictly smaller recoverable instruction preview, or ``None``."""
    if not isinstance(text, str) or not text:
        return None
    if _is_preview_text(text):
        return None
    if not isinstance(marker, str) or 'id="' not in marker or "\n" in marker:
        return None
    lines = text.splitlines()
    if not lines:
        return None
    text_bytes = len(text.encode("utf-8"))
    fences, fence_of, sizes, closed = _preview_fence_map(lines)
    head_bytes = max(0, int(getattr(hp, "instruction_preview_head", 0) or 0))
    tail_bytes = max(0, int(getattr(hp, "instruction_preview_tail", 0) or 0))
    fence_cap = max(
        0, int(getattr(hp, "instruction_preview_fence_bytes", 0) or 0))
    selected = _instruction_select_edges(
        lines, fences, fence_of, sizes, closed, head_bytes, tail_bytes,
        fence_cap)
    if (bool(getattr(hp, "instruction_preview_directives", False))
            and int(getattr(hp, "instruction_preview_directive_bytes", 0)
                    or 0) > 0):
        _instruction_select_directives(
            lines, fences, fence_of, sizes, closed, fence_cap,
            int(getattr(hp, "instruction_preview_directive_bytes", 0) or 0),
            selected)
    if not selected:
        return None
    ordered = [lines[i] for i in sorted(selected)]
    if any(not is_closed for _start, _end, is_closed
           in _preview_fences(ordered)):
        return None
    preview = _compose_preview(
        _INSTRUCTION_PREVIEW_NOTICE, ordered, [marker], merge_marker=True)
    if (len(preview.encode("utf-8")) >= text_bytes
            or 'id="' not in preview or prompt.NOTICE_PREFIX not in preview
            or not _marker_present(marker, preview)):
        return None
    return preview


def _rewrite_instruction_text(
        value: str, cfg: config.Config, hp, *,
        retain_available: bool, placeholder_factory,
        pending_retains: list[tuple[str, str]]
) -> tuple[object, int, int, int]:
    if not value or _is_preview_text(value):
        return value, 0, 0, 0
    old_bytes = len(value.encode("utf-8"))
    prose_new = prose.compact_instructions(value, level=cfg.mode)
    if retain_available and bool(getattr(hp, "instruction_preview", False)):
        marker = (placeholder_factory()
                  if placeholder_factory is not None
                  else _reserved_marker(len(pending_retains)))
        preview = _instruction_preview(value, hp, marker)
        if (preview is not None
                and len(preview.encode("utf-8")) < old_bytes):
            pending_retains.append((marker, value))
            return (preview, 1, old_bytes - len(preview.encode("utf-8")),
                    old_bytes)
        if (isinstance(prose_new, str) and prose_new != value
                and len(prose_new.encode("utf-8")) < old_bytes):
            # Preview the compacted prose too, so a segment that first
            # compacts and only then fits a preview settles in one pass.
            compacted_preview = _instruction_preview(
                prose_new, hp, marker)
            if (compacted_preview is not None
                    and len(compacted_preview.encode("utf-8"))
                    < old_bytes):
                pending_retains.append((marker, value))
                return (compacted_preview, 1,
                        old_bytes
                        - len(compacted_preview.encode("utf-8")),
                        old_bytes)
    if (isinstance(prose_new, str) and prose_new != value
            and len(prose_new.encode("utf-8")) < old_bytes):
        new_bytes = len(prose_new.encode("utf-8"))
        return prose_new, 1, old_bytes - new_bytes, old_bytes
    return value, 0, 0, 0


def _rewrite_instruction_value(
        value: object, cfg: config.Config, hp, *,
        retain_available: bool, placeholder_factory,
        pending_retains: list[tuple[str, str]]
) -> tuple[object, int, int, int]:
    if isinstance(value, str):
        if policy.MARKER in value:
            prefix, protected = policy.split_protected_text(value)
            if not prefix:
                return value, 0, 0, 0
            new_prefix, _count, _delta, _seen = _rewrite_instruction_text(
                prefix, cfg, hp, retain_available=retain_available,
                placeholder_factory=placeholder_factory,
                pending_retains=pending_retains)
            if not isinstance(new_prefix, str) or new_prefix == prefix:
                return value, 0, 0, 0
            base = new_prefix.rstrip()
            new_value = (base + "\n\n" + protected) if base else protected
            if new_value == value:
                return value, 0, 0, 0
            old_bytes = len(value.encode("utf-8"))
            new_bytes = len(new_value.encode("utf-8"))
            if new_bytes >= old_bytes:
                if len(pending_retains):
                    pending_retains.pop()
                return value, 0, 0, 0
            return new_value, 1, old_bytes - new_bytes, old_bytes
        return _rewrite_instruction_text(
            value, cfg, hp, retain_available=retain_available,
            placeholder_factory=placeholder_factory,
            pending_retains=pending_retains)
    if isinstance(value, list):
        out_list: list[object] = []
        changed = saved = evaluated = 0
        for item in value:
            new_item, count, delta, seen = _rewrite_instruction_value(
                item, cfg, hp, retain_available=retain_available,
                placeholder_factory=placeholder_factory,
                pending_retains=pending_retains)
            out_list.append(new_item)
            changed += count
            saved += delta
            evaluated += seen
        if changed:
            return out_list, changed, saved, evaluated
        return value, 0, 0, 0
    if isinstance(value, dict):
        out_dict: dict[object, object] | None = None
        changed = saved = evaluated = 0
        for key, item in value.items():
            if key == "text" and isinstance(item, str):
                new_item, count, delta, seen = _rewrite_instruction_value(
                    item, cfg, hp, retain_available=retain_available,
                    placeholder_factory=placeholder_factory,
                    pending_retains=pending_retains)
            elif isinstance(item, (dict, list)):
                new_item, count, delta, seen = _rewrite_instruction_value(
                    item, cfg, hp, retain_available=retain_available,
                    placeholder_factory=placeholder_factory,
                    pending_retains=pending_retains)
            else:
                continue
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


def _layer_instructions(request: dict, cfg: config.Config, hp,
                        retain=None, *, _placeholder_factory=None
                        ) -> tuple[dict | None, dict]:
    candidate = copy.deepcopy(request)
    changed_segments = 0
    saved = 0
    evaluated = 0
    pending_retains: list[tuple[str, str]] = []
    retain_available = callable(retain)
    for key in ("system", "instructions"):
        if key in candidate:
            new, count, delta, seen = _rewrite_instruction_value(
                candidate[key], cfg, hp, retain_available=retain_available,
                placeholder_factory=_placeholder_factory,
                pending_retains=pending_retains)
            if count:
                candidate[key] = new
                changed_segments += count
                saved += delta
                evaluated += seen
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
            new, count, delta, seen = _rewrite_instruction_value(
                item.get("content"), cfg, hp,
                retain_available=retain_available,
                placeholder_factory=_placeholder_factory,
                pending_retains=pending_retains)
            if count:
                item["content"] = new
                changed_segments += count
                saved += delta
                evaluated += seen
    if not changed_segments:
        return None, {"layer": "instructions", "name": "instructions",
                      "changed": False, "saved_bytes": 0, "reason": "no prose saving"}
    info: dict[str, object] = {
        "layer": "instructions", "name": "instructions",
        "changed": True, "saved_bytes": saved,
        "evaluated_bytes": max(saved, evaluated),
        "reason": f"compacted {changed_segments} instruction text segment(s)",
    }
    if pending_retains:
        info["_pending_retains"] = pending_retains
    return candidate, info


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


def _spoken_content(shape: str, item: object) -> list[str]:
    """Text a later user or assistant message actually says.

    Tool results and assistant tool-call arguments are excluded: a result that
    prints a path or id mentions it without depending on the payload that
    produced it, and a tool call's arguments are not conversational citation.
    """
    if not isinstance(item, dict):
        return []
    if shape == prompt.MESSAGES_KEY:
        if item.get("role") not in ("user", "assistant"):
            return []
        content = item.get("content")
    elif shape == prompt.INPUT_KEY:
        if item.get("type", "message") != "message":
            return []
        if item.get("role") not in ("user", "assistant"):
            return []
        content = item.get("content")
    else:
        return []
    if isinstance(content, str):
        return [content] if content else []
    if not isinstance(content, list):
        return []
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            if block:
                parts.append(block)
        elif isinstance(block, dict):
            if block.get("type") == "tool_result":
                continue
            text = block.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    return parts


def _later_text(items: list, index: int, shape: str | None = None) -> str:
    if shape is None:
        shape = (
            prompt.INPUT_KEY
            if any(isinstance(item, dict) and item.get("type") for item in items)
            else prompt.MESSAGES_KEY
        )
    parts: list[str] = []
    for item in items[index + 1:]:
        parts.extend(_spoken_content(shape, item))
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
_PREVIEW_NOTICE = f"{prompt.NOTICE_PREFIX} restore id below]"
_INSTRUCTION_PREVIEW_NOTICE = (
    f"{prompt.NOTICE_PREFIX} instructions; restore id below]"
)


def _combined_marker(marker: str, *, instructions: bool = False) -> str | None:
    return prompt._combined_preview_marker(marker, instructions=instructions)


def _compose_preview(notice: str, ordered: list[str], markers: list[str],
                     *, merge_marker: bool = False) -> str:
    if len(markers) == 1:
        marker = markers[0]
        if marker.startswith(prompt.NOTICE_PREFIX):
            return "\n".join([marker, *ordered])
        if merge_marker:
            combined = _combined_marker(
                marker, instructions=(notice == _INSTRUCTION_PREVIEW_NOTICE))
            if combined is not None:
                return "\n".join([combined, *ordered])
    return "\n".join([notice, *ordered, *markers])


def _preview_header(notice: str, markers: list[str],
                    *, merge_marker: bool = False) -> list[str]:
    if len(markers) == 1:
        marker = markers[0]
        if marker.startswith(prompt.NOTICE_PREFIX):
            return [marker]
        if merge_marker:
            combined = _combined_marker(
                marker, instructions=(notice == _INSTRUCTION_PREVIEW_NOTICE))
            if combined is not None:
                return [combined]
    return [notice, *markers]


def _preview_overhead(notice: str, markers: list[str],
                      *, merge_marker: bool = False) -> int:
    header = _preview_header(notice, markers, merge_marker=merge_marker)
    if len(header) == 1 and header[0] != notice:
        return _utf8_size(header[0])
    if len(markers) == 1 and markers[0].startswith(prompt.NOTICE_PREFIX):
        return _utf8_size(markers[0])
    return (_utf8_size(notice)
            + sum(_utf8_size(marker) for marker in markers) + len(markers))


def _marker_present(marker: str, preview: str) -> bool:
    if marker in preview:
        return True
    ids = prompt._recovery_ids(marker)
    return bool(ids) and ids <= prompt._recovery_ids(preview)


_CITED_MAX_LINES = 12
_CITED_MAX_BYTES = 4_096
_CITED_WINDOW_BYTES = 160
_MARKER_MAX_LINES = 4
_MARKER_MAX_BYTES = 1_024
_SALIENT_MAX_BYTES = 2_048
_FENCE_OMIT_MARK = "... [sutra: {count} line(s) omitted] ..."
_HARD_DIRECTIVE_WORDS = (
    "must not", "must", "never", "do not", "don't", "cannot", "can't",
    "prohibited", "forbidden", "mandatory", "shall", "may not",
    "require", "required", "requires", "critical", "important",
)
_SOFT_DIRECTIVE_WORDS = (
    "always", "should", "should not", "shouldn't", "only", "avoid",
    "ensure", "prefer", "preferred", "need to", "needs to", "has to",
    "have to",
)
_DIRECTIVE_WORDS = _HARD_DIRECTIVE_WORDS + _SOFT_DIRECTIVE_WORDS


def _directive_regex(words: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(
        r"(?<![\w'])(?:" + "|".join(
            re.escape(word).replace(r"\ ", r"\s+")
            for word in sorted(words, key=len, reverse=True)
        ) + r")(?![\w'])",
        re.IGNORECASE,
    )


_HARD_DIRECTIVE_RE = _directive_regex(_HARD_DIRECTIVE_WORDS)
_SOFT_DIRECTIVE_RE = _directive_regex(_SOFT_DIRECTIVE_WORDS)
_DIRECTIVE_RE = _directive_regex(_DIRECTIVE_WORDS)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")


def _history_notice(hp, head: int, tail: int) -> str:
    """The short preview notice; budgets are not repeated per message."""
    return _PREVIEW_NOTICE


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


def _preview_cited_tokens(later: str) -> set[str]:
    if not later:
        return set()
    tokens = {token for token in prompt._identifiers(later)
              if prompt._distinctive(token)}
    cores = {token.rstrip(".,;:!?") for token in tokens}
    return {token for token in cores if token and prompt._distinctive(token)}


def _preview_cited_indices(lines: list[str], later: str, *,
                           tokens: set[str] | None = None) -> list[int]:
    cores = sorted(tokens if tokens is not None
                   else _preview_cited_tokens(later))
    if not cores:
        return []
    return [i for i, line in enumerate(lines)
            if any(token in line for token in cores)]


def _fence_allowed(seg: int, fences: list[tuple[int, int, bool]],
                   closed: dict[int, bool], sizes: dict[int, int],
                   budget: int, excerpted: dict[int, list[str]] | None = None
                   ) -> bool:
    if excerpted and seg in excerpted:
        return False
    return (0 <= seg < len(fences) and closed.get(seg, False)
            and sizes.get(seg, 0) <= budget)


def _add_fence(fences: list[tuple[int, int, bool]], selected: set[int],
               seg: int) -> None:
    start, end, _closed = fences[seg]
    selected.update(range(start, end + 1))


def _preview_body_used(lines: list[str], selected: set[int],
                       fence_excerpts: dict[int, list[str]],
                       fences: list[tuple[int, int, bool]],
                       fence_of: list[int]) -> int:
    total = 0
    seen_fences: set[int] = set()
    for line_index in selected:
        seg = fence_of[line_index]
        if seg >= 0:
            if seg in seen_fences:
                continue
            seen_fences.add(seg)
            if seg in fence_excerpts:
                total += sum(len(line.encode("utf-8")) + 1
                             for line in fence_excerpts[seg])
            else:
                start, end, _closed = fences[seg]
                total += sum(len(lines[j].encode("utf-8")) + 1
                             for j in range(start, end + 1))
        else:
            total += len(lines[line_index].encode("utf-8")) + 1
    for seg, excerpt in fence_excerpts.items():
        if seg not in seen_fences:
            total += sum(len(line.encode("utf-8")) + 1 for line in excerpt)
    return total


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _prefix_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", "ignore")


def _simple_line_excerpt(line: str, limit_bytes: int) -> str:
    cut = prompt.CUT_MARK
    cut_bytes = _utf8_size(cut)
    if _utf8_size(line) <= limit_bytes:
        return line
    if limit_bytes > cut_bytes:
        return _prefix_bytes(line, limit_bytes - cut_bytes) + cut
    return _prefix_bytes(line, limit_bytes)


def _cited_line_excerpt(line: str, tokens: set[str],
                        limit: int = _CITED_WINDOW_BYTES) -> str | None:
    """Bounded UTF-8 byte excerpt that keeps every cited token span whole.

    Returns ``None`` when the matched token spans cannot fit within the byte
    budget without slicing a token or emitting a broken cut marker.
    """
    if not isinstance(line, str):
        return None
    limit = int(limit)
    if limit <= 0:
        return None
    if _utf8_size(line) <= limit:
        return line
    if not tokens:
        return _simple_line_excerpt(line, limit)

    def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
        merged: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    def _render(groups: list[tuple[int, int]], cut: str
                ) -> tuple[str, list[tuple[int, int]]]:
        merged = _merge(groups)
        first_start = merged[0][0]
        last_end = merged[-1][1]
        prefix = "… " if first_start > 0 else ""
        suffix = " …" if last_end < len(line) else ""
        body = " … ".join(line[start:end] for start, end in merged)
        return prefix + body + suffix + cut, merged

    def _build(groups: list[tuple[int, int]]) -> str | None:
        groups = _merge(groups)
        if not groups:
            return None
        minimal_no_cut, _merged = _render(groups, "")
        cut = ""
        if (_utf8_size(minimal_no_cut) + _utf8_size(prompt.CUT_MARK)
                <= limit):
            cut = prompt.CUT_MARK
        minimal_text, _merged = _render(groups, cut)
        if _utf8_size(minimal_text) > limit:
            return None
        context_budget = limit - _utf8_size(minimal_text)
        if context_budget <= 0:
            return minimal_text
        count = len(groups)
        share = context_budget // count
        remainder = context_budget - share * count
        intervals: list[tuple[int, int]] = []
        for index, (start, end) in enumerate(groups):
            extra = share + (1 if index < remainder else 0)
            left, right = start, end
            remaining = extra
            while remaining > 0:
                changed = False
                if left > 0:
                    cost = _utf8_size(line[left - 1])
                    if cost <= remaining:
                        left -= 1
                        remaining -= cost
                        changed = True
                if right < len(line):
                    cost = _utf8_size(line[right])
                    if cost <= remaining:
                        right += 1
                        remaining -= cost
                        changed = True
                if not changed:
                    break
            intervals.append((left, right))
        expanded, _merged = _render(intervals, cut)
        if _utf8_size(expanded) <= limit:
            return expanded
        return minimal_text

    spans: list[tuple[int, int]] = []
    for token in sorted(tokens):
        if not token:
            continue
        for match in re.finditer(re.escape(token), line):
            spans.append((match.start(), match.end()))
    if not spans:
        return _simple_line_excerpt(line, limit)
    groups = _merge(spans)
    result = _build(groups)
    if result is not None:
        return result
    first_spans: list[tuple[int, int]] = []
    for token in sorted(tokens):
        if not token:
            continue
        match = re.search(re.escape(token), line)
        if match:
            first_spans.append((match.start(), match.end()))
    first_groups = _merge(first_spans)
    if first_groups != groups:
        return _build(first_groups)
    return None


def _cited_excerpt_budget(line: str, tokens: set[str],
                           max_bytes: int) -> int:
    """Per-token byte budget for a multi-token single-line citation excerpt."""
    max_bytes = int(max_bytes)
    if max_bytes <= 0:
        return 0
    present = [token for token in sorted(tokens) if token and token in line]
    if len(present) <= 1:
        return min(max_bytes, _CITED_WINDOW_BYTES)
    token_bytes = sum(_utf8_size(token) for token in present)
    preferred = (
        token_bytes + 5 * (len(present) - 1) + 28
        + 8 * (len(present) - 1)
    )
    return min(max_bytes, max(_CITED_WINDOW_BYTES, preferred))


def _fence_excerpt(lines: list[str], start: int, end: int,
                   cited_inner: list[int], marker_inner: list[int],
                   cited_tokens: set[str], cap: int) -> list[str] | None:
    """A bounded, syntactically closed excerpt of a large closed fence."""
    if start < 0 or end >= len(lines) or start >= end:
        return None
    open_line = lines[start]
    close_line = lines[end]
    original_size = _utf8_size("\n".join(lines[start:end + 1]))
    marker_inner_set = set(marker_inner)
    mandatory = sorted(set(
        index for index in [*cited_inner, *marker_inner]
        if start < index < end))
    base_overhead = _utf8_size(open_line) + _utf8_size(close_line) + 2
    budget = min(
        max(0, original_size - 1),
        max(cap, base_overhead + 64
            + len(mandatory) * (_CITED_WINDOW_BYTES + 24)))
    if budget <= base_overhead:
        return None
    selected: dict[int, str] = {}
    used = base_overhead
    for index in mandatory:
        raw = lines[index]
        is_marker = index in marker_inner_set or "[sutra:" in raw
        if is_marker:
            representation = raw
        elif _utf8_size(raw) <= _CITED_WINDOW_BYTES:
            representation = raw
        else:
            representation = _cited_line_excerpt(
                raw, cited_tokens,
                limit=_cited_excerpt_budget(raw, cited_tokens,
                                            _utf8_size(raw)))
            if representation is None:
                return None
        cost = _utf8_size(representation) + 1
        if used + cost > budget:
            return None
        selected[index] = representation
        used += cost
    inner = list(range(start + 1, end))
    for index in inner[:2] + inner[-2:]:
        if index in selected:
            continue
        raw = lines[index]
        if "[sutra:" in raw:
            representation = raw
        elif _utf8_size(raw) <= _CITED_WINDOW_BYTES:
            representation = raw
        else:
            representation = _cited_line_excerpt(
                raw, cited_tokens,
                limit=_cited_excerpt_budget(raw, cited_tokens,
                                            _utf8_size(raw)))
            if representation is None:
                continue
        cost = _utf8_size(representation) + 1
        if used + cost <= budget:
            selected[index] = representation
            used += cost
    excerpt = [open_line]
    previous: int | None = None
    for index in sorted(selected):
        if previous is None:
            if index > start + 1:
                excerpt.append(_FENCE_OMIT_MARK.format(
                    count=index - (start + 1)))
        elif index > previous + 1:
            excerpt.append(_FENCE_OMIT_MARK.format(count=index - previous - 1))
        excerpt.append(selected[index])
        previous = index
    if previous is None:
        if inner:
            excerpt.append(_FENCE_OMIT_MARK.format(count=len(inner)))
    elif previous < end - 1:
        excerpt.append(_FENCE_OMIT_MARK.format(count=(end - 1) - previous))
    excerpt.append(close_line)
    if _utf8_size("\n".join(excerpt)) >= original_size:
        return None
    parsed = _preview_fences(excerpt)
    if (len(parsed) != 1 or parsed[0] != (0, len(excerpt) - 1, True)):
        return None
    return excerpt


def _preview_edges(lines: list[str], fences: list[tuple[int, int, bool]],
                   fence_of: list[int], sizes: dict[int, int],
                   closed: dict[int, bool], allowed_cap: int,
                   fence_budget: int, head_n: int, tail_n: int,
                   fence_excerpts: dict[int, list[str]],
                   max_body: int) -> set[int]:
    selected: set[int] = set()
    used = _preview_body_used(lines, selected, fence_excerpts, fences, fence_of)
    remaining = head_n
    index = 0
    while index < len(lines) and remaining > 0:
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            if seg in fence_excerpts:
                index = end + 1
                continue
            cost = sizes[seg] + 1
            if (_fence_allowed(seg, fences, closed, sizes, allowed_cap)
                    and cost <= remaining and used + cost <= max_body):
                _add_fence(fences, selected, seg)
                remaining -= cost
                used += cost
            index = end + 1
            continue
        cost = len(lines[index].encode("utf-8")) + 1
        if cost > remaining or used + cost > max_body:
            break
        selected.add(index)
        remaining -= cost
        used += cost
        index += 1
    remaining = tail_n
    index = len(lines) - 1
    while index >= 0 and remaining > 0:
        if index in selected:
            break
        seg = fence_of[index]
        if seg >= 0:
            start, end, _closed = fences[seg]
            if seg in fence_excerpts:
                index = start - 1
                continue
            cost = sizes[seg] + 1
            if (_fence_allowed(seg, fences, closed, sizes, allowed_cap)
                    and cost <= remaining and used + cost <= max_body):
                _add_fence(fences, selected, seg)
                remaining -= cost
                used += cost
            index = start - 1
            continue
        cost = len(lines[index].encode("utf-8")) + 1
        if cost > remaining or used + cost > max_body:
            break
        selected.add(index)
        remaining -= cost
        used += cost
        index -= 1
    return selected


def _preview_add_fences(selected: set[int], lines: list[str],
                        fences: list[tuple[int, int, bool]],
                        fence_of: list[int], sizes: dict[int, int],
                        closed: dict[int, bool], allowed_cap: int,
                        fence_budget: int,
                        fence_excerpts: dict[int, list[str]],
                        max_body: int) -> None:
    used = _preview_body_used(lines, selected, fence_excerpts, fences, fence_of)
    fence_used = 0
    for start, end, fence_closed in fences:
        seg = fence_of[start]
        if seg in fence_excerpts:
            continue
        if not fence_closed or not _fence_allowed(
                seg, fences, closed, sizes, allowed_cap):
            continue
        if all(i in selected for i in range(start, end + 1)):
            fence_used += sizes[seg] + 1
            continue
        cost = sizes[seg] + 1
        if fence_used + cost <= fence_budget and used + cost <= max_body:
            _add_fence(fences, selected, seg)
            fence_used += cost
            used += cost


def _preview_add_cited(selected: set[int], lines: list[str],
                       fences: list[tuple[int, int, bool]], fence_of: list[int],
                       sizes: dict[int, int], closed: dict[int, bool],
                       allowed_cap: int, cited_indices: list[int],
                       fence_excerpts: dict[int, list[str]],
                       cited_max_lines: int, max_body: int,
                       cited_tokens: set[str], allow_excerpts: bool,
                       force_excerpts: bool,
                       line_replacements: dict[int, str],
                       overflow_out: list[str] | None = None) -> bool:
    used = _preview_body_used(lines, selected, fence_excerpts, fences, fence_of)
    cited_count = 0
    cited_used = 0
    excerpt_counted: set[int] = set()
    cut_reserve = _utf8_size(prompt.CUT_MARK) + 2
    overflow_tokens: list[str] = []
    overflow_seen: set[str] = set()

    def _collect_overflow(line_index: int) -> None:
        for token in sorted(cited_tokens):
            if token and token in lines[line_index] and token not in overflow_seen:
                overflow_seen.add(token)
                overflow_tokens.append(token)

    for line_index in cited_indices:
        seg = fence_of[line_index]
        if seg in fence_excerpts:
            if seg not in excerpt_counted:
                excerpt_counted.add(seg)
                cited_count += 1
            continue
        if line_index in selected:
            if (seg < 0 and allow_excerpts
                    and "[sutra:" not in lines[line_index]
                    and (force_excerpts
                         or _utf8_size(lines[line_index])
                         > _CITED_WINDOW_BYTES)):
                available = max(0, max_body - used)
                avail_limit = available - cut_reserve
                if avail_limit > 0:
                    limit = _cited_excerpt_budget(
                        lines[line_index], cited_tokens, avail_limit)
                    representation = _cited_line_excerpt(
                        lines[line_index], cited_tokens, limit=limit)
                    if (representation is not None
                            and _utf8_size(representation)
                            < _utf8_size(lines[line_index])):
                        line_replacements[line_index] = representation
            continue
        if seg >= 0:
            if not _fence_allowed(
                    seg, fences, closed, sizes, allowed_cap,
                    excerpted=fence_excerpts):
                return False
            if cited_count >= cited_max_lines:
                if allow_excerpts:
                    start, end, _closed = fences[seg]
                    for index in range(start, end + 1):
                        if lines[index] and any(token in lines[index]
                                                for token in cited_tokens):
                            _collect_overflow(index)
                continue
            cost = sizes[seg] + 1
            if used + cost > max_body:
                return False
            _add_fence(fences, selected, seg)
            cited_count += 1
            cited_used += sizes[seg]
            used += cost
            continue
        line = lines[line_index]
        if _is_marker_line(line) or "[sutra:" in line:
            line_bytes = _utf8_size(line)
            if used + line_bytes + 1 > max_body:
                return False
            selected.add(line_index)
            used += line_bytes + 1
            continue
        if cited_count >= cited_max_lines:
            if allow_excerpts:
                _collect_overflow(line_index)
            continue
        line_bytes = _utf8_size(line)
        available = max(0, max_body - used)
        if allow_excerpts:
            if (force_excerpts or line_bytes > _CITED_WINDOW_BYTES
                    or line_bytes + 1 > available):
                avail_limit = available - cut_reserve
                if avail_limit <= 0:
                    return False
                limit = _cited_excerpt_budget(
                    line, cited_tokens, avail_limit)
                representation = _cited_line_excerpt(
                    line, cited_tokens, limit=limit)
                if representation is None:
                    return False
            else:
                representation = line
        else:
            representation = line
        representation_bytes = _utf8_size(representation)
        if cited_used + representation_bytes > _CITED_MAX_BYTES:
            if allow_excerpts:
                _collect_overflow(line_index)
            continue
        if used + representation_bytes + 1 > max_body:
            return False
        selected.add(line_index)
        if representation != line:
            line_replacements[line_index] = representation
        cited_count += 1
        cited_used += representation_bytes
        used += representation_bytes + 1
    if overflow_tokens:
        if not allow_excerpts:
            return False
        overflow_line = "cited tokens: " + " ".join(overflow_tokens)
        cost = _utf8_size(overflow_line) + 1
        if used + cost > max_body or overflow_out is None:
            return False
        overflow_out.append(overflow_line)
        used += cost
    return True


def _preview_add_markers_salient(selected: set[int], lines: list[str],
                                 fences: list[tuple[int, int, bool]],
                                 fence_of: list[int], sizes: dict[int, int],
                                 closed: dict[int, bool], allowed_cap: int,
                                 marker_indices: list[int],
                                 fence_excerpts: dict[int, list[str]],
                                 max_body: int) -> list[str]:
    used = _preview_body_used(lines, selected, fence_excerpts, fences, fence_of)
    marker_count = 0
    marker_used = 0
    for line_index in marker_indices:
        if line_index in selected:
            continue
        seg = fence_of[line_index]
        if seg >= 0:
            if seg in fence_excerpts:
                continue
            cost = sizes[seg] + 1
            if (_fence_allowed(seg, fences, closed, sizes, allowed_cap)
                    and used + cost <= max_body):
                _add_fence(fences, selected, seg)
                used += cost
            continue
        line_bytes = len(lines[line_index].encode("utf-8"))
        if (marker_count >= _MARKER_MAX_LINES
                or marker_used + line_bytes > _MARKER_MAX_BYTES
                or used + line_bytes + 1 > max_body):
            continue
        selected.add(line_index)
        marker_count += 1
        marker_used += line_bytes
        used += line_bytes + 1

    salient_extra: list[str] = []
    salient_used = 0
    fence_salients = {
        lines[index].strip()[:200]
        for index, seg in enumerate(fence_of) if seg >= 0
    }
    for salient in _salient_middle("\n".join(lines)):
        if salient in fence_salients:
            continue
        match_index = None
        already_selected = False
        for line_index, line in enumerate(lines):
            if fence_of[line_index] >= 0:
                continue
            stripped = line.strip()
            if stripped[:200] == salient or salient in stripped:
                if line_index in selected:
                    already_selected = True
                    continue
                if match_index is None:
                    match_index = line_index
        if match_index is None and already_selected:
            continue
        if match_index is not None:
            line_bytes = len(lines[match_index].encode("utf-8"))
            if salient_used + line_bytes > _SALIENT_MAX_BYTES:
                continue
            if used + line_bytes + 1 > max_body:
                continue
            selected.add(match_index)
            salient_used += line_bytes
            used += line_bytes + 1
        elif (salient_used + len(salient.encode("utf-8"))
              <= _SALIENT_MAX_BYTES):
            cost = len(salient.encode("utf-8")) + 1
            if used + cost > max_body:
                continue
            salient_extra.append(salient)
            salient_used += cost
            used += cost
    return salient_extra


def _ordered_preview_lines(lines: list[str], selected: set[int],
                           salient_extra: list[str],
                           fence_excerpts: dict[int, list[str]],
                           line_replacements: dict[int, str],
                           fences: list[tuple[int, int, bool]],
                           fence_of: list[int]) -> list[str]:
    ordered: list[str] = []
    for index, line in enumerate(lines):
        seg = fence_of[index]
        if seg >= 0 and seg in fence_excerpts:
            if index == fences[seg][0]:
                ordered.extend(fence_excerpts[seg])
            continue
        if index in selected:
            ordered.append(line_replacements.get(index, line))
    ordered.extend(salient_extra)
    return ordered


def _preview_fences_ok(text: str) -> bool:
    return all(closed for _start, _end, closed
               in _preview_fences(text.splitlines()))


def _cited_tokens_preserved(original: str, preview: str,
                            tokens: set[str]) -> bool:
    return all(token in preview for token in tokens if token in original)


def _preview_candidate(
        text: str, hp, markers: list[str], lines: list[str],
        fences: list[tuple[int, int, bool]], fence_of: list[int],
        sizes: dict[int, int], closed: dict[int, bool],
        cited_indices: list[int], marker_indices: list[int],
        cited_tokens: set[str], *, base_head: int, base_tail: int,
        allow_excerpts: bool, force_excerpts: bool = False,
        limit_bytes: int | None = None, scale_fallback: bool = True,
        notice: str = _PREVIEW_NOTICE, merge_marker: bool = False
) -> str | None:
    text_bytes = (_utf8_size(text)
                  if limit_bytes is None else int(limit_bytes))
    base_overhead = _preview_overhead(
        notice, markers, merge_marker=merge_marker)
    content_budget = max(0, text_bytes - base_overhead)
    legacy_budget = max(128, base_head + base_tail)
    fence_cap = int(getattr(hp, "fence_keep_bytes", 0) or 0)
    if fence_cap <= 0:
        fence_cap = legacy_budget
    allowed_cap = max(legacy_budget, fence_cap) if allow_excerpts else legacy_budget
    cited_max_lines = max(
        1, int(getattr(hp, "cited_max_lines", _CITED_MAX_LINES)
               or _CITED_MAX_LINES))
    cited_by_seg: dict[int, list[int]] = {}
    for line_index in cited_indices:
        seg = fence_of[line_index]
        if seg >= 0:
            cited_by_seg.setdefault(seg, []).append(line_index)
    marker_by_seg: dict[int, list[int]] = {}
    for line_index in marker_indices:
        seg = fence_of[line_index]
        if seg >= 0:
            marker_by_seg.setdefault(seg, []).append(line_index)
    fence_excerpts: dict[int, list[str]] = {}
    for seg in sorted(cited_by_seg):
        if not closed.get(seg, False):
            return None
        whole_cost = sizes.get(seg, 0) + 1
        if sizes.get(seg, 0) <= allowed_cap and whole_cost <= content_budget:
            continue
        if not allow_excerpts:
            return None
        start, end, _closed = fences[seg]
        inner_cited = [index for index in cited_by_seg[seg]
                       if start < index < end]
        inner_markers = [index for index in marker_by_seg.get(seg, ())
                         if start < index < end]
        excerpt = _fence_excerpt(
            lines, start, end, inner_cited, inner_markers,
            cited_tokens, max(allowed_cap, fence_cap))
        if excerpt is None:
            return None
        fence_excerpts[seg] = excerpt
    excerpt_bytes = sum(
        sum(_utf8_size(line) + 1 for line in excerpt)
        for excerpt in fence_excerpts.values())
    if excerpt_bytes > content_budget:
        return None
    scales = (1.0, 0.75, 0.5, 0.25, 0.0) if scale_fallback else (1.0,)
    for scale in scales:
        selected = _preview_edges(
            lines, fences, fence_of, sizes, closed, allowed_cap,
            legacy_budget, int(base_head * scale), int(base_tail * scale),
            fence_excerpts, content_budget)
        _preview_add_fences(
            selected, lines, fences, fence_of, sizes, closed, allowed_cap,
            legacy_budget, fence_excerpts, content_budget)
        line_replacements: dict[int, str] = {}
        overflow_lines: list[str] = []
        if not _preview_add_cited(
                selected, lines, fences, fence_of, sizes, closed, allowed_cap,
                cited_indices, fence_excerpts, cited_max_lines,
                content_budget, cited_tokens, allow_excerpts,
                force_excerpts, line_replacements, overflow_lines):
            continue
        salient_extra = _preview_add_markers_salient(
            selected, lines, fences, fence_of, sizes, closed, allowed_cap,
            marker_indices, fence_excerpts, content_budget)
        ordered = _ordered_preview_lines(
            lines, selected, salient_extra, fence_excerpts,
            line_replacements, fences, fence_of)
        ordered.extend(overflow_lines)
        preview = _compose_preview(
            notice, ordered, markers, merge_marker=merge_marker)
        if (_utf8_size(preview) < text_bytes
                and 'id="' in preview and prompt.NOTICE_PREFIX in preview
                and all(_marker_present(marker, preview) for marker in markers)
                and _preview_fences_ok(preview)
                and _marker_lines_preserved(text, preview)
                and _cited_tokens_preserved(text, preview, cited_tokens)):
            return preview
    return None


def _excerpt_legacy_preview(preview: str, hp, later: str,
                            notice: str = _PREVIEW_NOTICE,
                            merge_marker: bool = False) -> str | None:
    """Shrink a legacy whole-line preview's long cited lines in place.

    Fence delimiter and body lines are left whole so a fence cannot be broken.
    """
    tokens = _preview_cited_tokens(later)
    if not tokens:
        return None
    parts = _extract_preview_parts(preview)
    if parts is None:
        return None
    body, markers = parts
    lines = body.splitlines()
    if not lines:
        return None
    _fences, fence_of, _sizes, _closed = _preview_fence_map(lines)
    cited = set(_preview_cited_indices(lines, later, tokens=tokens))
    changed = False
    out: list[str] = []
    for index, line in enumerate(lines):
        if (index in cited and fence_of[index] < 0
                and not _is_marker_line(line) and "[sutra:" not in line
                and _utf8_size(line) > _CITED_WINDOW_BYTES):
            replacement = _cited_line_excerpt(
                line, tokens,
                limit=_cited_excerpt_budget(line, tokens, _utf8_size(line)))
            if (replacement is not None
                    and _utf8_size(replacement) < _utf8_size(line)):
                out.append(replacement)
                changed = True
                continue
        out.append(line)
    if not changed:
        return None
    candidate = _compose_preview(
        notice, out, markers, merge_marker=merge_marker)
    if (_utf8_size(candidate) < _utf8_size(preview)
            and 'id="' in candidate and prompt.NOTICE_PREFIX in candidate
            and all(_marker_present(marker, candidate) for marker in markers)
            and _preview_fences_ok(candidate)
            and _marker_lines_preserved(preview, candidate)
            and _cited_tokens_preserved(preview, candidate, tokens)):
        return candidate
    return None


def _history_preview_markers(text: str, hp, markers: list[str], *,
                             later: str = "", head: int | None = None,
                             tail: int | None = None,
                             limit_bytes: int | None = None,
                             scale_fallback: bool = True,
                             allow_forced_excerpts: bool = True,
                             merge_marker: bool = False) -> str | None:
    """Compare every applicable preview strategy and return the smallest.

    Legacy whole-line selection, modern excerpt selection and legacy-excerpt
    selection are each validated for strictly smaller size, closed fences,
    marker presence and preservation of every cited token present in the
    original text; the smallest valid candidate wins.
    """
    if not isinstance(text, str) or not text:
        return None
    if _is_preview_text(text):
        return None
    if not markers or any(not isinstance(marker, str) or 'id="' not in marker
                          or "\n" in marker for marker in markers):
        return None
    lines = text.splitlines()
    if not lines:
        return None
    fences, fence_of, sizes, closed = _preview_fence_map(lines)
    cited_tokens = _preview_cited_tokens(later)
    cited_indices = _preview_cited_indices(lines, later, tokens=cited_tokens)
    marker_indices = [i for i, line in enumerate(lines) if "[sutra:" in line]
    base_head = max(0, int(head if head is not None else hp.preview_head))
    base_tail = max(0, int(tail if tail is not None else hp.preview_tail))
    notice = _history_notice(hp, base_head, base_tail)
    candidates: list[str] = []
    legacy = _preview_candidate(
        text, hp, markers, lines, fences, fence_of, sizes, closed,
        cited_indices, marker_indices, cited_tokens,
        base_head=base_head, base_tail=base_tail,
        allow_excerpts=False, limit_bytes=limit_bytes,
        scale_fallback=scale_fallback, notice=notice,
        merge_marker=merge_marker)
    if legacy is not None:
        candidates.append(legacy)
        excerpted = _excerpt_legacy_preview(
            legacy, hp, later, notice=notice, merge_marker=merge_marker)
        if excerpted is not None:
            candidates.append(excerpted)
    modern = _preview_candidate(
        text, hp, markers, lines, fences, fence_of, sizes, closed,
        cited_indices, marker_indices, cited_tokens,
        base_head=base_head, base_tail=base_tail,
        allow_excerpts=True, limit_bytes=limit_bytes,
        scale_fallback=scale_fallback, notice=notice,
        merge_marker=merge_marker)
    if modern is not None:
        candidates.append(modern)
    elif (allow_forced_excerpts
          and any(fence_of[index] < 0 for index in cited_indices)):
        forced = _preview_candidate(
            text, hp, markers, lines, fences, fence_of, sizes, closed,
            cited_indices, marker_indices, cited_tokens,
            base_head=base_head, base_tail=base_tail,
            allow_excerpts=True, force_excerpts=True,
            limit_bytes=limit_bytes, scale_fallback=scale_fallback,
            notice=notice, merge_marker=merge_marker)
        if forced is not None:
            candidates.append(forced)
    reference_bytes = (_utf8_size(text) if limit_bytes is None
                       else int(limit_bytes))
    valid: list[str] = []
    for candidate in candidates:
        if (_utf8_size(candidate) >= reference_bytes
                or 'id="' not in candidate
                or prompt.NOTICE_PREFIX not in candidate
                or any(not _marker_present(marker, candidate)
                       for marker in markers)
                or not _preview_fences_ok(candidate)
                or not _marker_lines_preserved(text, candidate)
                or not _cited_tokens_preserved(text, candidate, cited_tokens)):
            continue
        valid.append(candidate)
    if not valid:
        return None
    return min(valid, key=lambda value: (_utf8_size(value), value))


def _stabilize_preview(preview: str, hp, *, later: str,
                       head: int | None, tail: int | None,
                       max_steps: int = 6) -> str | None:
    """Re-run body re-preview until no smaller valid preview exists.

    Returns the smallest settled preview, the input unchanged when it is
    already settled, or ``None`` when it does not settle within the bound.
    """
    current = preview
    for _ in range(max_steps):
        parts = _extract_preview_parts(current)
        if parts is None:
            return current
        body, marker_lines = parts
        if not body.strip():
            return current
        current_bytes = len(current.encode("utf-8"))
        smaller = _history_preview_markers(
            body, hp, marker_lines, later=later, head=head, tail=tail,
            limit_bytes=current_bytes, scale_fallback=False,
            allow_forced_excerpts=False)
        if smaller is None or len(smaller.encode("utf-8")) >= current_bytes:
            return current
        current = smaller
    return None


def _history_preview(text: str, hp, marker: str, *, later: str = "",
                     head: int | None = None,
                     tail: int | None = None) -> str | None:
    """Return a strictly smaller citation-preserving preview, or ``None``.

    Whole lines are selected from the head and tail, the cited distinctive
    lines of later text, existing ``[sutra:`` marker lines and salient lines.
    Complete code fences are kept as a unit; an oversized non-cited or unclosed
    fence is omitted so a preview can never split one. A large closed cited
    fence gets a bounded, closed excerpt, and an oversized cited line gets a
    bounded citation window. The legacy whole-line selection is kept as a
    candidate and the smaller valid preview wins, so previews never regress.
    The chosen preview is settled against its own body so a later re-preview
    at the same budgets is a no-op.
    """
    if not isinstance(marker, str) or 'id="' not in marker or "\n" in marker:
        return None
    preview = _history_preview_markers(
        text, hp, [marker], later=later, head=head, tail=tail,
        merge_marker=True)
    if preview is None:
        return None
    return _stabilize_preview(
        preview, hp, later=later, head=head, tail=tail)


_MARKER_ID = re.compile(r'\bid=["\']?[A-Za-z0-9_-]{4,}')


def _is_marker_line(line: str) -> bool:
    return (isinstance(line, str) and "[sutra:" in line
            and bool(_MARKER_ID.search(line)))


def _marker_lines_preserved(original: str, preview: str) -> bool:
    if not isinstance(original, str) or not isinstance(preview, str):
        return False
    for line in original.splitlines():
        if _is_marker_line(line) and line not in preview:
            return False
    original_ids = prompt._recovery_ids(original)
    if original_ids and not original_ids <= prompt._recovery_ids(preview):
        return False
    return True


def _is_preview_text(text: str) -> bool:
    return (isinstance(text, str)
            and (prompt.NOTICE_PREFIX in text
                 or "[sutra: elided for this request" in text
                 or "[sutra: elided id=" in text))


def _extract_preview_parts(text: str) -> tuple[str, list[str]] | None:
    """Separate an existing preview into body text and exact marker lines."""
    lines = text.splitlines()
    body: list[str] = []
    marker_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if ("[sutra:" in line and _MARKER_ID.search(line)
                and stripped.endswith("]")):
            marker_lines.append(line)
            continue
        if stripped.startswith(prompt.NOTICE_PREFIX):
            continue
        body.append(line)
    if not marker_lines:
        return None
    return "\n".join(body), marker_lines


def _history_repreview(text: str, hp, *, later: str = "",
                       head: int | None = None,
                       tail: int | None = None) -> str | None:
    """Re-preview an already-previewed message at the current mode budgets."""
    if not _is_preview_text(text):
        return None
    settled = _stabilize_preview(
        text, hp, later=later, head=head, tail=tail)
    if (settled is None or settled == text
            or len(settled.encode("utf-8")) >= len(text.encode("utf-8"))):
        return None
    return settled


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
        slot_count = 0
        for index in range(len(items) - 1, -1, -1):
            if slot_count >= max(1, hp.max_history_messages):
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
            is_preview = _is_preview_text(original)
            if (not is_preview
                    and len(original.encode("utf-8")) < hp.history_min_bytes):
                continue
            later = _later_text(items, index, key)
            if is_preview:
                slot_count += 1
                if len(original.encode("utf-8")) < hp.history_min_bytes:
                    continue
                if not callable(retain):
                    continue
                repreviewed = _history_repreview(
                    original, hp, later=later)
                if (repreviewed is None
                        or len(repreviewed.encode("utf-8"))
                        >= len(original.encode("utf-8"))):
                    continue
                holder[field] = repreviewed
                changed_messages.append(index)
                total_saved += (len(original.encode("utf-8"))
                                - len(repreviewed.encode("utf-8")))
                evaluated += len(original.encode("utf-8"))
                continue
            slot_count += 1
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
                            and len(fallback.encode("utf-8")) < len(new.encode("utf-8"))):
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
    changed_messages.sort()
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
            slot_count = 0
            for index in range(len(items) - 1, -1, -1):
                if index >= cutoff:
                    continue
                item = items[index]
                is_first_pass = index in first_pass_changed
                if (not is_first_pass
                        and slot_count >= max(1, max_messages)):
                    continue
                if not isinstance(item, dict):
                    continue
                if not prompt._is_result(shape, item):
                    continue
                payload = prompt._payload(shape, item)
                texts = _preview_payload_texts(payload)
                if not texts:
                    continue
                previewed_any = any(_is_preview_text(text) for text in texts)
                if (not previewed_any
                        and sum(len(text.encode("utf-8"))
                                for text in texts) < min_bytes):
                    continue
                if not is_first_pass:
                    slot_count += 1
                later = _later_text(items, index, shape)
                if previewed_any:
                    # Re-preview at the mode budgets using the existing marker;
                    # no new store write is needed or allowed here.
                    def _repreview(text: str) -> str | None:
                        if not _is_preview_text(text):
                            return None
                        repreviewed = _history_repreview(
                            text, hp, later=later,
                            head=head if head > 0 else None,
                            tail=tail if tail > 0 else None)
                        if (repreviewed is None
                                or len(repreviewed.encode("utf-8"))
                                >= len(text.encode("utf-8"))):
                            return None
                        return repreviewed

                    new_item, saved_item = _preview_rewrite_result_item(
                        shape, item, _repreview)
                    if saved_item > 0 and new_item is not item:
                        items[index] = new_item
                        if not is_first_pass:
                            second_changed.append(index)
                    continue
                if is_first_pass:
                    continue

                def _rewrite(text: str) -> str | None:
                    if not isinstance(text, str) or not text:
                        return None
                    if _is_preview_text(text):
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
    if needle == policy.MARKER and policy.request_has_policy(request):
        return True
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


def _optimize_request_core(request: dict, *, cfg: config.Config,
                           retain=None, weights: CostWeights | None = None,
                           cached_prefix_tokens: int = 0,
                           expected_output_tokens: int = 0,
                           output_saving_fraction: float = 0.0,
                           expected_output_confidence: float = 1.0,
                           restores: int = 0, retries: int = 0,
                           min_saving_percent: int | None = None,
                           inject_policy: bool = False,
                           _message_groups: list[int] | None = None,
                           _message_count: int | None = None,
                           _disable_policy: bool = False) -> prompt.Decision:
    """Run the greedy optimizer over one request; fail open."""
    try:
        if not isinstance(request, dict):
            return prompt.Decision(reason="the request is not a mapping")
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
                "instructions": lambda req: _layer_instructions(
                    req, cfg, hp, retain,
                    _placeholder_factory=_next_placeholder),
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
            policy_allowed = (not _disable_policy) and not (
                policy.uniform_enabled(cfg)) and bool(
                inject_policy or hp.policy_inject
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
                    # Cache invalidation is charged once on the final combined
                    # candidate below, never per layer.
                    cache_penalty = 0.0
                    output_benefit = 0.0
                    if layer == "policy":
                        output_benefit = (max(0, expected_output_tokens)
                                          * max(0.0, output_saving_fraction)
                                          * max(0.0, min(1.0, expected_output_confidence))
                                          * w.output)
                    net = before_cost - (after_cost - output_benefit)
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
                # Assistant previews can remove tokens from later messages that
                # earlier tool results cite; apply assistant_history first so
                # citation preservation and idempotence see the same later text.
                if ("assistant_history" not in applied
                        and any(item[2] == "assistant_history"
                                for item in candidates)
                        and any(item[2] == "tool_history"
                                for item in candidates)):
                    candidates = [item for item in candidates
                                  if item[2] != "tool_history"]
                candidates.sort(key=lambda item: (-item[0], item[1]))
                (_net, _order, best_layer, best_req, best_rec,
                 best_cpen, best_ob, best_pending) = candidates[0]
                best_rec["applied"] = True
                current = best_req
                applied.add(best_layer)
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
        warm_guard = bool(cached_prefix_tokens > 0 and hp.cache_guard)
        single_cache_penalty = (
            float(cached_prefix_tokens)
            * max(0.0, w.cache_write - w.cached_input)
            if warm_guard else 0.0)
        charged_penalty = (single_cache_penalty
                           if current != baseline else 0.0)
        final_objective = (weighted_after - total_output_benefit
                           + charged_penalty)
        if not final_objective < baseline_objective:
            reason = ("candidate does not lower weighted cost after output "
                      "benefit and cache penalty")
            if warm_guard:
                _attribute_cache_penalty(records, charged_penalty)
                return prompt.Decision(
                    reason=reason,
                    bytes_before=bytes_before,
                    bytes_after=bytes_after,
                    tokens_before=tokens_before,
                    tokens_after=tokens_after,
                    weighted_before=round(weighted_before, 6),
                    weighted_after=round(weighted_after, 6),
                    layers=records,
                    tokenizer=tokenizer_name,
                    weights=w.as_dict(),
                    baseline_sha256=baseline_digest,
                    output_benefit=round(total_output_benefit, 6),
                    cache_penalty=round(charged_penalty, 6),
                    restores=restores,
                    retries=retries,
                )
            return prompt.Decision(reason=reason)
        policy_only = not tool_applied and applied == {"policy"}
        floor = (min_saving_percent if min_saving_percent is not None
                 else cfg.prompt_min_saving_percent)
        if floor and bytes_before > 0 and not policy_only:
            pct = 100.0 * (bytes_before - bytes_after) / bytes_before
            if pct < float(floor):
                if warm_guard:
                    _attribute_cache_penalty(records, charged_penalty)
                    return prompt.Decision(
                        reason=(f"only {pct:.1f}% of this request could be removed, "
                                f"below the {floor}% floor"),
                        bytes_before=bytes_before, bytes_after=bytes_after,
                        tokens_before=tokens_before, tokens_after=tokens_after,
                        weighted_before=round(weighted_before, 6),
                        weighted_after=round(weighted_after, 6),
                        layers=records, tokenizer=tokenizer_name,
                        weights=w.as_dict(), baseline_sha256=baseline_digest,
                        output_benefit=round(total_output_benefit, 6),
                        cache_penalty=round(charged_penalty, 6),
                        restores=restores, retries=retries)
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
            # A retain failure after an earlier write leaves that entry
            # unreferenced; the request still fails open unchanged.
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
                for instructions in (False, True):
                    old_merged = _combined_marker(
                        placeholder, instructions=instructions)
                    new_merged = _combined_marker(
                        marker, instructions=instructions)
                    if old_merged and new_merged:
                        replacements.append((old_merged, new_merged))
            for old_text, new_text in replacements:
                current = _replace_text(current, old_text, new_text)
            bytes_after = _request_text_bytes(current)
            tokens_after = request_tokens(current, tokenizer=tokenizer_name)
            weighted_after = weighted_cost(
                input_tokens=tokens_after, restores=restores,
                retries=retries, weights=w)
            charged_penalty = (single_cache_penalty
                               if current != baseline else 0.0)
            final_objective = (weighted_after - total_output_benefit
                               + charged_penalty)
            if not final_objective < baseline_objective:
                reason = ("candidate does not lower weighted cost after output "
                          "benefit and cache penalty")
                if warm_guard:
                    _attribute_cache_penalty(records, charged_penalty)
                    return prompt.Decision(
                        reason=reason,
                        bytes_before=bytes_before, bytes_after=bytes_after,
                        tokens_before=tokens_before, tokens_after=tokens_after,
                        weighted_before=round(weighted_before, 6),
                        weighted_after=round(weighted_after, 6),
                        layers=records, tokenizer=tokenizer_name,
                        weights=w.as_dict(), baseline_sha256=baseline_digest,
                        output_benefit=round(total_output_benefit, 6),
                        cache_penalty=round(charged_penalty, 6),
                        restores=restores, retries=retries)
                return prompt.Decision(reason=reason)
        parts: list[str] = []
        if tool_applied and tool_decision.reason:
            parts.append(tool_decision.reason)
        if applied:
            parts.append("hybrid layers: " + ", ".join(sorted(applied)))
        messages = list(tool_decision.messages) if tool_applied else []
        messages = sorted(set(messages + extra_messages))
        elided = (tool_decision.elided if tool_applied else 0) + len(extra_messages)
        if warm_guard:
            _attribute_cache_penalty(records, charged_penalty)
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
            cache_penalty=round(charged_penalty, 6),
            restores=restores,
            retries=retries,
        )
    except Exception as exc:  # fail open: never break a request
        logger.debug("sutra: hybrid optimizer failed open", exc_info=True)
        return prompt.Decision(reason=f"optimizer error: {type(exc).__name__}")


def _attribute_cache_penalty(records: list[dict[str, object]],
                             penalty: float) -> None:
    """Put the single charged penalty on the first applied record once."""
    if penalty <= 0:
        return
    for rec in records:
        if rec.get("applied"):
            rec["cache_penalty"] = round(penalty, 6)
            raw_net = rec.get("net_weighted_cost")
            if (isinstance(raw_net, (int, float))
                    and not isinstance(raw_net, bool)):
                rec["net_weighted_cost"] = round(float(raw_net) - penalty, 6)
            return


def _optimize_with_frozen(request: dict, *, cfg: config.Config, retain,
                          weights: CostWeights, state: _cache_state.RequestCacheState,
                          tokenizer_name: str, restores: int,
                          retries: int,
                          min_saving_percent: int | None = None
                          ) -> prompt.Decision | None:
    """Replay the frozen sent prefix and optimize only appended messages."""
    frozen = state.frozen_prefix
    if not isinstance(frozen, _cache_state.FrozenPrefix):
        return None
    if not _cache_state.frozen_matches_request(request, state):
        return None
    shape = frozen.shape
    raw_items = request.get(shape)
    if not isinstance(raw_items, list):
        return None
    consumed = frozen.raw_message_count
    if consumed < 0 or consumed > len(raw_items):
        return None
    baseline = copy.deepcopy(request)
    baseline_digest = _request_digest(baseline)
    new_raw = copy.deepcopy(raw_items[consumed:])
    suffix_items = new_raw
    suffix_layers: list[dict[str, object]] = []
    suffix_elided = 0
    suffix_messages: list[int] = []
    suffix_reason = ""
    floor = (min_saving_percent if min_saving_percent is not None
             else cfg.prompt_min_saving_percent)
    if new_raw:
        suffix_request: dict[str, object] = {shape: copy.deepcopy(new_raw)}
        if "model" in request:
            suffix_request["model"] = request.get("model")
        try:
            suffix_decision = _optimize_request_core(
                suffix_request, cfg=cfg, retain=retain, weights=weights,
                cached_prefix_tokens=0, expected_output_tokens=0,
                output_saving_fraction=0.0, expected_output_confidence=1.0,
                restores=0, retries=0, min_saving_percent=floor,
                inject_policy=False, _message_groups=None, _message_count=None,
                _disable_policy=True)
        except Exception as exc:
            logger.debug("sutra: frozen suffix optimization failed open: %s",
                         type(exc).__name__)
            suffix_decision = None
        if (suffix_decision is not None and suffix_decision.changed
                and isinstance(suffix_decision.request, dict)
                and isinstance(suffix_decision.request.get(shape), list)):
            suffix_items = copy.deepcopy(suffix_decision.request[shape])
            suffix_layers = list(suffix_decision.layers)
            suffix_elided = suffix_decision.elided
            suffix_messages = list(suffix_decision.messages)
            suffix_reason = suffix_decision.reason
    outbound = copy.deepcopy(request)
    for key, value in frozen.prefix_fields.items():
        if key in _cache_state.FROZEN_FIELD_KEYS:
            outbound[key] = copy.deepcopy(value)
    prefix_msgs = copy.deepcopy(frozen.message_prefix)
    outbound[shape] = prefix_msgs + copy.deepcopy(suffix_items)
    if outbound == baseline:
        return prompt.Decision(reason="frozen prefix already matches the request")
    bytes_before = _request_text_bytes(baseline)
    bytes_after = _request_text_bytes(outbound)
    if bytes_after >= bytes_before:
        return prompt.Decision(
            reason="frozen replay does not reduce request bytes")
    tokens_before = request_tokens(baseline, tokenizer=tokenizer_name)
    tokens_after = request_tokens(outbound, tokenizer=tokenizer_name)
    weighted_before = weighted_cost(
        input_tokens=tokens_before, restores=restores, retries=retries,
        weights=weights)
    weighted_after = weighted_cost(
        input_tokens=tokens_after, restores=restores, retries=retries,
        weights=weights)
    records: list[dict[str, object]] = [{
        "layer": "frozen_prefix",
        "name": "frozen_prefix",
        "applied": True,
        "changed": True,
        "saved_bytes": max(0, bytes_before - bytes_after),
        "saved_tokens": max(0, tokens_before - tokens_after),
        "net_weighted_cost": round(weighted_before - weighted_after, 6),
        "cache_penalty": 0.0,
        "output_benefit": 0.0,
        "reason": f"replayed frozen prefix of {consumed} raw message(s)",
    }]
    records.extend(suffix_layers)
    # The frozen prefix already passed the mode's floor when it was accepted
    # and its replay changes none of the sent bytes; the floor above gates any
    # new suffix rewrite. Re-applying a whole-request floor as the conversation
    # grows would refuse a stable prefix and defeat cache replay, so the final
    # replay decision only requires a smaller weighted and byte-sized request.
    if not weighted_after < weighted_before:
        return prompt.Decision(
            reason=("candidate does not lower weighted cost after output "
                    "benefit and cache penalty"),
            bytes_before=bytes_before, bytes_after=bytes_after,
            tokens_before=tokens_before, tokens_after=tokens_after,
            weighted_before=round(weighted_before, 6),
            weighted_after=round(weighted_after, 6),
            layers=records, tokenizer=tokenizer_name, weights=weights.as_dict(),
            baseline_sha256=baseline_digest, output_benefit=0.0,
            cache_penalty=0.0, restores=restores, retries=retries)
    parts = [f"replayed frozen prefix of {consumed} raw message(s)"]
    if suffix_reason:
        parts.append(suffix_reason)
    offset = consumed
    return prompt.Decision(
        request=outbound,
        elided=suffix_elided,
        bytes_before=bytes_before,
        bytes_after=bytes_after,
        reason="; ".join(parts) + "; originals still in the session and in the store",
        messages=sorted(set(offset + int(i) for i in suffix_messages
                            if isinstance(i, int))),
        tokens_before=tokens_before,
        tokens_after=tokens_after,
        weighted_before=round(weighted_before, 6),
        weighted_after=round(weighted_after, 6),
        layers=records,
        tokenizer=tokenizer_name,
        weights=weights.as_dict(),
        baseline_sha256=baseline_digest,
        output_benefit=0.0,
        cache_penalty=0.0,
        restores=restores,
        retries=retries,
    )


def optimize_request(request: dict, *, cfg: config.Config | None = None,
                     retain=None, weights: CostWeights | None = None,
                     cached_prefix_tokens: int = 0,
                     expected_output_tokens: int = 0,
                     output_saving_fraction: float = 0.0,
                     expected_output_confidence: float = 1.0,
                     restores: int = 0, retries: int = 0,
                     min_saving_percent: int | None = None,
                     inject_policy: bool = False,
                     cache_state: object = None,
                     frozen_state: object = None,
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
        state = _cache_state.coerce_request_state(
            cache_state if cache_state is not None else frozen_state)
        effective_cached = 0
        try:
            effective_cached = max(0, int(cached_prefix_tokens or 0))
        except (TypeError, ValueError):
            effective_cached = 0
        if state is not None:
            effective_cached = max(effective_cached,
                                   max(0, int(state.cached_prefix_tokens)))
            if _cache_state.frozen_matches_request(request, state):
                try:
                    frozen_decision = _optimize_with_frozen(
                        request, cfg=cfg, retain=retain, weights=w,
                        state=state, tokenizer_name=tokenizer_name,
                        restores=restores, retries=retries,
                        min_saving_percent=min_saving_percent)
                except Exception as exc:
                    logger.debug("sutra: frozen prefix replay failed open: %s",
                                 type(exc).__name__)
                    frozen_decision = None
                if frozen_decision is not None:
                    return frozen_decision
        return _optimize_request_core(
            request, cfg=cfg, retain=retain, weights=w,
            cached_prefix_tokens=effective_cached,
            expected_output_tokens=expected_output_tokens,
            output_saving_fraction=output_saving_fraction,
            expected_output_confidence=expected_output_confidence,
            restores=restores, retries=retries,
            min_saving_percent=min_saving_percent,
            inject_policy=inject_policy,
            _message_groups=_message_groups,
            _message_count=_message_count,
        )
    except Exception as exc:  # fail open: never break a request
        logger.debug("sutra: hybrid optimizer failed open", exc_info=True)
        return prompt.Decision(reason=f"optimizer error: {type(exc).__name__}")


__all__ = ["CostWeights", "weighted_cost", "request_tokens", "optimize_request"]
