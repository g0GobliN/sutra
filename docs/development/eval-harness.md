# Development eval harnesses

The `eval/` directory contains development-only, model-free harnesses used to
check SUTRA's deterministic behavior. They live in the repository checkout and
are not shipped in the installed wheel. `sutra eval` delegates to
`eval/run_harness.py` only from a repository checkout; an installed package
reports that the eval harness is a development tool.

Two harnesses answer different questions:

- `eval/run_harness.py` runs the three-condition task harness across the files
  in `eval/tasks/`.
- `eval/replay.py` replays the fixed Hermes workloads in `eval/workloads.py`
  through the real core, store and recovery seam (`eval/harness.py`).

Neither calls a model, spends provider credit, or makes a provider-billing or
live task-success claim.

## Three-condition task harness (`eval/run_harness.py`)

Conditions:

- **A (control)** — no compression, no recovery; raw output only.
- **B (compression+recovery)** — compress, retain, recover and verify.
- **C (full optimization)** — B plus exact-duplicate reuse and the mode-derived
  policy section.

```sh
# From the repository root:
python eval/run_harness.py run                 # all 11 tasks, 3 reps per condition
python eval/run_harness.py run --task eval-001 --reps 4
python eval/run_harness.py compare             # latest run under eval/results
python eval/run_harness.py compare --run eval/results/run-20261113T...

# From a repository checkout only:
sutra eval run
sutra eval run --task eval-001
sutra eval compare
```

Options for `run`: `--task ID`, `--conditions ABC`, `--reps N (1-5)`, `--out DIR`.
The harness clamps repetitions to at most 5.

### Conditions and environment

| Condition | Label | SUTRA_ENABLED | SUTRA_STORE | SUTRA_POLICY | SUTRA_REUSE |
|---|---|---|---|---|---|
| A | control | 0 | 0 | off | 0 |
| B | compression+recovery | 1 | 1 | off | 0 |
| C | full optimization | 1 | 1 | balanced | 1 |

### Output

`eval/results/run-<timestamp>/` contains, per task and condition:

- `raw-<task>-<condition>.json` — per-rep results: steps, metrics (bytes, ms,
  clues, restore integrity, reuse), checks, pass/fail.
- `summary.json` — full run: per-task aggregates (mean/stdev/min/max/cv),
  variability, evidence levels, git commit, Python version.
- `comparison.json` — pairwise comparisons B vs A / C vs A / C vs B with
  absolute and percentage differences per metric, plus next steps.

### Task dataset

`eval/tasks/eval-001.py` … `eval-011.py` are deterministic scenarios replayed
through the real SUTRA seam. Tasks `eval-009` … `eval-011` are prompt-contract
checks for the mode-derived policy guidance (`eval/policy_scorers.py`): they
score the exact section text for helper reuse, root-cause investigation and the
safety floor, and make no live model claim.

Each task declares `evidence_level`; the harness computes `evidence_achieved`
from the run:

- **PRODUCTION VERIFIED** — every requested condition passed all reps
- **EXPERIMENTALLY DEMONSTRATED** — B and C passed all reps
- **TESTED** — at least one rep passed
- **IMPLEMENTED** — code path exists, not validated by this run

## Model-free Hermes replay (`eval/replay.py`)

```sh
python3 eval/replay.py            # all eight workloads
python3 eval/replay.py --quick    # first two workloads
python3 eval/replay.py --output path/to/summary.json
```

The replay rebuilds each fixed tool-call sequence under a temporary
`HERMES_HOME` and reports baseline, output-only, balanced and aggressive modes:
tool-result context tokens, visible bytes, reuse hits, the policy section's
exact prompt cost, clue visibility/recoverability and exact-restore checks.
The token counts are `o200k_base` measurements of the replayed text when the
optional tokenizer is installed; provider cost and live task quality are
unavailable. By default it writes a JSON summary under `eval/results/` (the
exact default path is defined by `DEFAULT_OUTPUT` in `eval/replay.py`).

## Notes

- Every run uses a fresh isolated `HERMES_HOME`, so nothing is written to
  `~/.hermes` and runs are independent.
- Condition A writes nothing to the store (raw output only).
- The reuse index is reset between reps; repeated identical outputs only hit
  under condition C.
- Existing source modules are not modified beyond the additive `sutra eval`
  delegation in `cli.py`.
- Tests for these harnesses are `tests/test_eval_harness.py` and
  `tests/test_eval_run_harness.py`.
