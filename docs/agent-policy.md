# Agent cost policy

**Status: implemented, unit-tested and validated with `hermes plugins validate`
on Hermes 0.22.7. The behavioural effect on a live model has not been
measured.**

Tool-output compression acts after a command has run. The agent policy acts
before the next one: it gives the model a short, bounded set of efficiency
preferences so it does not re-read what it already has, repeat a successful
call, or produce broad output it will not use. It also asks for terse, direct
output and the smallest working code change.

The policy is guidance, not a replacement for instructions. It never claims
authority over the user's task, the host's system or developer instructions, or
repository rules, and every non-off mode names the work that must never be
skipped.

## Modes

The guidance follows the unified optimization mode (`SUTRA_MODE`) through the
single `ModePolicy` table in `mode_policy.py`. The installed `balanced` default
therefore enables the full engine, policy guidance included, and `off` keeps the
prompt byte-identical to a session without SUTRA.

| `SUTRA_MODE` | Policy level | Behaviour |
|---|---|---|
| `off` | `off` | No policy text; the prompt is byte-identical to a session without SUTRA |
| `balanced` (default) | `balanced` | Reuse valid information, read narrowly, avoid redundant calls, answer directly without filler, take the smallest working change after checking whether code is needed and reusing existing helpers or contracts, find the actual caller or shared root cause, keep required evidence and safety checks |
| `aggressive` | `aggressive` | Adds planning the smallest investigation, combining overlapping checks, paging retrieval, stronger minimal-code and direct-prose guidance, extending existing helpers or contracts, tracing the caller or root cause first; never permits skipping work |
| `beast` | `aggressive` | Uses the stronger `aggressive` guidance together with the deepest optimization plans |

`SUTRA_POLICY` remains an advanced explicit override for developers in active
modes: `off`, `balanced` or `aggressive`. It cannot re-enable guidance in `off`
mode, which always resolves to an empty section. When `SUTRA_POLICY` is unset,
the policy level is derived from the mode as shown above. Aliases:
`0`/`false`/`no`/`disabled` mean `off`; `1`/`true`/`on` mean `balanced`. An
unrecognised value logs one warning and uses the mode-derived level.

`SUTRA_ENABLED=0` disables compression, retention and the policy together.

The balanced section is 1,957 characters (406 tokens, measured with `tiktoken`
`o200k_base`) and the aggressive section is 2,410 characters (498 tokens), both
within the 4,000-character host cap. No live run has yet shown that the
guidance changes model behaviour; the model-free replay reports its prompt cost
separately and does not claim a net saving from it.

## How it is injected

Hermes exposes a plugin API for bounded session context:

```python
ctx.register_system_prompt_section(
    "sutra-cost-policy",
    content,                 # str or callable(session_info) -> str
    position="after_memory",
    max_chars=4_000,
)
```

SUTRA registers one section with that stable id. Hermes renders it once for
each new session and freezes it into that session's prompt. The API's own
limits apply: one section is capped at 4,000 characters and all plugin sections
together at 8,000 characters per session.

The content is a callable, so SUTRA resolves the mode and `SUTRA_POLICY` again
for each new session. Setting `SUTRA_MODE=off`, or `SUTRA_POLICY=off` in an
active mode, makes the callable return an empty string; Hermes skips empty
sections, so the next session receives no policy bytes. No file is edited and no
process needs restarting.

What SUTRA does **not** do:

- It does not modify `config.yaml`, `HERMES_HOME`, or any host prompt template.
- It does not wrap or call the host's prompt builder.
- It does not inject on every LLM request; it uses the host's per-session
  section contract.
- It does not write duplicate sections: a second registration with the same id
  is rejected by Hermes and caught by SUTRA.

If the installed Hermes build has no section API, registration reports
`False` and compression plus `sutra_restore` keep working. `sutra doctor
--client hermes` still validates the plugin through the host's own
`plugins validate` command.

## Operational guidance

Both enabled modes cover three areas as efficiency preferences, not a
mandatory workflow:

- **Output:** answer directly; drop greetings, filler, hedging, recaps, step
  narration and restating tool output; keep exact errors, commands, paths,
  identifiers, numbers and uncertainty. Clarity wins over compression: use full
  sentences for security warnings, irreversible actions, step order that could
  be misread and confused questions.
- **Code:** read touched code and its callers first; take the smallest working
  change that fully solves the task; ask whether code needs to exist, then
  reuse existing helpers or contracts, then stdlib or installed dependencies,
  then one readable line, then minimum code. No speculative features, options,
  abstractions, boilerplate or unasked docs. Keep existing error handling and
  validation, plus a small test or check for non-trivial logic.
- **Context:** reuse valid retrieved information, read narrowly, avoid
  repeating successful calls and passing verification, use `sutra_restore` for
  omitted bytes, and find the actual caller or shared root cause before patching
  a symptom, keeping scope without skipping validation.

`aggressive` adds stronger planning, combined checks, retrieval paging,
minimal-code and direct-prose guidance, and prefers extending an existing
helper or contract and tracing the caller or root cause first.

These are efficiency preferences, not commands that override the task. The
policy does not add mandatory workflows, review footers or model loops.

## Safeguards

The text explicitly states the safety floor, so cost savings never excuse:

- skipping required tests or verification;
- ignoring a security warning or an error;
- treating stale output as current;
- omitting evidence the task requires;
- reducing necessary investigation;
- concealing unfinished or failing work;
- skipping validation at trust boundaries;
- suppressing data-loss errors;
- compromising accessibility;
- failing to report requested items.

It also states the precedence rule in the first paragraph: host instructions,
the user's task and repository rules win.

## Cost of the policy

The policy is not free: the section is part of the system prompt and is charged
on every turn of the session. The development replay harness
`eval/replay.py` (see [eval-harness.md](eval-harness.md)) measures those tokens
exactly from the section text. The model-free replay cannot measure whether the
guidance changes behaviour, so it reports the policy's prompt cost separately
and does not claim a net saving from it.

## Verification

```bash
.venv/bin/python -m pytest tests/test_policy.py -q
.venv/bin/python -m pytest tests/test_modes.py -q
.venv/bin/python -m pytest tests/test_eval_harness.py -q
sutra status          # optimization=on mode=balanced policy=balanced reuse=on recovery=on
sutra config          # resolved policy_mode, reuse, prompt settings and mode_features
```

The policy tests cover all three modes, mode-to-policy derivation, explicit
overrides, aliases, invalid values, repeated registration, a missing API, a
rejecting host, dynamic off, plugin registration and the absence of
configuration writes.
