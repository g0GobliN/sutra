"""Optional cost-aware execution guidance for the agent, not for its output.

The compression engine acts on a tool result after it exists. This module is
the independent policy layer: a short, clearly marked block of guidance that
Hermes freezes into each new session prompt through its documented
``register_system_prompt_section`` plugin API. Setting
``SUTRA_POLICY_UNIFORM=1`` additionally enables the experimental uniform
carrier: every supported host receives the same ``section(cfg)`` text through
its own prompt or request seam, with the ``SUTRA cost policy`` marker preventing
duplicates. Nothing here rewrites a prompt the host built itself, and nothing
here writes a user's configuration.

Three modes, derived from the unified optimization mode when ``SUTRA_POLICY``
is unset (``off`` -> ``off``, ``balanced`` -> ``balanced``,
``aggressive``/``beast`` -> ``aggressive``):

``off``
    No guidance at all. The registered callable returns an empty string, which
    Hermes skips, so the prompt is byte-identical to a session without SUTRA.
    ``SUTRA_MODE=off`` and ``SUTRA_ENABLED=0`` always resolve here.
``balanced``
    The installed default: reuse valid information, read narrowly, inspect
    existing code and reuse helpers or contracts, find the root cause, avoid
    redundant calls, keep the evidence the task requires.
``aggressive``
    Adds stronger preferences about planning, combined checks, retrieval paging
    and extending existing helpers or contracts. It never permits skipping
    required work.

The text is deliberately guidance, not instruction replacement: it says that
the host's system and developer instructions, the user's task and repository
rules take precedence, and it names the work that must never be skipped. An
optimization that produces a cheaper but incorrect or incomplete answer is a
failure, so the safeguards are part of every non-off mode.

Injection is bounded and reversible:

- The section id is stable (``sutra-cost-policy``), so a second registration
  cannot append a duplicate. Hermes rejects a duplicate id; this module catches
  that and leaves the existing section alone.
- The content is a callable, resolved per new session, so a mode or
  ``SUTRA_POLICY`` change takes effect in the next session without editing
  anything.
- If the installed Hermes build has no system-prompt-section API, registration
  returns False and the plugin's compression and recovery keep working; with
  the uniform carrier selected, the request middleware appends the same text
  instead.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

from . import config

logger = logging.getLogger(__name__)

SECTION_ID = "sutra-cost-policy"
MARKER = "SUTRA cost policy"
POLICY_START = re.compile(r"(?m)^SUTRA cost policy \(mode: [a-z]+\)")
POSITION = "after_memory"
# Hermes caps a plugin section at 4,000 characters. Keeping the same bound here
# means a section this module accepts is one the host will accept.
MAX_SECTION_CHARS = 4_000

OFF = "off"
BALANCED = "balanced"
AGGRESSIVE = "aggressive"
MODES = (OFF, BALANCED, AGGRESSIVE)

_BALANCED_TEXT = """SUTRA cost policy (mode: balanced)
Managed by SUTRA. Preferences only; system or developer instructions, the
user's task and repository rules win.

Output: answer directly; drop greetings, filler, hedging, recaps, step
narration and restating tool output. Keep exact errors, commands, paths,
identifiers, numbers, uncertainty. Clarity beats compression: use full
sentences for security warnings, irreversible actions, misreadable step order
and confused questions.

Code: read touched code and callers first. Make the smallest working change
that fully solves the task. First ask if code needs to exist, then reuse
existing helpers or contracts, then stdlib or installed dependencies, then one
readable line, then minimum code. Always reuse helpers or contracts before
adding new code. No speculative features, options, abstractions, boilerplate
or unasked docs. Keep existing error handling, validation and a small test or
check for non-trivial logic.

Context: reuse valid retrieved information; re-read only if it changed, was
truncated or fresh evidence is needed. Read only the narrowest useful source;
don't repeat a successful call while inputs, workspace and task are unchanged.
Prefer scoped output (grep, pytest -q, --stat). After [sutra: ...], use
sutra_restore for omitted bytes, not a re-run. Don't repeat passing
verification on unchanged code. Find the actual caller or shared root cause
before patching a symptom, keep scope without skipping validation.

Always preserve correctness: run the tests, checks and security review the task
requires; read errors before fixing; report unfinished or failing work
honestly. Validate input at trust boundaries, never suppress data-loss errors,
preserve accessibility and report requested items. Saving tokens is
never a reason to skip required tests, ignore a security warning or error, omit
required evidence, treat stale output as current, reduce necessary
investigation or conceal unfinished work."""

_AGGRESSIVE_EXTRA = """
- Plan the smallest investigation that settles the answer and run it once.
  Prefer one combined check over overlapping checks giving the same evidence.
- Retrieve only the omitted range you need from a marker; page with start/end
  instead of fetching the whole original.
- Do not narrate steps or re-summarise tool output.
- Be stricter on minimal code and direct prose.
  Extend existing helpers or contracts. Trace the caller or root cause first."""

AGGRESSIVE_TEXT = _BALANCED_TEXT.replace(
    "mode: balanced", "mode: aggressive", 1).replace(
    "\n\nAlways preserve correctness:",
    _AGGRESSIVE_EXTRA + "\n\nAlways preserve correctness:")

_TEXT = {BALANCED: _BALANCED_TEXT, AGGRESSIVE: AGGRESSIVE_TEXT}

# Compact candidates are opt-in so the existing Hermes/default text is
# byte-identical unless the uniform carrier is selected with a variant.
LEAN_BALANCED_TEXT = """SUTRA cost policy (mode: balanced)
Preferences only; system/developer instructions, user task and repository rules win.
Answer directly; no greetings, filler, recaps or restating tool output. Keep exact errors, paths, identifiers, numbers and uncertainty; use clear sentences for security warnings, irreversible actions and confused questions.
Code: read touched code and callers first. Smallest working change: does code need to exist? Reuse helpers/contracts, then stdlib/deps, then one readable line. No speculative features, boilerplate or unasked docs. Keep validation, error handling and a focused test.
Context: reuse valid context; read the narrowest source; don't repeat a successful call while inputs/workspace/task are unchanged; restore [sutra: ...] omissions instead of rerunning; don't repeat passing checks; find the caller/root cause first.
Always preserve correctness: run required tests/checks, read errors first, validate at trust boundaries, never suppress data-loss errors, preserve accessibility, report requested items and unfinished/failing work honestly. Saving tokens never excuses skipping safety."""

LEAN_AGGRESSIVE_TEXT = """SUTRA cost policy (mode: aggressive)
Preferences only; system/developer instructions, user task and repository rules win.
Plan the smallest investigation; combine checks. Answer directly; no greetings, filler, recaps or restating tool output. Keep exact errors, paths, identifiers, numbers and uncertainty; use clear sentences for security warnings, irreversible actions and confused questions.
Code: read touched code and callers first. Smallest working change: does code need to exist? Extend existing helpers/contracts, then stdlib/deps, then one readable line. No speculative features, boilerplate or unasked docs. Keep validation, error handling and a focused test.
Context: reuse valid context; read the narrowest source or needed omitted range; don't repeat a successful call while inputs/workspace/task are unchanged; restore [sutra: ...] omissions instead of rerunning; don't repeat passing checks; trace the caller/root cause first.
Always preserve correctness: run required tests/checks, read errors first, validate at trust boundaries, never suppress data-loss errors, preserve accessibility, report requested items and unfinished/failing work honestly. Saving tokens never excuses skipping safety."""

TINY_BALANCED_TEXT = """SUTRA cost policy (mode: balanced)
Preferences only; system/developer instructions, user task and repository rules win.
Answer directly without filler or restating output; keep exact facts and uncertainty.
Smallest working change: read touched code/callers; ask if code is needed; reuse helpers/contracts, then stdlib/deps, then minimal code; keep validation, error handling and a focused test.
Reuse valid context; read the narrowest source; don't repeat successful calls or passing checks; restore [sutra: ...] omissions instead of rerunning.
Always preserve correctness: required tests/checks, honest failures, trust-boundary validation, no suppressed data-loss errors, accessibility, required evidence. Saving tokens never excuses skipping safety."""

TINY_AGGRESSIVE_TEXT = """SUTRA cost policy (mode: aggressive)
Preferences only; system/developer instructions, user task and repository rules win.
Plan the smallest investigation once; combine checks; answer directly without filler, step narration or restating output; keep exact facts and uncertainty.
Smallest working change: read touched code/callers; extend existing helpers/contracts, then stdlib/deps, then minimal code; keep validation, error handling and a focused test; trace the caller/root cause first.
Reuse valid context; read the narrowest source or needed omitted range; don't repeat successful calls or passing checks; restore [sutra: ...] omissions instead of rerunning.
Always preserve correctness: required tests/checks, honest failures, trust-boundary validation, no suppressed data-loss errors, accessibility, required evidence. Saving tokens never excuses skipping safety."""

POLICY_VARIANTS = ("standard", "lean", "tiny", "compact")
# The combined-mode trial selected lean for balanced and tiny for aggressive.
COMPACT_BALANCED_TEXT = LEAN_BALANCED_TEXT
COMPACT_AGGRESSIVE_TEXT = TINY_AGGRESSIVE_TEXT
_VARIANT_TEXT = {
    "lean": {BALANCED: LEAN_BALANCED_TEXT, AGGRESSIVE: LEAN_AGGRESSIVE_TEXT},
    "tiny": {BALANCED: TINY_BALANCED_TEXT, AGGRESSIVE: TINY_AGGRESSIVE_TEXT},
    "compact": {BALANCED: COMPACT_BALANCED_TEXT, AGGRESSIVE: COMPACT_AGGRESSIVE_TEXT},
}


def mode(cfg: config.Config | None = None) -> str:
    """The effective policy mode.

    ``SUTRA_ENABLED=0`` or ``SUTRA_MODE=off`` turns the guidance off, policy
    included. Otherwise an explicit ``policy_mode`` is used, and an empty value
    derives from the optimization mode. A value outside the documented modes is
    treated as ``off`` rather than guessing.
    """
    cfg = cfg or config.resolve()
    if not cfg.enabled:
        return OFF
    mode_name = str(getattr(cfg, "mode", "") or "").strip().lower()
    if mode_name == "off":
        return OFF
    value = str(getattr(cfg, "policy_mode", "") or "").strip().lower()
    if not value:
        # Single source: the mode policy table, reached through the resolved
        # Config profile or the config module's re-exported mapping.
        profile = getattr(cfg, "mode_policy", None)
        value = (getattr(profile, "policy_level", "")
                 if profile is not None else "")
        if not value:
            value = config.POLICY_FROM_MODE.get(mode_name, OFF)
    return value if value in _TEXT else OFF


def variant(cfg: config.Config | None = None) -> str:
    """The selected text variant (standard, lean, tiny or compact).

    Variants only affect the text when the uniform carrier is selected, so the
    default Hermes section stays byte-identical unless the experiment is on.
    ``compact`` maps balanced to lean and aggressive to tiny, the pair that
    passed the combined mode+policy trial.
    """
    cfg = cfg or config.resolve()
    value = str(getattr(cfg, "policy_variant", "") or "").strip().lower()
    return value if value in POLICY_VARIANTS else "standard"


def section(cfg: config.Config | None = None) -> str:
    """The exact text frozen into a new session prompt; empty in off mode."""
    cfg = cfg or config.resolve()
    current = mode(cfg)
    if not current:
        return ""
    text = _TEXT.get(current, "")
    if uniform_enabled(cfg):
        chosen = variant(cfg)
        # Compact is not shipped for beast by default until an independent beast
        # trial is robustly positive; explicit variant or SUTRA_POLICY overrides
        # still opt in for experiments.
        if (chosen == "compact"
                and str(getattr(cfg, "mode", "") or "").strip().lower() == "beast"
                and not bool(getattr(cfg, "policy_override", False))):
            return ""
        selected = _VARIANT_TEXT.get(chosen)
        if selected:
            text = selected.get(current, text)
    return text


def support(ctx: Any) -> bool:
    """True when the host exposes the section API this module targets."""
    return callable(getattr(ctx, "register_system_prompt_section", None))


def register(ctx: Any, cfg: config.Config | None = None) -> bool:
    """Register the bounded section once; never raise into the plugin loader.

    Registration happens even in off mode so the callable's answer can change
    in a later session without reloading the plugin. In off mode the callable
    returns an empty string, which Hermes skips, so no prompt bytes are added.
    """
    if not support(ctx):
        logger.info(
            "sutra: this Hermes build has no system prompt section API; "
            "cost policy is not injected")
        return False
    try:
        ctx.register_system_prompt_section(
            SECTION_ID, _content, position=POSITION, max_chars=MAX_SECTION_CHARS)
    except Exception as exc:
        # A duplicate id from a previous load, or a host that rejects sections,
        # must never break compression and recovery.
        logger.warning("sutra: could not register the cost policy section: %s", exc)
        return False
    logger.debug("sutra: registered the cost policy section %s", SECTION_ID)
    return True


def _content(_session_info: Any = None) -> str:
    """Resolve the section text for one new session. Never raises."""
    try:
        return section()
    except Exception:  # a broken section is skipped by the host; keep it quiet
        logger.debug("sutra: could not resolve the cost policy section", exc_info=True)
        return ""


def describe(cfg: config.Config | None = None) -> dict[str, Any]:
    """A small, inspectable summary for status output and diagnostics."""
    cfg = cfg or config.resolve()
    current = mode(cfg)
    return {
        "mode": current,
        "section": SECTION_ID,
        "chars": len(section(cfg)),
        "uniform": uniform_enabled(cfg),
        "variant": variant(cfg),
    }


def uniform_enabled(cfg: config.Config | None = None) -> bool:
    """Whether the experimental uniform carrier is selected for this host."""
    cfg = cfg or config.resolve()
    if not getattr(cfg, "enabled", False):
        return False
    if str(getattr(cfg, "mode", "") or "").strip().lower() == "off":
        return False
    return bool(getattr(cfg, "policy_uniform", False))


def carrier_text(cfg: config.Config | None = None) -> str:
    """The exact text a host carrier should add, or empty when not selected."""
    cfg = cfg or config.resolve()
    if not uniform_enabled(cfg):
        return ""
    return section(cfg)


def _walk_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_walk_strings(item))
        return out
    if isinstance(value, dict):
        out = []
        for key in ("text", "content", "value"):
            if key in value:
                out.extend(_walk_strings(value[key]))
        return out
    return []


def request_has_policy(request: Any) -> bool:
    """True when a provider-shaped request already carries the policy block."""
    if not isinstance(request, dict):
        return False
    for key in ("system", "instructions"):
        if any(MARKER in text for text in _walk_strings(request.get(key))):
            return True
    for key in ("messages", "input"):
        items = request.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role not in ("system", "developer"):
                continue
            content = item.get("content", item.get("text"))
            if any(MARKER in text for text in _walk_strings(content)):
                return True
    return False


def split_protected_text(text: str) -> tuple[str, str]:
    """Split a string into compactable prefix and protected policy suffix."""
    if not isinstance(text, str) or MARKER not in text:
        return text, ""
    match = POLICY_START.search(text)
    if match is not None:
        return text[:match.start()], text[match.start():]
    index = text.find(MARKER)
    return text[:index], text[index:]


def _append_to_value(value: Any, text: str) -> Any | None:
    if isinstance(value, str):
        if value.strip():
            return value.rstrip() + "\n\n" + text
        return text
    if isinstance(value, list):
        for block in value:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                block["text"] = block["text"].rstrip() + "\n\n" + text
                return value
        value.append({"type": "text", "text": text})
        return value
    return None


def inject_request(request: dict, cfg: config.Config | None = None, *,
                   provider: str = "") -> dict | None:
    """Return a copy of ``request`` carrying the policy once, or None.

    The policy only enters when the uniform experiment is selected and a
    non-off mode resolves to a non-empty section. A request that already
    contains the marker is returned as None so repeated turns and a host
    prompt section can never duplicate it.
    """
    cfg = cfg or config.resolve()
    text = carrier_text(cfg)
    if not isinstance(request, dict) or not text:
        return None
    if request_has_policy(request):
        return None
    candidate = copy.deepcopy(request)
    # Anthropic Messages uses a top-level system field and forbids a system
    # role inside messages, so keep that shape when the caller names it.
    if provider == "anthropic":
        system = candidate.get("system")
        appended = _append_to_value(system, text)
        if appended is not None:
            candidate["system"] = appended
            return candidate
        if system is None:
            candidate["system"] = text
            return candidate
    for key in ("system", "instructions"):
        if key not in candidate:
            continue
        appended = _append_to_value(candidate[key], text)
        if appended is not None:
            candidate[key] = appended
            return candidate
    for key in ("messages", "input"):
        items = candidate.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or item.get("role") not in (
                    "system", "developer"):
                continue
            content = item.get("content")
            if isinstance(content, str):
                item["content"] = content.rstrip() + "\n\n" + text
                return candidate
            if isinstance(content, list):
                appended = _append_to_value(content, text)
                if appended is not None:
                    item["content"] = appended
                    return candidate
                continue
            if "content" not in item:
                continue
        if key == "messages":
            items.insert(0, {"role": "system", "content": text})
        else:
            items.insert(0, {"role": "system", "content": text})
        return candidate
    existing = candidate.get("instructions")
    if existing is None:
        candidate["instructions"] = text
        return candidate
    appended = _append_to_value(existing, text)
    if appended is not None:
        candidate["instructions"] = appended
        return candidate
    if provider == "anthropic" and candidate.get("system") is None:
        candidate["system"] = text
        return candidate
    return None


__all__ = [
    "AGGRESSIVE",
    "AGGRESSIVE_TEXT",
    "BALANCED",
    "COMPACT_AGGRESSIVE_TEXT",
    "COMPACT_BALANCED_TEXT",
    "LEAN_AGGRESSIVE_TEXT",
    "LEAN_BALANCED_TEXT",
    "MARKER",
    "MAX_SECTION_CHARS",
    "MODES",
    "OFF",
    "POLICY_VARIANTS",
    "POSITION",
    "SECTION_ID",
    "TINY_AGGRESSIVE_TEXT",
    "TINY_BALANCED_TEXT",
    "carrier_text",
    "describe",
    "inject_request",
    "mode",
    "register",
    "request_has_policy",
    "section",
    "split_protected_text",
    "support",
    "uniform_enabled",
    "variant",
]
