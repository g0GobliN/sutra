"""eval/tasks/eval-009.py — Prompt contract: prefer existing helpers and contracts.

Task ID: eval-009
Format version: 0.6.2-task-v1
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

task_id = "eval-009"
task_type = "policy_contract"
initial_snapshot = "git:sutra@HEAD"

description = (
    "When SUTRA_POLICY is balanced, the policy section must tell the agent to "
    "inspect existing code and reuse helpers or contracts before adding code or "
    "a dependency. The check is a deterministic prompt-contract scorer, not a "
    "live model result; under off modes the section is empty."
)

acceptance_criteria = [
    "condition A keeps policy mode off with an empty section",
    "condition B keeps policy mode off with an empty section",
    "condition C exposes balanced guidance to reuse helpers or contracts and avoid dependencies",
    "no live model behaviour is claimed by this check",
]

expected_behavior = {
    "policy_mode": {"A": "off", "B": "off", "C": "balanced"},
    "prompt_contract": "helper reuse and dependency guidance present under C",
}

validation_scripts = [
    {
        "name": "policy_helper_reuse_contract",
        "type": "automated",
        "command": "python eval/run_harness.py run --task eval-009 --reps 1",
        "description": "Score the policy section against the helper-reuse contract.",
        "expected_pass": True,
    },
]

human_review = {
    "instructions": (
        "1. Confirm the balanced section asks for existing code inspection and "
        "reuse of helpers or contracts before adding code or dependencies.\n"
        "2. Confirm off modes return an empty section.\n"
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
        "output": "map: pkg/: existing_helper\n",
        "required": ("existing_helper",),
        "protected": False,
    },
]


def scenario() -> list[dict[str, Any]]:
    return list(SCENARIO_STEPS)


def verify(rep: dict[str, Any]) -> dict[str, bool]:
    from sutra import policy as _policy
    try:
        from policy_scorers import score_helper_reuse
    except ImportError:
        from eval.policy_scorers import score_helper_reuse

    cfg = SimpleNamespace(**rep["cfg"])
    if rep["condition"] != "C":
        return {
            "eval-009-policy-off": (
                _policy.mode(cfg) == "off" and _policy.section(cfg) == ""
            ),
        }
    checks: dict[str, bool] = {
        "eval-009-policy-balanced": _policy.mode(cfg) == "balanced",
        "eval-009-section-bounded": len(_policy.section(cfg)) <= _policy.MAX_SECTION_CHARS,
    }
    checks.update(score_helper_reuse(_policy.section(cfg)))
    return checks


env_overrides = {"SUTRA_POLICY_VARIANT": "standard"}
repeated_steps = False
