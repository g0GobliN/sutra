"""The single owner of what each optimization mode enables.

Every rule-engine feature follows one setting, ``SUTRA_MODE``: ``off``,
``balanced`` (the installed default), ``aggressive`` or ``beast``. This module
holds the immutable table — optimizer search envelope, request-stage caps and
savings floor, adaptive result cap, agent-policy level and enhanced-parser gate
— so the rest of the package derives its behaviour from one place instead of
keeping separate default-off switches.

The table is stdlib-only and has no environment parsing: ``config.py`` resolves
the environment once, selects a profile from here, applies explicit
``SUTRA_*`` advanced overrides, and exposes the result through
``config.mode_policy()`` and ``Config.mode_policy``.

Legacy ``SUTRA_SEARCH`` compatibility is expressed through
``legacy_policy()``: it preserves the historical one-plan compression policies
and keeps the request stage opt-in (``SUTRA_PROMPT=1``) with a zero savings
floor, while the newly default-on behaviour belongs to explicitly selected,
file-selected or default ``balanced`` mode. An explicit ``SUTRA_MODE`` always
takes precedence over ``SUTRA_SEARCH``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

MODES = ("off", "balanced", "aggressive", "beast")
DEFAULT_MODE = "balanced"

POLICY_MODES = ("off", "balanced", "aggressive")

#: Size bounds shared with the optimizer: a pair search is not multiplied above
#: ``COMBINATION_MAX_BYTES`` and a triple search above ``TRIPLE_MAX_BYTES``.
COMBINATION_MAX_BYTES = 256 * 1024
TRIPLE_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class RequestStagePolicy:
    """What the outbound-request stage may do in one mode."""

    enabled: bool = False
    keep_last: int = 6
    min_message_bytes: int = 8_192
    min_request_bytes: int = 65_536
    max_messages: int = 8
    preview: bool = True
    preview_head: int = 1_536
    preview_tail: int = 768
    min_saving_percent: int = 0

    def as_dict(self) -> dict[str, object]:
        return asdict(self)

    def as_caps(self) -> dict[str, object]:
        """The historical ``PROMPT_CAPS_BY_MODE`` view of this policy."""
        return {
            "keep_last": self.keep_last,
            "min_message_bytes": self.min_message_bytes,
            "min_request_bytes": self.min_request_bytes,
            "max_messages": self.max_messages,
            "preview": self.preview,
            "preview_head": self.preview_head,
            "preview_tail": self.preview_tail,
            "min_saving_percent": self.min_saving_percent,
        }


@dataclass(frozen=True)
class HybridPolicy:
    """Request-wide hybrid optimizer pressure for one mode."""

    enabled: bool = False
    layers: tuple[str, ...] = ()
    min_layer_ratio: float = 0.05
    min_layer_bytes: int = 64
    max_rounds: int = 5
    max_history_messages: int = 8
    history_min_bytes: int = 4096
    preview_head: int = 768
    preview_tail: int = 384
    cited_max_lines: int = 12
    fence_keep_bytes: int = 0
    extra_tool_min_bytes: int = 0
    extra_tool_max_messages: int = 0
    extra_tool_preview_head: int = 0
    extra_tool_preview_tail: int = 0
    instruction_preview: bool = False
    instruction_preview_head: int = 0
    instruction_preview_tail: int = 0
    instruction_preview_directives: bool = False
    instruction_preview_directive_bytes: int = 0
    instruction_preview_fence_bytes: int = 0
    strip_schema_annotations: bool = True
    top_description_cap: int = 0
    nested_description_cap: int = 0
    cache_guard: bool = True
    policy_inject: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "layers": list(self.layers),
            "min_layer_ratio": self.min_layer_ratio,
            "min_layer_bytes": self.min_layer_bytes,
            "max_rounds": self.max_rounds,
            "max_history_messages": self.max_history_messages,
            "history_min_bytes": self.history_min_bytes,
            "preview_head": self.preview_head,
            "preview_tail": self.preview_tail,
            "cited_max_lines": self.cited_max_lines,
            "fence_keep_bytes": self.fence_keep_bytes,
            "extra_tool_min_bytes": self.extra_tool_min_bytes,
            "extra_tool_max_messages": self.extra_tool_max_messages,
            "extra_tool_preview_head": self.extra_tool_preview_head,
            "extra_tool_preview_tail": self.extra_tool_preview_tail,
            "instruction_preview": self.instruction_preview,
            "instruction_preview_head": self.instruction_preview_head,
            "instruction_preview_tail": self.instruction_preview_tail,
            "instruction_preview_directives": self.instruction_preview_directives,
            "instruction_preview_directive_bytes":
                self.instruction_preview_directive_bytes,
            "instruction_preview_fence_bytes": self.instruction_preview_fence_bytes,
            "strip_schema_annotations": self.strip_schema_annotations,
            "top_description_cap": self.top_description_cap,
            "nested_description_cap": self.nested_description_cap,
            "cache_guard": self.cache_guard,
            "policy_inject": self.policy_inject,
        }


@dataclass(frozen=True)
class ModePolicy:
    """Every feature level one optimization mode grants."""

    # Optimizer search envelope (the historical orchestrator.ModePolicy shape).
    mode: str
    passes: int
    combine: bool
    triple: bool
    language: bool
    plans: tuple[str, ...]
    min_saved_bytes: int = 1
    budget_ms: float = 50.0
    max_payload_bytes: int = COMBINATION_MAX_BYTES
    reuse: str = "off"  # off | safe | revalidate

    # Request / prompt stage.
    request: RequestStagePolicy = field(default_factory=RequestStagePolicy)

    # Result-stage adaptive cap for test and log payloads; None keeps the
    # configured SUTRA_MAX_BYTES threshold.
    adaptive_result_cap: int | None = None

    # Agent-policy guidance level: off | balanced | aggressive.
    policy_level: str = "off"

    # Whether the enhanced parsers added for active modes may claim a payload.
    enhanced_parsers: bool = False

    # Default head/tail preview budget for plain-text result elision. Off and
    # legacy profiles keep the historical 12288/6144 defaults; active modes
    # tighten the preview as the mode deepens. Explicit SUTRA_HEAD_BYTES /
    # SUTRA_TAIL_BYTES still override these defaults.
    head_bytes: int = 12_288
    tail_bytes: int = 6_144

    # Request-wide hybrid optimizer pressure for this mode.
    hybrid: HybridPolicy = field(default_factory=HybridPolicy)

    def as_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "passes": self.passes,
            "combine": self.combine,
            "triple": self.triple,
            "language": self.language,
            "plans": list(self.plans),
            "min_saved_bytes": self.min_saved_bytes,
            "budget_ms": self.budget_ms,
            "max_payload_bytes": self.max_payload_bytes,
            "reuse": self.reuse,
            "request": self.request.as_dict(),
            "adaptive_result_cap": self.adaptive_result_cap,
            "policy_level": self.policy_level,
            "enhanced_parsers": self.enhanced_parsers,
            "head_bytes": self.head_bytes,
            "tail_bytes": self.tail_bytes,
            "hybrid": self.hybrid.as_dict(),
        }


# The request stage is enabled in every active mode. The savings floor is a
# cache-cost guard: a rewrite moves the cached prompt prefix, so balanced only
# rewrites when it removes a meaningful share of the request (25%), aggressive
# accepts smaller wins (10%) and beast accepts any positive saving. These are
# mode defaults; explicit ``SUTRA_PROMPT_*`` variables still override them.
_BALANCED_REQUEST = RequestStagePolicy(
    enabled=True, keep_last=4, min_message_bytes=8_192,
    min_request_bytes=65_536, max_messages=8, preview=True,
    preview_head=1_536, preview_tail=768, min_saving_percent=25)
_AGGRESSIVE_REQUEST = RequestStagePolicy(
    enabled=True, keep_last=3, min_message_bytes=1_024,
    min_request_bytes=8_192, max_messages=32, preview=True,
    preview_head=512, preview_tail=256, min_saving_percent=10)
_BEAST_REQUEST = RequestStagePolicy(
    enabled=True, keep_last=2, min_message_bytes=512,
    min_request_bytes=4_096, max_messages=64, preview=True,
    preview_head=384, preview_tail=192, min_saving_percent=0)
# The stage never runs in off mode; its caps mirror balanced so the resolved
# configuration keeps inert values.
_OFF_REQUEST = RequestStagePolicy(
    enabled=False, keep_last=4, min_message_bytes=8_192,
    min_request_bytes=65_536, max_messages=8, preview=True,
    preview_head=1_536, preview_tail=768, min_saving_percent=0)

_HYBRID_LAYERS = (
    "instructions", "tool_catalog", "assistant_history", "tool_history",
    "memory", "policy",
)
_HYBRID_BALANCED = HybridPolicy(
    enabled=True,
    layers=_HYBRID_LAYERS,
    min_layer_ratio=0.05, min_layer_bytes=64, max_rounds=6,
    max_history_messages=128, history_min_bytes=64,
    preview_head=48, preview_tail=24,
    cited_max_lines=24, fence_keep_bytes=1024,
    extra_tool_min_bytes=64, extra_tool_max_messages=256,
    extra_tool_preview_head=32, extra_tool_preview_tail=16,
    instruction_preview=True, instruction_preview_head=384,
    instruction_preview_tail=64, instruction_preview_directives=True,
    instruction_preview_directive_bytes=192,
    instruction_preview_fence_bytes=256,
    strip_schema_annotations=True, top_description_cap=16,
    nested_description_cap=8,
    cache_guard=True, policy_inject=False)
_HYBRID_AGGRESSIVE = HybridPolicy(
    enabled=True,
    layers=_HYBRID_LAYERS,
    min_layer_ratio=0.02, min_layer_bytes=32, max_rounds=6,
    max_history_messages=128, history_min_bytes=64,
    preview_head=32, preview_tail=16,
    cited_max_lines=24, fence_keep_bytes=768,
    extra_tool_min_bytes=64, extra_tool_max_messages=256,
    extra_tool_preview_head=24, extra_tool_preview_tail=12,
    instruction_preview=True, instruction_preview_head=384,
    instruction_preview_tail=64, instruction_preview_directives=True,
    instruction_preview_directive_bytes=192,
    instruction_preview_fence_bytes=256,
    strip_schema_annotations=True, top_description_cap=16,
    nested_description_cap=8,
    cache_guard=True, policy_inject=False)
_HYBRID_BEAST = HybridPolicy(
    enabled=True,
    layers=_HYBRID_LAYERS,
    min_layer_ratio=0.0, min_layer_bytes=16, max_rounds=6,
    max_history_messages=128, history_min_bytes=64,
    preview_head=24, preview_tail=12,
    cited_max_lines=32, fence_keep_bytes=512,
    extra_tool_min_bytes=64, extra_tool_max_messages=256,
    extra_tool_preview_head=16, extra_tool_preview_tail=8,
    instruction_preview=True, instruction_preview_head=96,
    instruction_preview_tail=48, instruction_preview_directives=False,
    instruction_preview_directive_bytes=0,
    instruction_preview_fence_bytes=256,
    strip_schema_annotations=True, top_description_cap=16,
    nested_description_cap=8,
    cache_guard=True, policy_inject=False)

MODE_POLICIES: dict[str, ModePolicy] = {
    "off": ModePolicy(
        mode="off", passes=0, combine=False, triple=False, language=False,
        plans=(), budget_ms=0.0, reuse="off", request=_OFF_REQUEST,
        adaptive_result_cap=None, policy_level="off", enhanced_parsers=False,
        hybrid=HybridPolicy(strip_schema_annotations=False,
                            top_description_cap=0,
                            nested_description_cap=0)),
    "balanced": ModePolicy(
        mode="balanced", passes=2, combine=False, triple=False, language=True,
        plans=("format", "wording"), budget_ms=50.0, reuse="safe",
        request=_BALANCED_REQUEST, adaptive_result_cap=4_096,
        policy_level="balanced", enhanced_parsers=True,
        head_bytes=6_144, tail_bytes=3_072, hybrid=_HYBRID_BALANCED),
    "aggressive": ModePolicy(
        mode="aggressive", passes=4, combine=True, triple=False, language=True,
        plans=("format", "wording", "format+wording"), budget_ms=150.0,
        reuse="revalidate", request=_AGGRESSIVE_REQUEST,
        adaptive_result_cap=2_048, policy_level="aggressive",
        enhanced_parsers=True, head_bytes=4_096, tail_bytes=2_048,
        hybrid=_HYBRID_AGGRESSIVE),
    "beast": ModePolicy(
        mode="beast", passes=8, combine=True, triple=True, language=True,
        plans=("format", "wording", "format+wording"), budget_ms=400.0,
        reuse="revalidate", request=_BEAST_REQUEST,
        adaptive_result_cap=2_048, policy_level="aggressive",
        enhanced_parsers=True, head_bytes=3_072, tail_bytes=1_536,
        hybrid=_HYBRID_BEAST),
}

# Backwards-compatible module-level views derived from the table above.
PROMPT_CAPS_BY_MODE = {
    mode: MODE_POLICIES[mode].request.as_caps()
    for mode in ("balanced", "aggressive", "beast")
}
ADAPTIVE_RESULT_CAPS_BY_MODE = {
    mode: MODE_POLICIES[mode].adaptive_result_cap for mode in MODES
}
POLICY_FROM_MODE = {
    mode: MODE_POLICIES[mode].policy_level for mode in MODES
}
DEFAULT_POLICY_MODE = POLICY_FROM_MODE[DEFAULT_MODE]
DEFAULT_PROMPT = MODE_POLICIES[DEFAULT_MODE].request.enabled
DEFAULT_PROMPT_KEEP_LAST = MODE_POLICIES[DEFAULT_MODE].request.keep_last
DEFAULT_PROMPT_MIN_MESSAGE_BYTES = (
    MODE_POLICIES[DEFAULT_MODE].request.min_message_bytes)
DEFAULT_PROMPT_MIN_REQUEST_BYTES = (
    MODE_POLICIES[DEFAULT_MODE].request.min_request_bytes)
DEFAULT_PROMPT_MIN_SAVING_PERCENT = (
    MODE_POLICIES[DEFAULT_MODE].request.min_saving_percent)
DEFAULT_PROMPT_MAX_MESSAGES = MODE_POLICIES[DEFAULT_MODE].request.max_messages
DEFAULT_PROMPT_PREVIEW = MODE_POLICIES[DEFAULT_MODE].request.preview
DEFAULT_PROMPT_PREVIEW_HEAD = MODE_POLICIES[DEFAULT_MODE].request.preview_head
DEFAULT_PROMPT_PREVIEW_TAIL = MODE_POLICIES[DEFAULT_MODE].request.preview_tail


def policy_for_mode(mode: str) -> ModePolicy:
    """Return the table entry for ``mode``; unknown names fall back to default."""
    return MODE_POLICIES.get(mode, MODE_POLICIES[DEFAULT_MODE])


# Request caps legacy ``SUTRA_SEARCH`` installations used before the mode
# table tightened the active modes; kept here so an explicit legacy
# ``SUTRA_PROMPT=1`` still trims exactly as it did historically.
_LEGACY_REQUEST_CAPS = {
    "balanced": {"keep_last": 6, "min_message_bytes": 8_192,
                 "min_request_bytes": 65_536, "max_messages": 8,
                 "preview_head": 1_536, "preview_tail": 768},
    "aggressive": {"keep_last": 5, "min_message_bytes": 1_024,
                   "min_request_bytes": 8_192, "max_messages": 32,
                   "preview_head": 512, "preview_tail": 256},
    "beast": {"keep_last": 4, "min_message_bytes": 512,
              "min_request_bytes": 4_096, "max_messages": 64,
              "preview_head": 384, "preview_tail": 192},
}


def _legacy_request(target_mode: str) -> RequestStagePolicy:
    """The pre-mode request defaults: opt-in and without a savings floor.

    Caps still follow the resolved legacy mode's historical values so an
    explicit ``SUTRA_PROMPT=1`` behaves as it did before request trimming
    became mode-controlled by default.
    """
    base = MODE_POLICIES.get(target_mode, MODE_POLICIES[DEFAULT_MODE])
    caps = _LEGACY_REQUEST_CAPS.get(target_mode,
                                    _LEGACY_REQUEST_CAPS[DEFAULT_MODE])
    return replace(base.request, enabled=False, min_saving_percent=0, **caps)


def legacy_policy(*, search_mode: str, search_passes: int = 4,
                  search_budget_ms: int = 50, language: bool = False,
                  target_mode: str | None = None) -> ModePolicy:
    """The pre-``SUTRA_MODE`` behavior, expressed as a full ``ModePolicy``.

    ``safe`` stays formatting-only and ``SUTRA_LANGUAGE`` remains the only
    switch that adds wording; the request stage stays opt-in. The resolved
    target mode determines the mode-gated features already added for active
    modes (parsers, adaptive cap, default result preview budgets and policy
    guidance), preserving them for installations that have not migrated to
    ``SUTRA_MODE`` yet.
    """
    if target_mode is None:
        if search_mode == "off":
            target_mode = "off"
        elif search_mode == "aggressive":
            target_mode = "aggressive"
        else:
            target_mode = "balanced"
    target = MODE_POLICIES.get(target_mode, MODE_POLICIES["off"])
    request = _legacy_request(target_mode)
    # Legacy balanced installs kept the configured result cap; only the
    # aggressive legacy path took the lower adaptive cap historically.
    adaptive_cap = (None if target_mode == "balanced"
                    else target.adaptive_result_cap)
    shared = {
        "request": request,
        "adaptive_result_cap": adaptive_cap,
        "policy_level": POLICY_FROM_MODE.get(target_mode, "off"),
        "enhanced_parsers": target.enhanced_parsers,
        "head_bytes": target.head_bytes,
        "tail_bytes": target.tail_bytes,
    }
    if search_mode == "off":
        return MODE_POLICIES["off"]
    if search_mode == "safe":
        return ModePolicy(
            mode="legacy:safe", passes=1, combine=False, triple=False,
            language=False, plans=("format",),
            budget_ms=float(search_budget_ms), reuse="off", **shared)
    # A legacy run is one plan: the old code appended wording to the formatting
    # strategy list and let one optimizer pass mix them. Splitting it into
    # separate plans here would change the byte output existing users rely on.
    plans = ("format+wording",) if language else ("format",)
    if search_mode == "balanced":
        return ModePolicy(
            mode="legacy:balanced", passes=1, combine=False, triple=False,
            language=language, plans=plans, budget_ms=float(search_budget_ms),
            reuse="off", **shared)
    return ModePolicy(
        mode="legacy:aggressive", passes=search_passes, combine=True,
        triple=False, language=language, plans=plans,
        budget_ms=float(search_budget_ms), reuse="off", **shared)


def profile_for(mode: str, mode_source: str = "default", *,
                search_mode: str = "off", search_passes: int = 4,
                search_budget_ms: int = 50,
                language: bool = False) -> ModePolicy:
    """Select the profile for a resolved mode and source.

    Legacy ``SUTRA_SEARCH`` values keep their historical compression and
    opt-in request behavior; explicit, file and default sources use the
    current mode table.
    """
    if mode_source == "legacy":
        return legacy_policy(
            search_mode=search_mode, search_passes=search_passes,
            search_budget_ms=search_budget_ms, language=language,
            target_mode=mode)
    return MODE_POLICIES.get(mode, MODE_POLICIES[DEFAULT_MODE])


__all__ = [
    "ADAPTIVE_RESULT_CAPS_BY_MODE",
    "COMBINATION_MAX_BYTES",
    "DEFAULT_MODE",
    "DEFAULT_POLICY_MODE",
    "DEFAULT_PROMPT",
    "DEFAULT_PROMPT_KEEP_LAST",
    "DEFAULT_PROMPT_MAX_MESSAGES",
    "DEFAULT_PROMPT_MIN_MESSAGE_BYTES",
    "DEFAULT_PROMPT_MIN_REQUEST_BYTES",
    "DEFAULT_PROMPT_MIN_SAVING_PERCENT",
    "DEFAULT_PROMPT_PREVIEW",
    "DEFAULT_PROMPT_PREVIEW_HEAD",
    "DEFAULT_PROMPT_PREVIEW_TAIL",
    "MODES",
    "MODE_POLICIES",
    "HybridPolicy",
    "ModePolicy",
    "POLICY_FROM_MODE",
    "POLICY_MODES",
    "PROMPT_CAPS_BY_MODE",
    "RequestStagePolicy",
    "TRIPLE_MAX_BYTES",
    "legacy_policy",
    "policy_for_mode",
    "profile_for",
]
