# Agent cost policy

SUTRA's execution policy is a short, bounded block of efficiency guidance
delivered to the model before it works. Tool-output compression acts after a
command has run; the policy acts before the next one: it asks the model not to
re-read what it already has, not to repeat a successful call, and to produce
terse, direct output and the smallest working code change.

The policy is guidance, not a replacement for instructions. It never claims
authority over the user's task, the host's system or developer instructions, or
repository rules, and every non-off mode names the work that must never be
skipped.

**Status: implemented and unit-tested; validated with `hermes plugins validate`
on Hermes 0.22.7 and exercised across the other host carriers.**

## Modes and variants

The policy follows the unified optimization mode (`SUTRA_MODE`) through the
single `ModePolicy` table in `mode_policy.py`. While SUTRA is active, every
supported host receives the same text; `off` keeps the prompt byte-identical to
a session without SUTRA.

| `SUTRA_MODE` | Policy level | Behaviour |
|---|---|---|
| `off` | `off` | No policy text; the prompt is byte-identical to a session without SUTRA |
| `balanced` (default) | `balanced` | Reuse valid information, read narrowly, avoid redundant calls, answer directly without filler, take the smallest working change after checking whether code is needed and reusing existing helpers or contracts, find the actual caller or shared root cause, keep required evidence and safety checks |
| `aggressive` | `aggressive` | Adds planning the smallest investigation, combining overlapping checks, paging retrieval, stronger minimal-code and direct-prose guidance, extending existing helpers or contracts, tracing the caller or root cause first; never permits skipping work |
| `beast` | `aggressive` | Uses the stronger `aggressive` guidance together with the deepest optimization plans |

`SUTRA_POLICY_VARIANT` selects the text. The default `compact` variant maps
`balanced` to the lean text and `aggressive`/`beast` to the tiny text; the
explicit variants `standard`, `lean`, `tiny` and `compact` are all available.
An unrecognised variant logs one warning and uses `compact`.

| Variant | `balanced` text | `aggressive`/`beast` text |
|---|---|---|
| `compact` (default) | `lean` (1,124 chars / 218 tokens) | `tiny` (869 chars / 166 tokens) |
| `standard` | 1,957 chars / 406 tokens | 2,410 chars / 498 tokens |
| `lean` | 1,124 chars / 218 tokens | 1,210 chars / 230 tokens |
| `tiny` | 751 chars / 148 tokens | 869 chars / 166 tokens |

Token counts are measured with `tiktoken` `o200k_base`; every variant is within
the 4,000-character host cap.

`SUTRA_POLICY` remains an advanced explicit override in active modes: `off`,
`balanced` or `aggressive`. It cannot re-enable guidance in `off` mode, which
always resolves to an empty section. When `SUTRA_POLICY` is unset, the policy
level is derived from the mode as shown above. Aliases:
`0`/`false`/`no`/`disabled` mean `off`; `1`/`true`/`on` mean `balanced`. An
unrecognised value logs one warning and uses the mode-derived level.

`SUTRA_ENABLED=0`, `SUTRA_MODE=off` and `SUTRA_POLICY=off` all disable the
carrier: hosts deliver nothing and leave prompts and requests byte-identical.
Context from earlier sessions is not affected.

## How every host receives it

The same `policy.section(cfg)` text is delivered once through each host's own
mechanism. A prompt or request that already contains the `SUTRA cost policy`
marker is left alone, so a session cannot receive a duplicate.

| Host | Carrier while SUTRA is active |
|---|---|
| Hermes | The `sutra-cost-policy` system-prompt section; if that section API is absent, `llm_request` appends the same text to the outbound `system`/`instructions` or first system message |
| OpenCode (1.19.x) | `experimental.chat.system.transform` appends the section to its system array |
| OpenCode v2 / OpenChamber | The `context` session hook injects one system message, or appends to an existing system/developer message |
| OpenClaw | `before_prompt_build` returns `appendSystemContext`; the installed manifest declares `contracts.conversationAccess: ["read"]` |
| DeepSeek Harness | A `sutra:cost-policy` `ctx.systemPrompt.section` at order 995 with `interpolate: false` |
| Claude Code | The `SessionStart` hook returns `hookSpecificOutput.additionalContext`; the installer writes this hook by default |
| Codex CLI | The `SessionStart` hook returns `hookSpecificOutput.additionalContext`; the installer writes this hook by default and Codex still requires `/hooks` trust |
| `sutra proxy` | `rewrite_body` appends the section to Anthropic `system`, or to `system`/`instructions`/the first system message for chat and Responses shapes; policy growth is allowed only for that addition |
| CLI / MCP | `sutra policy [--json]` and the generic CLI adapter's `policy` command report the resolved text, variant and carrier state; the MCP server exposes `sutra_policy` while the carrier is active |

The hybrid instruction layer treats the policy block as protected text and
never compacts it. Uninstall removes the hooks and manifest additions that SUTRA
wrote. `tests/test_policy_uniform.py` exercises every carrier seam, variant,
idempotence and the off switches.

### Hermes section API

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

The content is a callable, so SUTRA resolves the mode, variant and
`SUTRA_POLICY` again for each new session. Setting `SUTRA_MODE=off`, or
`SUTRA_POLICY=off` in an active mode, makes the callable return an empty string;
Hermes skips empty sections, so the next session receives no policy bytes. No
file is edited and no process needs restarting.

What SUTRA does **not** do:

- It does not modify `config.yaml`, `HERMES_HOME`, or any host prompt template.
- It does not wrap or call the host's prompt builder.
- It does not add the guidance more than once; request carriers skip any
  request already containing the policy marker.
- It does not write duplicate sections: a second registration with the same id
  is rejected by Hermes and caught by SUTRA.

If the installed Hermes build has no section API, registration reports `False`
and the request middleware delivers the same text instead; compression plus
`sutra_restore` keep working either way. `sutra doctor --client hermes` still
validates the plugin through the host's own `plugins validate` command.

## Measured effect

On `opencode-go/deepseek-v4.1-flash` (one model, provider-reported list cost),
adding the compact policy on top of active compression lowered total cost by
26.4% for `balanced`+`lean` (39/40 checks vs 37/40; task-cluster 95% CI
[-$0.000824, -$0.000089]) and by 24.1% for `aggressive`+`tiny` (40/40 vs 39/40;
CI [-$0.000875, -$0.000019]) over a 20-task synthetic suite. `beast`+`tiny` was
validated on 10 held-out tasks × 8 repeats × 2 arms (80/80 checks passed in both
arms; total list cost −18.4%, CI [-$0.000515, -$0.000059]); combined
dev+held-out (100 pairs) was 100/100 vs 99/100 checks and −20.9% total list
cost (CI [-$0.000603, -$0.000078]). Every marker restored exactly, with 0
restore failures. These are single-model, synthetic-workload results and not a
general billing forecast; the total saving from compression alone versus raw
`off` was not established in that suite, while the incremental policy gain on
top of active compression was.

Credits: the execution guidance shares efficiency intent with
[Caveman](https://github.com/JuliusBrussee/caveman) (terse output; Apache-2.0
with retained MIT portions and a trademark notice) and
[Ponytail](https://github.com/DietrichGebert/ponytail) (minimal-code reuse
ladder; MIT). The wording is SUTRA's own; no upstream code is included.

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
on every turn of the session. The development replay harness `eval/replay.py`
(see [eval-harness.md](../development/eval-harness.md)) measures those tokens exactly from the
section text. The model-free replay cannot measure whether the guidance changes
behaviour, so it reports the policy's prompt cost separately and does not claim
a net saving from it.

## Verification

```bash
.venv/bin/python -m pytest tests/test_policy.py -q
.venv/bin/python -m pytest tests/test_policy_uniform.py -q
.venv/bin/python -m pytest tests/test_modes.py -q
.venv/bin/python -m pytest tests/test_eval_harness.py -q
sutra policy          # mode, variant, section, chars and carrier state
sutra config          # resolved policy_mode, variant, reuse, prompt settings and mode_features
```

The policy tests cover all modes, mode-to-policy derivation, explicit overrides,
variants, aliases, invalid values, repeated registration, host carriers,
idempotence, the off switches, a missing API, a rejecting host, dynamic off and
the absence of configuration writes.
