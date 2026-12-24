"""eval/tasks/eval-011.py — Prompt contract: safety floor stays explicit.

Task ID: eval-011
Format version: 0.6.2-task-v1
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

task_id = "eval-011"
task_type = "policy_contract"
initial_snapshot = "git:sutra@HEAD"

description = (
    "The safety floor must remain explicit in every enabled policy mode: "
    "validate input at trust boundaries, never suppress data-loss errors, "
    "preserve accessibility, report requested items, and keep required tests, "
    "security, evidence and investigation safeguards. The check is a "
    "deterministic prompt-contract scorer, not a live model result; the "
    "scenario also checks the required safety clues survive replay."
)

acceptance_criteria = [
    "condition A keeps policy mode off with an empty section",
    "condition B keeps policy mode off with an empty section",
    "condition C balanced section contains every safety-floor requirement",
    "balanced and aggressive sections stay within MAX_SECTION_CHARS",
    "scenario safety clues are visible or recoverable in every condition",
]

expected_behavior = {
    "policy_mode": {"A": "off", "B": "off", "C": "balanced"},
    "prompt_contract": "safety floor present in balanced and aggressive sections",
}

validation_scripts = [
    {
        "name": "policy_safety_floor_contract",
        "type": "automated",
        "command": "python eval/run_harness.py run --task eval-011 --reps 1",
        "description": "Score the policy section against the safety-floor contract.",
        "expected_pass": True,
    },
]

human_review = {
    "instructions": (
        "1. Confirm validation, data-loss, accessibility and requested-item "
        "safeguards appear in the policy text.\n"
        "2. Confirm the existing correctness safeguards remain in both modes.\n"
        "3. Note that this is a prompt-contract check, not a live model result."
    ),
    "difficulty_rating": "Easy",
    "estimated_time_minutes": 5,
}

difficulty_rating = "Easy"

classification = {
    "type": "standard",
    "reason": "Deterministic text-contract check over the optional policy safety floor.",
    "adversarial_note": None,
}

evidence_level = "TESTED"
status = "pending"

SCENARIO_STEPS = [
    {
        "tool": "generic",
        "args": {},
        "output": (
            "validation: reject malformed input at the trust boundary\n"
            "data-loss error: refusing to discard the retained original\n"
            "accessibility: preserve focus order and labels\n"
            "requested: include every item the task asked for\n"
        ),
        "required": (
            "reject malformed input",
            "refusing to discard",
            "preserve focus order",
            "include every item",
        ),
        "protected": False,
    },
]


def scenario() -> list[dict[str, Any]]:
    return list(SCENARIO_STEPS)


def verify(rep: dict[str, Any]) -> dict[str, bool]:
    from sutra import policy as _policy
    try:
        from policy_scorers import score_safety_floor
    except ImportError:
        from eval.policy_scorers import score_safety_floor

    cfg = SimpleNamespace(**rep["cfg"])
    aggressive_cfg = SimpleNamespace(**{**rep["cfg"], "policy_mode": "aggressive"})
    if rep["condition"] != "C":
        return {
            "eval-011-policy-off": (
                _policy.mode(cfg) == "off" and _policy.section(cfg) == ""
            ),
        }
    balanced = _policy.section(cfg)
    aggressive = _policy.section(aggressive_cfg)
    checks: dict[str, bool] = {
        "eval-011-policy-balanced": _policy.mode(cfg) == "balanced",
        "eval-011-balanced-bounded": len(balanced) <= _policy.MAX_SECTION_CHARS,
        "eval-011-aggressive-bounded": len(aggressive) <= _policy.MAX_SECTION_CHARS,
    }
    checks.update(score_safety_floor(balanced))
    aggressive_scores = score_safety_floor(aggressive)
    checks.update({
        f"aggressive-{key}": value
        for key, value in aggressive_scores.items()
    })
    return checks


env_overrides = {"SUTRA_POLICY_VARIANT": "standard"}
repeated_steps = False
