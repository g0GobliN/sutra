# Universal automatic integration

SUTRA has one deterministic core and six automatic host adapters — Hermes,
Claude Code, OpenCode (also used by OpenChamber's bundled OpenCode v2 server),
OpenClaw, Codex CLI and DeepSeek Harness — plus the explicit MCP server and CLI
and the opt-in forwarding proxy. This page records
the host-API evidence behind those integrations, what `sutra install`
configures, and how each claim is verified. It deliberately separates a host
capability from a SUTRA integration: a binary on `PATH` does not prove that
output replacement is installed or working.

## Current matrix

The authoritative per-client matrix — mechanism, automatic or explicit, install, verification and limits — lives in [integrations.md](../integrations/integrations.md). This page records the host-API evidence behind those labels and does not maintain a second copy.

## Policy carrier

While SUTRA is active, every adapter above delivers the same bounded
`SUTRA cost policy` text once: Hermes through its system-prompt section (with
the request middleware as fallback), Claude Code and Codex through the
`SessionStart` hook, OpenCode/OpenChamber through the system transform or
`context` hook, OpenClaw through `before_prompt_build`, and DeepSeek Harness
through a `sutra:cost-policy` system-prompt section. The proxy, CLI and MCP
expose the same text. `SUTRA_MODE=off`, `SUTRA_ENABLED=0` and `SUTRA_POLICY=off`
keep every carrier silent and prompts or requests byte-identical. See
[agent-policy.md](../reference/agent-policy.md) for variants, overrides and host details.

## Host API evidence

### Hermes Agent

Hermes plugins are directories containing `plugin.yaml` and a `register(ctx)`
function. The `tool_execution` middleware receives `next_call` and may replace
the returned tool result; the native `sutra_restore` tool is registered in the
same plugin. A separate `llm_request` middleware can shorten older recoverable
tool results when the resolved mode enables the request stage (`balanced`,
`aggressive` and `beast` do; `off` disables it; `SUTRA_PROMPT=0` overrides in
active modes, and the legacy `SUTRA_SEARCH` path still requires
`SUTRA_PROMPT=1`). Hermes requires the plugin name in
`plugins.enabled`, so SUTRA uses `hermes plugins enable` rather than editing the
host's YAML. Official references:

- <https://hermes-agent.nousresearch.com/docs/developer-guide/plugins>
- <https://hermes-agent.nousresearch.com/docs/developer-guide/middleware>

The installer deliberately refuses a symlink or a foreign plugin directory,
backs up an existing SUTRA plugin by renaming it, validates the new copy, and
restores the old copy if validation or enablement fails. Uninstall runs
`hermes plugins disable sutra` and removes only a directory carrying SUTRA's
generated marker. A running gateway must be restarted to reload middleware.

### Claude Code

Claude Code's `PostToolUse` hook may replace the tool result through
`hookSpecificOutput.updatedToolOutput`. For built-in tools the replacement must
match the tool's native output shape; SUTRA preserves the original
`tool_response` object instead of returning a bare string. Large Bash results
are read from the host's `persistedOutputPath` only after the path, size, file
type, symlink, and session-tree checks pass. Official references:

- <https://code.claude.com/docs/en/hooks>
- <https://code.claude.com/docs/en/agent-sdk/hooks>

### OpenCode

OpenCode 1.19.5 and 1.19.6 call `tool.execute.after` with a mutable `output`
object and use that same object after the hook returns; OpenCode v2 (2.6.6,
including the server bundled with OpenChamber 2.11.1) calls
`ctx.tool.hook("execute.after", event)` with `event.result.output` /
`event.result.content[]` and `ctx.session.hook("context", event)` with AI
messages, and hides custom tools behind Code Mode unless they declare
`options: { codemode: false }`. SUTRA mutates only the result text; on v2 it
handles both result shapes, registers the V2 hooks and exposes `sutra_restore`
directly. The generated plugin tries the compiled Node binding first when it
is present and compatible with the full settings configuration; the binding
answers only the balanced default and declines anything else to `sutra
compress` in a short-lived Python subprocess, which itself runs the required
native Python hot-path extensions bundled in the single platform wheel. It
registers `sutra_restore` using the host tool-context session, and also
declares `experimental.chat.messages.transform`, which sends `part.state.output`
strings together with message order and roles to `sutra shorten-results`
(spoken text is included only when `SUTRA_OPENCODE_SPOKEN_TEXT=1`); that command applies the same keep-last, request-size,
savings-floor, citation/dependency and duplicate policy as Hermes (contract
tested in `tests/test_opencode_request_stage.py`, including parity with
`prompt.prepare`, not yet live-session verified). The generated module exports a
default definition with `id`, `server()` for the OpenCode 1.19.6 module loader
and `setup(ctx)` for the V2 loader (which registers the equivalent tool and
context hooks), plus the named `Sutra` factory for legacy loaders; no helper
function is exported. MCP tool calls are not covered by the after-hook
replacement path in 1.19.5 because the hook receives the raw MCP result before
text assembly; SUTRA does not claim MCP-tool interception. The plugin skips non-string
outputs, evidence tools, and fail-open errors (`opencode_plugin.js`,
`opencode.py`). Official references:

- <https://opencode.ai/docs/plugins/>
- <https://github.com/sst/opencode/blob/v1.19.5/packages/plugin/src/index.ts>

### OpenClaw

OpenClaw loads a config-tree plugin with CommonJS `require()`, so the generated
plugin is CommonJS. OpenClaw 2026.12.x reads static contracts from the sibling
`openclaw.plugin.json` manifest, so `sutra install --client openclaw` writes
`<config>/plugins/sutra.js` and `<config>/openclaw.plugin.json` (declaring
`contracts.tools: ["sutra_restore"]`,
`contracts.agentToolResultMiddleware: ["openclaw"]` and
`contracts.conversationAccess: ["read"]`), and adds the plugin path to
`plugins.load.paths`, the plugin id to `plugins.allow` and
`plugins.entries.sutra.hooks.allowConversationAccess: true` for the
`before_prompt_build` prompt hook; a file that is not named and allowed there
is not loaded, and without the conversation-access entry OpenClaw 2026.12.4
skips the prompt hook. The plugin wires these hooks and the
recovery tool:

- `agentToolResultMiddleware`: the async pre-model transform that compresses
  large text blocks of a tool result before the host bounds it for the model,
  retaining the full output; it registers only when the manifest declares the
  middleware contract and the host exposes `registerAgentToolResultMiddleware`.
- `tool_result_persist(event, ctx)`: the synchronous fallback for hosts without
  the middleware contract, rewriting the persisted `toolResult` message through
  the compiled N-API binding or `spawnSync` because the host ignores promises
  from this hook.
- `before_tool_call(event, ctx)`: forwards the host session, tool name and
  arguments to `sutra pre-execute`. Only an explicit `decision: "deny"` from
  the seam blocks an exact recorded read repeat and quotes its recovery id;
  allow, timeout, malformed output, missing interpreter or any error lets the
  call run.
- `after_tool_call(event, ctx)`: observation-only in 2026.12.4 with a truncated
  preview; it records call arguments for the pre-call seam and keeps the legacy
  in-place rewrite for older hosts.
- `message_sending(event, ctx)`: compresses large outbound string content and
  returns `{content}` when it shrank. There is no request-stage hook for
  assembled conversation arrays.
- `sutra_restore`: registered through `api.registerTool` as a direct-only
  factory tool (`parameters` schema, `execute(toolCallId, params, signal,
  onUpdate)`), backed by `sutra restore --id … --session-id …`; the session
  comes from the host tool context, never from model arguments.

`test_openclaw_adapter.py` and `test_openclaw_doctor.py` cover the generated
contract, the middleware and persist hooks, and the manifest. Recorded live
evidence exists for OpenClaw 0.1.0 with a scripted provider (48,436 B → 18,649 B
model-facing, clue restored through MCP). On OpenClaw 2026.12.4, after the fix
in `07f0685`, an isolated scripted-provider run with the real `exec` tool on a
43,719-byte log compressed 43,718 B to 3,250 B model-facing in balanced (92.57%
saved) and 1,202 B in aggressive and beast (97.25%); the marker and id were
present, the clue was hidden, host `sutra_restore` returned 781 B
(`status: ok`), and a paged MCP restore was byte-identical. `SUTRA_ENABLED=0` and
plugin-disabled controls stayed at 31,965 B with no marker.

### Codex CLI

Codex 0.166.0 `PostToolUse` can replace the model-visible tool result through
its feedback contract: a command hook returns `continue: false` with
`stopReason`, Codex records the run as `Stopped` and continues from that text.
The wire schema still parses and rejects `updatedMCPToolOutput` as unsupported;
the documented replacement is the feedback message, not a field rewrite. SUTRA
uses it for Bash/exec output, runs the result through the shared seam, and keeps
MCP for `sutra_restore`. User hooks are skipped until Codex's one-time `/hooks`
trust review, so the installer prints that instruction instead of editing the
trust ledger. Codex truncates very large output before the hook, which bounds
what can be compressed and restored. Official references:

- <https://learn.chatgpt.com/docs/hooks>
- <https://github.com/openai/codex/blob/main/codex-rs/hooks/src/schema.rs>

### DeepSeek Harness

DeepSeek Harness has no third-party settings file; a host capability arrives as
a bundle package carrying a `dsh.bundle.patch`. `sutra install --client dsh`
copies the bundle to `$DSH_HOME/sutra-host`, fills in the interpreter and
module path, runs `dsh plugin --profile <profile> add <bundle>`, and composes
the bundle inside a preset when the profile declares agent presets. The preset
step matters there because the harness scopes `tools/post-execute` to the
calling agent's scope chain; headless and preset-free profiles declare no
presets, so the profile-level bundle is active and trims real headless tool
calls. `sutra doctor --client dsh` reports `preset=wired`, `preset=missing` or
`preset=profile-level` accordingly, and reads store/stats from
`$DSH_HOME/sutra` (`dsh.py`, `docs/integrations/integrations.md`).

The bundle (`dsh_host_index.js`) wires the stages the harness exposes:

- `tools/pre-execute` waterfall: before calling `next()`, asks
  `python -m sutra pre-execute` with the host session, tool name and arguments;
  an explicit deny returns `{kind: "deny", reason}` quoting the recovery id.
  Everything else, including an unreachable seam, falls through to `next()`.
- `tools/post-execute` waterfall: calls `next()`, keeps structured
  replacements (`value`) and non-accepted decisions untouched, collects text
  content blocks at or above 2048 bytes, and tries the compiled Node binding
  only when `config.native` or `SUTRA_NODE_NATIVE=1` is set. Otherwise
  it calls `python -m sutra process-result` with a 4-second timeout and
  replaces only the text blocks that changed.
- Recovery: `mcpManager.register` starts `python -m sutra.mcp` as a stdio
  server with `SUTRA_RESTORE_UNSCOPED=1`, so the marker's id can be exchanged
  for the exact stored bytes.
- No request-stage hook is claimed: the harness exposes an `agent/request`
  model route rather than the outbound message array, so SUTRA's proxy base URL
  is the request-stage path if one is needed.

The bundle's explicit valid `mode` setting overrides resolution; otherwise the
Python seam resolves `SUTRA_MODE`, the mode file and the default as the CLI
does. `python`, `pythonPath` and the store home are bundle configuration. The
doctor reads the seam's `stats.jsonl` and reports `stage=never` until a tool
result has actually been trimmed, so a wired-but-idle install is not mistaken
for a working one.

## One-command flow

```bash
# Linux / macOS: install the package and wire detected hosts in one command
curl -fsSL https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.sh | bash

# Windows PowerShell: same flow
irm https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.ps1 | iex

sutra detect                 # read-only: what is installed and capable
sutra install                # configure every detected supported host
sutra doctor                 # prove the installed paths; show host limits
sutra status                 # current per-host state
sutra uninstall              # remove only SUTRA-owned entries
```

The bootstrap installers run `sutra install` automatically after the package
verifies; pass `--no-integrations` (`-NoIntegrations` on Windows, or
`SUTRA_NO_INTEGRATIONS=1`) to skip that step and run it later.

`sutra install` auto-detects Hermes, Claude Code, OpenCode, OpenClaw, Codex
and DeepSeek Harness. A detected host is never reported as automatically
integrated merely because its config file exists:

- Hermes is automatic only after the plugin validates and is enabled;
- Claude Code is automatic only after the hook and MCP connection pass the
  probe;
- OpenCode is automatic only when the generated plugin is present; the doctor
  additionally exercises the generated contract;
- OpenClaw is automatic only when the generated plugin exists, the host config
  names it in `plugins.load.paths`, allows it in `plugins.allow` and grants
  `plugins.entries.sutra.hooks.allowConversationAccess`;
- Codex is automatic only after the `PostToolUse` hook is installed and Codex
  has recorded the one-time `/hooks` trust review; before that it is MCP-only;
- DeepSeek Harness is automatic only after the bundle is copied, attached to
  the profile and wired where that profile composes agents (inside an agent
  preset, or at profile level for headless/preset-free profiles), and the
  harness has been restarted; `sutra doctor --client dsh` passes with
  `stage=saved` once a tool result has been trimmed.

## Restart and uninstall behavior

| Host | Needed after install | Uninstall |
|---|---|---|
| Hermes | restart the gateway so middleware reloads | disable plugin, remove generated plugin directory |
| Claude Code | start a new session | remove SUTRA-owned `PostToolUse` and `SessionStart` hooks, remove the user-scope MCP entry |
| OpenCode | restart OpenCode | remove generated plugin, remove SUTRA MCP entry if present |
| OpenClaw | restart OpenClaw | remove generated plugin, its `plugins.load.paths` entry and the `plugins.entries.sutra` conversation-access entry; `plugins.allow` is left alone |
| Codex | start a new Codex session; run `/hooks` once to trust the SUTRA hooks | remove the SUTRA `PostToolUse` and `SessionStart` entries and `codex mcp remove sutra` |
| DeepSeek Harness | restart DeepSeek Harness once so the bundle loads | `sutra uninstall --client dsh` removes the bundle, the profile dependency and the preset entry; it works without the `dsh` binary |

All adapters fail open. A missing interpreter, malformed host payload, failed
subprocess, or timeout leaves the host's original result untouched. The
installers refuse foreign files and back up every config, plugin, bundle or
preset file SUTRA edits itself (host CLI-owned edits remain the host's); none of
them rewrites another client's compression logic or duplicates the engine.

## Verification commands

```bash
pytest tests -q
ruff check .
sutra detect
sutra doctor
```

The Hermes gateway harness is manual because it needs a live Hermes install:

```bash
scripts/e2e/run.sh
```

The host proofs recorded in [automatic-install.md](automatic-install.md) and
[integrations.md](../integrations/integrations.md) use scripted providers; they verify the host
path and bytes, not live-model quality or billing.

A host loop can also be reproduced against the scripted provider.
`scripts/ab/mock_provider.py` serves an OpenAI-shaped stream that asks for one
tool call and then answers, and records what the host actually sent:

```bash
python3 scripts/ab/mock_provider.py --port 8899 --log /tmp/mock.jsonl --bytes 36000
OPENCODE_CONFIG=/tmp/oc-mock/config.json XDG_DATA_HOME=/tmp/oc-mock/data \
  opencode run "Run the shell command and report the output." -m mock/mock-1
```

Point the host's provider `baseURL` at `http://127.0.0.1:8899/v1`. The default
log is `<home>/.sutra/mock-provider/requests.jsonl`, created owner-only; the
server is unauthenticated and loopback-only, so run it on a machine you trust
and stop it when the loop is over. OpenCode
needs its own `XDG_DATA_HOME` because a database written by an older release
answers `Database is not empty and has no session table`; the host also streams
unconditionally, so a provider that answers plain JSON makes it retry until it
is killed. The model is fake and no quality claim follows, but the tool
execution, the adapter hook and the request the host finally submits are real —
and the log's per-message byte sizes and `[sutra:` flags are what prove the
adapter rewrote the result the host sent back.

## Live evidence

The sections above are the API contract. This is what has actually been run,
with the numbers, so a claim can be traced to a session:

| surface | how it was run | result |
|---|---|---|
| Hermes tool stage | a Hermes gateway running the current plugin, `SUTRA_PROMPT=1` | 1,893 rewrites over 127,784,080 bytes of tool output, 97,986,207 removed (76.7 %); `bash` 84.4 % of 96.8 MB, `terminal` 89.1 % of 11.3 MB, `read_file` 29.5 % of 18.7 MB |
| Hermes request stage | the same gateway, `balanced` | 19 rewrites across 10 sessions, 1,613,059 → 1,303,779 bytes (19.2 %) |
| Hermes whole-session pairs | `scripts/ab/run.py --task trace-deep`, protocol v2, gateway restarted per arm | control 156,119 and 112,529 prompt tokens; treatment 168,476 and 171,791; treatment with a 25 % savings floor 108,777 and 137,378 |
| DeepSeek Harness tool stage | `sutra install --client dsh`, then real sessions in the harness | 22 rewrites over 245.2 KB of tool output, 125.5 KB removed (51.2 %); `bash` 21 of them at 51.7 %, `read` 1 at 2.7 %; `sutra doctor --client dsh` reads the seam's log and reports `stage=saved rewrites=22 saved=125.6 KB` |
| Claude Code hook | `claude_code.doctor()` through the installed hook | compressed and restored 73,893 → 18,637 bytes; the host reported the MCP server connected |
| Claude Code live turn | `claude -p` on a 24,376-byte traceback | **not run**: the host answered `Failed to authenticate: OAuth session expired` |
| OpenCode, Codex, OpenClaw installed packages | installed with SUTRA (`opencode 1.19.6`, `codex-cli 0.171.0`, `OpenClaw 2026.11.6`; plugins written, Codex hook awaiting `/hooks` trust) | **scripted host checks only in that run**: Codex token refresh failed, the stored OpenCode Go tokens returned 403, and the provider key was unset. Later recorded evidence is in [integrations.md](../integrations/integrations.md) and the rows below |
| Claude Code and Codex scripted-provider host proofs | isolated config, real Bash tool, scripted provider (recorded in [integrations.md](../integrations/integrations.md) and [automatic-install.md](automatic-install.md)) | Claude Code 2.1.268: 70,888 B → 18,645 B model-facing, restored through MCP; Codex 0.166.0: 10,110 B → 4,837 B, omitted line restored |
| OpenCode 1.19.6 real-model tool loop and provider-token check | recorded in [integrations.md](../integrations/integrations.md) and [README.md](../../README.md) | tool results 36,001 B → 18,671 B and 55,687 B → 18,585 B; the model answered the buried key from compressed text. The README live provider-token table reports one large-result task per host on `opencode-go/deepseek-v4.1-flash` (OpenCode Python core 28,479 → 23,702 prompt tokens; not a billing forecast) |
| OpenChamber 2.11.1 / OpenCode v2 2.6.6 isolated host run | recorded in [automatic-install.md](automatic-install.md#openchamber), [integrations.md](../integrations/integrations.md) and [host-validation.md](../integrations/host-validation.md) | 43,719 B fixture with real `shell` tool: balanced 3,251 B (92.56%), aggressive/beast 1,202 B (97.25%), direct `sutra_restore` 781 B `status: ok` with clue, exact restore SHA-256 matched, V2 `context` request stage 2,978 B, `SUTRA_ENABLED=0` unchanged |
| OpenCode host loop, scripted provider | `scripts/ab/mock_provider.py` (OpenAI-shaped SSE asking for one `bash` call), `opencode run` with `XDG_DATA_HOME` isolated to a fresh database | the host executed the command (36,001 bytes) and its next request carried the tool message at **18,671 bytes with `[sutra: partial … id=su_…]`**; `sutra_restore` was in the advertised tool list and the original was on disk under `~/.sutra/cache/sutra-store/` |
| `sutra proxy` | unit tests only | **no live pair** |

Two limits follow. The request stage's saving is a byte measurement: on the
paired task it billed more prompt tokens than the control until a savings floor
refused the small rewrites, and two seeds per arm cannot separate that from
trajectory noise. Live-model evidence is recorded for Hermes, DeepSeek Harness
and OpenCode (the last as a 1.19.6 tool-loop record and the README live
provider-token table; see [integrations.md](../integrations/integrations.md)); scripted-provider host
proofs for Claude Code, Codex and OpenClaw 0.1.0 prove the host path and bytes,
not general model behaviour. OpenClaw 2026.12.4 end-to-end trim is recorded in
[host-validation.md](../integrations/host-validation.md); OpenCode's request-stage hook remains
unverified live. OpenCode's scripted-provider loop
above proves the plugin, tool execution and bytes the host submitted, and says
nothing about how a real model behaves.

### Reproducing the numbers

The tool-stage rows come from the hosts' own logs, and each log is one command away.
For the harness:

```console
$ SUTRA_STATS_FILE=$DSH_HOME/sutra/stats.jsonl sutra stats
sutra stats: ~/.dsh/sutra/stats.jsonl
  rewrites: 22
  bytes: 251,060 before → 122,481 after (128,579 saved, 51.2%)
  partial: 3  fail open: 0  unreadable lines: 0
  by rule:
    head-tail: 3 rewrite(s), 126,343 bytes saved
    search: 19 rewrite(s), 2,236 bytes saved
  by tool:
    bash: 21 rewrite(s), 128,513 bytes saved
    read: 1 rewrite(s), 66 bytes saved
```

Two limits are visible in that output. Most rewrites are the small `search` rule, which
trims indentation for about a hundred bytes each: frequent, harmless, and not where the
saving lives. The bytes come from the three `head-tail` rewrites. The Hermes rows are read
the same way from `SUTRA_STATS_FILE` at that host's default path.

## Deliberately not claimed

- Codex output restoration beyond the text Codex itself supplies to the hook.
- Cursor or Windsurf automatic replacement — no supported generic result hook.
- Compression of MCP tool results through OpenCode's after-hook in 1.19.5.
- OpenCode's request-stage hook as a live model-verified path; its current
  status is recorded above and in [integrations.md](../integrations/integrations.md).
- A quality advantage outside the planted-frame fixture, or an invoice-level
  saving: the paired trial above ran two seeds per arm.
- Windows live-host verification. Windows has functional full-suite CI coverage,
  but the live Claude/Codex/Hermes/OpenCode/OpenClaw/DSH host probes have not
  been run on Windows and remain Linux-only.
