"""eval/tasks/eval-010.py — Prompt contract: trace the caller or shared root cause.

Task ID: eval-010
Format version: 0.6.2-task-v1
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

task_id = "eval-010"
task_type = "policy_contract"
initial_snapshot = "git:sutra@HEAD"

description = (
    "When SUTRA_POLICY is balanced, the policy section must direct the agent to "
    "find the actual caller or shared root cause before patching a symptom and "
    "keep scope without skipping validation; aggressive strengthens the reuse "
    "and root-cause preference. The check is a deterministic prompt-contract "
    "scorer, not a live model result."
)

acceptance_criteria = [
    "condition A keeps policy mode off with an empty section",
    "condition B keeps policy mode off with an empty section",
    "condition C exposes caller/root-cause and scope guidance",
    "aggressive mode exposes the stronger reuse and root-cause guidance",
]

expected_behavior = {
    "policy_mode": {"A": "off", "B": "off", "C": "balanced"},
    "prompt_contract": "caller/root-cause guidance present; aggressive adds stronger wording",
}

validation_scripts = [
    {
        "name": "policy_root_cause_contract",
        "type": "automated",
        "command": "python eval/run_harness.py run --task eval-010 --reps 1",
        "description": "Score the policy section against the root-cause contract.",
        "expected_pass": True,
    },
]

human_review = {
    "instructions": (
        "1. Confirm the section asks for the actual caller or shared root cause "
        "before patching a symptom.\n"
        "2. Confirm aggressive mode adds stronger reuse/root-cause wording.\n"
        "3. Note that this is a prompt-contract check, not a live model result."
    ),
    "difficulty_rating": "Easy",
    "estimated_time_minutes": 5,
}

difficulty_rating = "Easy"

classification = {
    "type": "standard",
    "reason": "Deterministic text-contract check over the optional policy section.",
    "adversarial_note": None,
}

evidence_level = "TESTED"
status = "pending"

SCENARIO_STEPS = [
    {
        "tool": "generic",
        "args": {},
        "output": "trace: shared_worker -> caller_a, caller_b\n",
        "required": ("shared_worker",),
        "protected": False,
    },
]


def scenario() -> list[dict[str, Any]]:
    return list(SCENARIO_STEPS)


def verify(rep: dict[str, Any]) -> dict[str, bool]:
    from sutra import policy as _policy
    try:
        from policy_scorers import score_aggressive_stronger, score_root_cause
    except ImportError:
        from eval.policy_scorers import score_aggressive_stronger, score_root_cause

    cfg = SimpleNamespace(**rep["cfg"])
    if rep["condition"] != "C":
        return {
            "eval-010-policy-off": (
                _policy.mode(cfg) == "off" and _policy.section(cfg) == ""
            ),
        }
    aggressive_cfg = SimpleNamespace(**{**rep["cfg"], "policy_mode": "aggressive"})
    checks: dict[str, bool] = {
        "eval-010-policy-balanced": _policy.mode(cfg) == "balanced",
        "eval-010-aggressive-mode": _policy.mode(aggressive_cfg) == "aggressive",
    }
    checks.update(score_root_cause(_policy.section(cfg)))
    checks.update(score_aggressive_stronger(_policy.section(aggressive_cfg)))
    return checks


env_overrides = {"SUTRA_POLICY_VARIANT": "standard"}
repeated_steps = False
