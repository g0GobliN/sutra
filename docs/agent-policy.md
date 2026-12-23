# Agent cost policy

**Status: implemented, unit-tested and validated with `hermes plugins validate`
on Hermes 0.22.7. Policy-alone (phase 1) and compact variants (phase 2) were
inconclusive on robust net cost. The phase-3 combined trial ran the real SUTRA
tool+request compression pipeline and policy together on the same 20-task
suite (240 runs across 6 arms, `opencode-go/deepseek-v4.1-flash`): mode+policy
beat mode-only robustly for `balanced`+`lean` (-26.4% total list cost, 39/40
checks vs 37/40 mode-only) and `aggressive`+`tiny` (-24.1%, 40/40 vs 39/40),
with task-cluster 95% CIs below zero, lower cost after excluding the largest
saving task, median typical-task cost below zero, and exact restore on every
marker. Against raw `off`, mode-only was 22%/19% more expensive in this trial,
while the combined policy arms were 10.2%/9.6% cheaper at the point estimate
with intervals including zero; the overall mode-versus-raw saving is therefore
not established, but the incremental policy gain on top of mode is. The uniform
carrier is selected only with `SUTRA_POLICY_UNIFORM=1` (default-off); when
selected it now defaults to the mode-adaptive `compact` variant (lean balanced,
tiny aggressive). Recommendation: enable the uniform carrier everywhere with
that default after owner approval; the flag stays off until then. A pre-registered held-out
beast validation (10 new tasks x 8 repeats x 2 arms = 160 runs) confirmed
`beast`+`tiny`: 80/80 checks passed in both arms, total list cost was 18.4%
lower ($0.084883 vs $0.104003; mean -$0.000239, median -$0.000083,
task-cluster 95% CI [-$0.000515, -$0.000059]), excluding the largest-saving
task still saved $0.008349, and combined with dev pairs it was 20.9% cheaper
(100/100 vs 99/100 checks, CI [-$0.000603, -$0.000078]). The compact default
therefore includes beast; recommendation: enable the uniform carrier
everywhere with that default after owner approval.**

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
within the 4,000-character host cap. The model-free replay reports its prompt
cost separately and does not claim a net saving from it.

A bounded direct-provider A/B ran 15 deterministic coding and tool-use tasks
with three arms (`off`, `balanced`, `aggressive`; 45 task runs, 175 model calls,
same base prompt/tools/settings, `opencode-go/deepseek-v4.1-flash`, total list
cost $0.0287 against a $2 cap). All 45 runs passed their deterministic checks
(quality non-inferior in this sample) with 0 errors and 0 retries. Aggregate
provider list cost was $0.011134 `off`, $0.009198 `balanced` (-17.4%) and
$0.008334 `aggressive` (-25.2%), but the paired median delta was -$0.000025 for
`balanced` and +$0.000040 for `aggressive`, the 95% task-bootstrap interval
included zero, and excluding the single large-log task left aggregate cost
within ±9% (and +6.8% for `aggressive` after also excluding an unrelated
cache-heavy trace case). These tasks used raw tool outputs and did not run
the compression pipeline, so the result isolates the guidance lever but is one
model, one repeat, and synthetic tasks; it is not a general billing forecast.
The measured direction is inconclusive rather than a proven net saving, so
the uniform carrier is not enabled by default.

A phase-2 pre-registered trial added compact candidates behind the same gate:
`SUTRA_POLICY_VARIANT=lean` (218 balanced / 230 aggressive tokens) and
`SUTRA_POLICY_VARIANT=tiny` (148 / 166 tokens); `standard` remains available.
Twenty tasks (11 small coding, 2 medium coding, 1 verification, 6 large
context) × 2 repeats × 5 arms gave 200 runs. `tiny` balanced was the strongest
candidate: 40/40 checks passed, total list cost 24.9% below `off`, mean paired
delta -$0.000209, median -$0.000022, but the task-cluster 95% CI upper bound
was +$0.000044. A pre-registered 120-run confirmatory extension (three fresh
repeats) was 28.4% cheaper with a CI below zero, but one of 60 checks failed
(a 900-token output truncation); a third pre-registered follow-up with a
1,200-token cap was 4.8% more expensive and failed one further check on the
traceback-root task. Across all 140 `tiny`/`off` pairs, 138/140 checks passed
for `tiny` versus 140/140 for `off`, total list cost was 18.3% lower, median
paired cost delta was -$0.000031, and the cluster 95% CI was
[-$0.000533, +$0.000043]. An incremental 8-task proxy subset showed real
request compression cuts total cost 30% on its own; adding `tiny` on top
changed total cost by -5.5% with the same 6/8 pass rate and a wide interval
including zero. No variant satisfied the policy-alone robust-positive
criteria, so that phase recommended cleanup. The phase-3 combined-mode trial
(real tool-stage `core.process_text` plus proxy request-stage `rewrite_body`,
default mode thresholds, encrypted store, markers/restores, 20 tasks × 2
repeats × 6 arms) then tested policy on top of actual compression: against
`mode only`, `balanced_lean` was -26.4% total list cost (mean -$0.000438,
median -$0.000166, cluster CI [-$0.000824, -$0.000089]; 39/40 checks vs 37/40;
retries 0 vs 1) and `aggressive_tiny` was -24.1% (mean -$0.000390, median
-$0.000064, CI [-$0.000875, -$0.000019]; 40/40 vs 39/40; retries 1 vs 1); both
passed excluding-largest-task and typical-task robustness checks, and every
marker restored exactly (3/3 or 4/4 per condition, 0 failures).
`balanced_tiny` was -13.7% with a CI including zero. Against `off_raw`,
mode-only was 22.0% (`balanced_only`) and 19.1% (`aggressive_only`) more
expensive with lower/equal quality in this sample, while the combined policy
arms were -10.2% (`balanced_lean`) and -9.6% (`aggressive_tiny`) at the point
estimate with CIs including zero; the total mode-versus-raw saving is not
proven here, but the incremental policy gain on top of mode is robust. The
`compact` variant maps balanced→lean and aggressive/beast→tiny and is the
default when the uniform gate is selected; the gate stays default-off pending
owner approval to enable the policy everywhere. An initial pre-registered
beast trial (80 runs, $0.1131) missed the negative-CI bar: `beast_tiny`
(`TINY_AGGRESSIVE_TEXT`, 869 chars/166 tokens) was -24.6% total list cost vs
`beast_only` at the point estimate, median -$0.000072, but the task-cluster
95% CI [-$0.001094, +$0.000100] included zero; both arms passed 38/40 checks
with 0 restore failures. A follow-up pre-registered round compared
balanced-guided and tailored beast texts on a 10-task dev subset (5 arms x 2
repeats = 100 runs), selected `TINY_AGGRESSIVE_TEXT` by the registered
fallback, and validated it on 10 new held-out tasks x 8 repeats x 2 arms (160
runs, held-out stage $0.1889; round total $0.3705). Held-out: 80/80 checks
passed in both arms, 0 errors and 0 restore failures (baseline 7/7 markers
exact; arm 0 markers, 0/0 exact), total list cost $0.084883 vs $0.104003
(-18.4%; mean -$0.000239, median -$0.000083, CI
[-$0.000515, -$0.000059]), excluding the largest-saving task -$0.008349,
typical total/median -$0.002617/-$0.000083 and large-context
-$0.016503/-$0.000100. Combined dev+held-out (100 pairs): 100/100 vs 99/100
checks, -20.9% total list cost, mean -$0.000305, median -$0.000077, CI
[-$0.000603, -$0.000078], arm 2/2 and baseline 9/9 markers exact. Beast is
therefore included in the `compact` default. The compact guidance shares the
efficiency intent explored by Caveman (terse output) and Ponytail (reuse
before new work); no third-party code is included.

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
- It does not add the guidance at every LLM request by default; Hermes uses
  its per-session section contract, and the experimental uniform carrier
  ensures the block is present once in each outbound prompt or request.
- It does not write duplicate sections: a second registration with the same id
  is rejected by Hermes and caught by SUTRA, and request carriers skip any
  request already containing the policy marker.

If the installed Hermes build has no section API, registration reports
`False` and compression plus `sutra_restore` keep working. `sutra doctor
--client hermes` still validates the plugin through the host's own
`plugins validate` command.

## Uniform experimental carrier

Setting `SUTRA_POLICY_UNIFORM=1` makes every supported host deliver the same
bounded text from `policy.section(cfg)` through its own documented mechanism.
The switch is off by default; with it off, the existing Hermes section remains
the only host carrier and every other host is unchanged.

| Host | Carrier when `SUTRA_POLICY_UNIFORM=1` |
|---|---|
| Hermes | The existing `sutra-cost-policy` system-prompt section; if that section API is absent, `llm_request` appends the same text to the outbound `system`/`instructions` or first system message |
| OpenCode (1.19.x) | `experimental.chat.system.transform` appends the section to its system array |
| OpenCode v2 / OpenChamber | The `context` session hook injects one system message, or appends to an existing system/developer message |
| OpenClaw | `before_prompt_build` returns `appendSystemContext`; installing with the flag writes `contracts.conversationAccess: ["read"]` in `openclaw.plugin.json` |
| DeepSeek Harness | A `sutra:cost-policy` `ctx.systemPrompt.section` at order 995 with `interpolate: false` |
| Claude Code | The `SessionStart` hook returns `hookSpecificOutput.additionalContext`; the installer adds that hook when installed with the flag |
| Codex CLI | The `SessionStart` hook returns `hookSpecificOutput.additionalContext`; the installer adds that hook when installed with the flag and Codex still requires `/hooks` trust |
| `sutra proxy` | `rewrite_body` appends the section to Anthropic `system`, or to `system`/`instructions`/the first system message for chat and Responses shapes; policy growth is allowed only for that addition |
| CLI / MCP | `sutra policy [--json]` and the generic CLI adapter's `policy` command report the resolved text and injectable carrier; the MCP server exposes `sutra_policy` only while the carrier is selected |

The carrier is idempotent: a request or prompt already containing
`SUTRA cost policy` is left alone, and every host injects `policy.section(cfg)`
once. `SUTRA_MODE=off`, `SUTRA_ENABLED=0` and `SUTRA_POLICY=off` still resolve
to an empty section, and the mode mapping (`balanced`→`balanced`,
`aggressive`/`beast`→`aggressive`) and explicit `SUTRA_POLICY` override are
unchanged. The hybrid instruction layer treats the policy block as protected
text and never compacts it. `tests/test_policy_uniform.py` exercises every
carrier seam, idempotence and the off switch.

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
