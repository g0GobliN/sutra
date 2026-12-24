# Integrations and the shared tool contract

SUTRA is one deterministic core — `engine.py` (compression), `store.py`
(retention), `recovery.py` (retrieval protocol), and `core.py` (the
host-agnostic seam) — with small adapters per environment. Adapters never
re-implement compression, eligibility, size, safety, retention or recovery;
they translate a host's tool result into `core.process_result` and write the
returned value back into the field that host uses.

Automatic installation, the per-client audit, and the live Claude Code and
OpenCode evidence are in [automatic-install.md](../guides/automatic-install.md).

## Automatic or manual?

**Automatic** means the host replaces the tool result before the model reads
it. **Manual** means the agent (or the user) must invoke `sutra_compress`
explicitly; the original tool result has already reached the model.

| Surface | Automatic? | Why |
|---|---|---|
| Hermes Agent | **Yes** | Native `tool_execution` middleware; compression runs automatically on tool results. |
| Claude Code | **Yes, with the `PostToolUse` hook installed** | The hook returns `hookSpecificOutput.updatedToolOutput`, which Claude Code uses in place of the tool result. Hook-level tested and live-host tested with a scripted provider; the run used the scripted provider. |
| MCP clients (Claude Code without the hook, Cursor, Codex, …) | **No** | MCP has no server-side hook for another server's result. A server sees only requests addressed to itself. The agent must call `sutra_compress`, or the host must provide a client-side hook/proxy. |
| Codex CLI | **Yes — with the trusted `PostToolUse` hook** | Codex 0.166.0's `PostToolUse` feedback (`continue: false`) replaces the model-visible tool result; `sutra install --client codex` writes that hook and the MCP recovery entry. Codex requires a one-time `/hooks` trust review. |
| CLI | **No** | It is a subprocess filter. A shell pipeline compresses a stream, not an agent's tool result. |
| OpenCode | **Yes, with the generated plugin** | The `experimental.chat.messages.transform` hook shortens older tool outputs already inside the conversation before the provider call under the same keep-last, floor, citation and duplicate policy as Hermes, and the `tool.execute.after` plugin runs the Python core in a short-lived subprocess and mutates `output.output` in place; on OpenCode v2 the same plugin registers `execute.after` and `context` hooks and a directly callable `sutra_restore`. |
| OpenChamber | **Yes, with the same generated plugin** | OpenChamber 2.11.1 runs a bundled OpenCode v2 server against the same global config tree; the plugin in `<config>/opencode/plugins/sutra.js` replaces the model-facing tool result in `execute.after`, shortens older results in `context`, and exposes `sutra_restore` directly. |
| OpenClaw | **Yes, with the generated plugin** | `agentToolResultMiddleware` compresses a tool result before the host bounds it for the model, with a synchronous `tool_result_persist` fallback; the plugin also compresses outbound message content, checks recorded repeats before a call, and registers `sutra_restore`. |
| Cursor | **No adapter** | Cursor's documented `postToolUse` hook can replace MCP tool output (`updated_mcp_tool_output`) and nothing else. No adapter is written or claimed. |

The short rule: **MCP tool registration is not interception.** The MCP server
is useful for explicit compression and for `sutra_restore`; it does not make
other MCP tools automatic by itself.

Independently of tool-result replacement, every adapter in this table also
delivers the bounded `SUTRA cost policy` guidance once while SUTRA is active
(and nothing when `SUTRA_MODE=off`, `SUTRA_ENABLED=0` or `SUTRA_POLICY=off`):
Hermes through its system-prompt section or `llm_request`, Claude Code and
Codex through `SessionStart`, OpenCode/OpenChamber through their system/context
hooks, OpenClaw through `before_prompt_build`, and DeepSeek Harness through a
`sutra:cost-policy` system-prompt section. See
[agent-policy.md](../reference/agent-policy.md).

## The shared tool contract

Every adapter calls the same seam. The tool-exposing surfaces (CLI and MCP
server) expose exactly two operations plus introspection:

**compress** — submit a complete tool output, receive the compressed copy.

    input : {tool?: string, output: string}
    output: {schema_version: 1,     // the shape below; see versioning.md
             changed: bool,          // false = returned untouched
             output: string,         // the text the agent should see
             marker: bool,           // a [sutra: …] marker is present
             id: string | null,      // recovery reference; null = nothing retained
             original_bytes: int, compressed_bytes: int}

**restore** — the `sutra_restore` protocol verbatim (arguments, statuses
`ok | not_found | expired | too_large | unavailable | denied | error`, bounded
responses, `content_note` framing). See [recovery.md](../reference/recovery.md).

Recovery is bound to the entry's recorded session owners. Host adapters inject
session context from the host rather than from model tool arguments: the Hermes
handler reads its `session_id` context kwarg, the CLI accepts `--session-id`,
and the OpenCode/OpenClaw restore tools pass the host tool-context session when
the host exposes one (a host that exposes none leaves the restore unscoped, so
an owned entry denies unless the escape is set). A mismatched session is
`denied` before any scope bytes are read; a
session-owned entry with no caller session is also `denied` unless the explicit
operator escape `--unscoped` / `SUTRA_RESTORE_UNSCOPED=1` is used. The
raw MCP stdio server has no per-call session id and ignores model-supplied
session arguments; installers configure their stdio MCP entry with
`SUTRA_RESTORE_UNSCOPED=1` so hook-owned entries remain recoverable, which makes
that stdio channel explicitly unscoped.

A host whose hook runs in another language hands over a whole content array at
once with `sutra process-result`:

    input : {"tool_name": "bash", "session_id": "…", "texts": ["…", null]}
    output: {"texts": ["…", null], "changed": true}

Every string goes through the same seam, a non-string entry passes through
unchanged so a host can forward its content blocks in order, and `changed` is
true only when a text really shrank. The command reads stdin, writes one JSON
object to stdout and exits 1 when the payload carries no `texts` list. The
store and the stats file follow the same environment variables as every other
surface, and the evidence tools bypass exactly as they do elsewhere.

`sutra process-result --explain` adds the decision behind each entry, for a host
or an operator asking why a result did not shrink:

    {"texts": ["…"], "changed": false, "decisions": [
      {"changed": false, "rule": "diff-kept",
       "reason": "the payload is a diff, and diffs are preserved byte for byte",
       "original_bytes": 402113, "compressed_bytes": 402113, "saved_bytes": 0,
       "id": null, "duration_ms": 12.4}]}

`rule` names the engine rule that ran (`head-tail`, `dedupe`, `json-fields`,
`json-compact`, `reuse`, …) or the one that declined (`none`, `too-large-kept`, `diff-kept`,
`json-kept`, `budget-too-small`, `bypassed`, `disabled`, `failed-open`,
`recovery-*-kept`). `reason` is one sentence for a kept result and empty when the
text changed, `saved_bytes` is the measured difference between the original and
what SUTRA emitted, and `duration_ms` is the measured time. Without the flag the output is exactly
what it was before, so a host can keep calling the command it already calls.

Semantics shared by every adapter: deterministic output (no timestamps or
random values); an explicit recovery status is a *result*, never a silent
failure; failures carry a reason and never masquerade as success; storage
follows `HERMES_HOME` / `SUTRA_STORE_DIR`, so isolation is per profile.
Equivalence is enforced by test: `tests/test_adapter_contract.py` proves the
engine, CLI, and MCP surfaces produce identical compression (per-call ids
normalized) and each restores the exact original. The evidence tools
(`sutra_restore`, `sutra_compress`) are skipped by the seam — by exact name or
by an `mcp__<server>__` suffix — and an already-compressed result is below the
threshold, so a second automatic pass over either is a no-op.

## Pre-call hooks, per host

Ponytail reuse can only *avoid* a call when the host asks before dispatching it.
A post-call stage cannot prevent anything: the call has already run. This is
what each host offers, and nothing here is inferred:

| Host | Pre-call hook | What the hook can say |
|---|---|---|
| DeepSeek Harness | `tools/pre-execute` waterfall | allow, deny with a reason, cancel, or ask — no substituted result |
| OpenClaw 2026.12.x | `before_tool_call`, declared as `PluginHookBeforeToolCallEvent` with a `{params?, block?, blockReason?, requireApproval?}` result | rewrite the arguments, block the call, or ask for approval — no substituted result |
| OpenCode | `tool.execute.before` is documented by the project | available to a future pre-call stage; the shipped plugin does not wire it (it compresses results after the call) |
| Hermes Agent | none — `tool_execution` is a post-execution middleware | nothing runs before the call |

Where SUTRA uses one of these hooks is described in [modes.md](../reference/modes.md); this
table is about the hosts, not about SUTRA.

## Compatibility matrix

Status labels mean exactly what they say; nothing is listed as supported on
theoretical grounds.

| Agent / client | Mechanism | Automatic? | Status | Install | Verification | Limitations |
|---|---|---|---|---|---|---|
| Hermes Agent | native plugin: `tool_execution` and `llm_request` middleware + `sutra_restore` tool | **Yes** | **Tested with the actual host** | `sutra install --client hermes` copies, validates, and enables the native plugin (manual checkout fallback remains) | CI runs `hermes plugins validate` against the pinned revision; scripted-provider gateway E2E (`scripts/e2e/run.sh`, 8/8 runs); live-model A/B protocols defined (v1 default, v2 expanded, v3 large-result), with recorded measurements in [ab-benchmark.md](../development/ab-benchmark.md) | Verified against Hermes `v0.22.2+3030.g4d04303` only; Tool Search may defer the recovery tool (documented in troubleshooting) |
| Claude Code | native `PostToolUse` hook (`updatedToolOutput`) + the MCP server for `sutra_restore` | **Yes, installed automatically** | **Live host tested** — Claude Code 2.1.268, isolated config, real Bash tool, scripted provider: 70,888 B compressed to 18,645 B (18,641 characters) in the model-facing request and restored through MCP; `sutra doctor` passes | `sutra install --client claude` (or `sutra install` with auto-detection) writes the user settings and MCP entry, backs up first, and verifies with `sutra doctor`; manual snippet below remains for a checkout | `tests/test_claude_code_hook.py`: replacement, persisted-file reading and its refusals, marker, recovery through MCP, pass-through, second pass, fail-open, and the installed `sutra-hook` command; `tests/test_claude_installer.py`: idempotent install, backup, refusal, uninstall, live CLI, doctor | Needs Claude Code's documented all-tools `updatedToolOutput` (verified on 2.1.268 and 2.1.330); `bashOutputMaxChars` caps the inline preview at 30,000 by default, so the hook reads `persistedOutputPath` or leaves the result untouched; a `Read` result is trimmed inside its `file.content` slot; Windows untested |
| Any MCP client (Claude Code without the hook, Cursor, Codex-style agents, OpenCode, …) | MCP stdio server (shipped as `sutra-mcp` / `python -m sutra.mcp`, same code as `scripts/sutra-mcp-server.py`), JSON-RPC 2.0, protocol `2024-11-05`, no SDK dependency | **No — manual `sutra_compress`** | **Tested with actual clients** — OpenCode 1.19.0's MCP client discovered the tools, compressed a 48,449-byte output through `sutra_compress`, and recovered the buried clue via `sutra_restore` (`status: ok`); the official `@modelcontextprotocol/inspector` reference client completed tools/list, compress and restore; Claude Code 2.1.268 reports `✔ Connected` for the same command | `sutra install` (OpenCode config, backup beside it, `--dry-run` writes nothing), or add the entry by hand: `python3 /path/to/sutra/scripts/sutra-mcp-server.py`. Codex (`~/.codex/config.toml`) is registered by `sutra install --client codex` alongside its automatic `PostToolUse` hook; Cursor (`~/.cursor/mcp.json`) and Windsurf/Cascade (`mcp_config.json`) are manual; see [automatic-install.md](../guides/automatic-install.md) | protocol tests: initialize/tools list/compress/restore round-trip, isError semantics, parse and method errors, EOF shutdown; OpenCode 1.19.0 end-to-end; Claude Code 2.1.268 health check, quota-free | MCP cannot intercept another server's result; the installer does not auto-write the manual client configs; Cursor and Windsurf hosts were not exercised; tools/call only; no resources/prompts; one server process per profile |
| Codex CLI | `PostToolUse` command hook (`continue: false` feedback) + official stdio MCP server through `codex mcp add` | **Yes, after a one-time `/hooks` trust review** | **Live host tested** — Codex 0.166.0 with a scripted Responses provider and a real Bash call: 10,110 B → 4,837 B in the model-facing request, marker + id, omitted middle line restored; Codex logged `hook: PostToolUse Stopped` | `sutra install --client codex` writes `$CODEX_HOME/hooks.json` (preserving other hooks), backs up, verifies the MCP entry with `codex mcp list --json`, and prints the `/hooks` instruction; `sutra uninstall --client codex` removes only SUTRA-owned entries | `tests/test_codex_hook.py`: replacement, recovery through the real MCP server, protected/non-string pass-through, second-pass no-op, malformed/fail-open, storage failure; `tests/test_codex_adapter.py`: preservation, backup, idempotence, dry-run, malformed JSON, spaces in paths, uninstall, doctor trust states | Codex truncates very large tool output before the hook, so only the host-supplied ~10 KB text is compressible and recoverable; trust is a host security decision and cannot be pre-recorded by the installer; `updatedMCPToolOutput` is rejected; hosted tools bypass hooks |
| Any subprocess-capable agent | CLI (`scripts/sutra-cli.py`), JSON on stdout, exit codes 0/1/2 | **No — manual** | **Implemented and tested in the repository** | call directly; no installation beyond the checkout | `tests/test_cli_adapter.py`: round-trip, statuses-as-results, usage errors, size cap, config | one process per invocation (no daemon); stdin capped at 64 MiB |
| OpenCode | generated native plugin (`tool.execute.after` V1 / `execute.after` V2 + tool registry + `context` request stage) | **Yes, installed automatically** | **Live host tested** — OpenCode 1.19.5 and 1.19.6, isolated config, real Bash tool, scripted provider: 48,436 B compressed to 18,649 B in the model-facing request (marker + id), then `sutra_restore` returned the buried clue with statuses `error`, `not_found`, `ok`. A second run on OpenCode 1.19.6 against a real model compressed a `bash` result of 36,001 B to 18,671 B and a `read` result of 55,687 B to 18,585 B, and the model answered the buried key (run transcript and cache store are operator-held, outside the repository) from the compressed text. Live OpenCode v2 2.6.6 (bundled with OpenChamber 2.11.1): 43,719 B → 3,251 B balanced, 1,202 B aggressive/beast, direct `sutra_restore` recovered the clue, request stage 43,719 B → 2,978 B, `SUTRA_ENABLED=0` unchanged | `sutra install --client opencode` writes `~/.config/opencode/plugins/sutra.js` and, when an OpenCode config exists, the MCP recovery entry; `sutra install --client openchamber` is the same adapter for OpenChamber; restart OpenCode | `sutra doctor`'s OpenCode probe (real CLI round-trip plus V1/V2 loader and hook contract checks when Node is available; `--client openchamber` also names the OpenChamber host evidence) | Tested on OpenCode 1.19.5 and 1.19.6 and OpenCode v2 2.6.6 (via OpenChamber 2.11.1); V1 request hook is plugin-contract tested, V2 request hook is live-tested; the compiled native binding runs in a worker thread with a 2.5 s timeout and falls back to the Python process on timeout, error or missing worker support; one short-lived Python process per oversized result (2.5 s timeout, fail-open); the configuring interpreter must remain available; the plugin is global for that config tree; Windows untested |
| OpenChamber | same generated OpenCode plugin loaded by OpenChamber's bundled OpenCode v2 server, with a directly callable `sutra_restore` | **Yes, installed automatically** | **Live host tested** — OpenChamber 2.11.1, bundled OpenCode 2.6.6 server, isolated HOME/XDG and managed `OPENCODE_CONFIG`, real `shell` tool, scripted provider: balanced 43,719 B → 3,251 B (92.56% saved), aggressive/beast → 1,202 B (97.25%), marker + id, clue hidden, direct `sutra_restore` 781 B `status: ok` with clue, exact 43,719-byte restore (SHA-256 matched); request stage 43,719 B → 2,978 B; `SUTRA_ENABLED=0` left 43,719 B unchanged | `sutra install --client openchamber` (or `--client opencode`) writes `<config>/opencode/plugins/sutra.js` and the shared OpenCode config's `mcp.sutra` entry; `sutra uninstall --client openchamber` removes only SUTRA's; `sutra detect` and `sutra doctor --client openchamber` report OpenChamber evidence | `tests/test_opencode_adapter.py`, `tests/test_opencode_doctor.py`, `tests/test_discovery.py`: install/idempotence/uninstall preserving comments and existing `plugins` entries, openchamber detection, V2 hook shapes, doctor V1/V2 checks; live run recorded in `docs/guides/automatic-install.md#openchamber` | OpenChamber desktop UI was not driven; the managed OpenCode v2 server it launches was run as the process under test (`ELECTRON_RUN_AS_NODE=1`); the plugin lives in the shared global OpenCode config tree, so one install serves OpenCode and OpenChamber; Windows untested |
| OpenClaw | generated native plugin (`agentToolResultMiddleware` with synchronous `tool_result_persist` fallback, `before_tool_call`, `after_tool_call` argument recording, `message_sending`, direct-only `sutra_restore` tool) + sibling `openclaw.plugin.json` manifest | **Yes, installed automatically** | **Live host tested** — OpenClaw 2026.12.4, isolated config and state, scripted provider, real `exec` tool: 43,718 B tool result → 3,250 B model-facing in balanced (92.57% saved), 1,202 B in aggressive and beast (97.25%); marker + id present, clue hidden, host `sutra_restore` returned 781 B `status: ok`, paged MCP restore byte-identical (SHA-256 matched); `SUTRA_ENABLED=0` and plugin-disabled controls stayed 31,965 B (host cap, no marker); `plugins inspect --runtime` reported no diagnostics and `toolNames: ["sutra_restore"]`. Earlier OpenClaw 0.1.0 run: 48,436 B → 18,649 B | `sutra install --client openclaw` writes `~/.openclaw/plugins/sutra.js` and sibling `openclaw.plugin.json` (config directory overridable with `SUTRA_OPENCLAW_CONFIG`) **and names the plugin in the host config** — OpenClaw only discovers a standalone file listed in `plugins.load.paths` and allowed in `plugins.allow`, which the installer writes alongside `plugins.entries.sutra.hooks.allowConversationAccess: true` for the `before_prompt_build` policy hook; a foreign plugin or foreign/invalid manifest is refused; `sutra uninstall --client openclaw` removes the generated plugin, its SUTRA-owned manifest, the load path and the conversation-access entry, and leaves `plugins.allow` alone; restart OpenClaw | `tests/test_openclaw_adapter.py`: middleware pre-model compression, synchronous persist fallback, replacement, recovery through the plugin tool and real MCP server, protected/non-string pass-through, second-pass no-op, malformed/fail-open, storage failure, the compress-then-deny loop through the contract-shaped hooks, manifest written/foreign-refused/removed, the config entry added once and removed again, doctor reporting a plugin the config does not name; `tests/test_cli_adapter.py`: `compress --session-id --arguments` records the identity `pre-execute` looks up, and a call without it records nothing; `tests/test_openclaw_doctor.py`: install, verify, idempotence, dry-run, uninstall, missing manifest, doctor trust states | The plugin must be CommonJS — the loader calls `require()`, so an ES module with top-level await fails to load; `sutra_restore` and `agentToolResultMiddleware` require the sibling `openclaw.plugin.json` manifest, with `contracts.tools` as a list of tool names; `sutra_restore` is direct-only so Tool Search does not defer it; `after_tool_call` is observation-only in 2026.12.4 with a truncated preview, so it records arguments (and keeps the legacy rewrite for older hosts); `agentToolResultMiddleware` transforms the current tool result before the host caps it but does not see the assembled provider request, so request-wide shortening needs `sutra proxy`; `before_tool_call` blocks only an exact recorded read repeat (a deny from the seam; every other answer or error lets the call run), and its invocation on the 2026.12.4 host agent path was not part of the recorded trim run; the compiled native binding runs in a worker thread with a 2.5 s timeout and falls back to the Python process on timeout, error or missing worker support; one short-lived Python process per oversized result (15 s timeout, fail-open); the configuring interpreter must remain available; the plugin is global for that config tree; Windows untested |
| DeepSeek Harness | host bundle on the harness's `tools/pre-execute` and `tools/post-execute` waterfalls (the latter calls `python -m sutra process-result` and replaces only the text blocks that changed) plus an `mcpManager` registration of the recovery server | **Yes, once the bundle loads** | **One command wires both stages** — `sutra install --client dsh` writes the bundle to `$DSH_HOME/sutra-host`, attaches it to the profile and composes it inside a preset when the profile declares presets; headless/preset-free profiles use the profile-level bundle and trim in a real headless session (43,719 B → 3,251 B balanced, marker and restore id) | `sutra install --client dsh`, then restart the harness; `sutra doctor --client dsh` reports the bundle, wiring (`preset=wired` or `preset=profile-level`) and saved stage from `$DSH_HOME/sutra/stats.jsonl` | `tests/test_cli_process_result.py`: replacement with a recoverable id, non-text pass-through, evidence-tool and small-result bypass, malformed payload; `tests/test_dsh_plugin.py`: bundle stages, store/stats path under custom `DSH_HOME`, mode switches; `tests/test_installer_dsh.py`: profile preset detection, doctor/install profile-level vs preset semantics | the plugin needs a Python that can import SUTRA (`python`, `pythonPath` and `mode` are plugin config); one short-lived process per oversized result with a 4 s timeout; when enabled, the compiled native binding runs in a worker thread with a 2.5 s timeout (capped by the configured timeout) and falls back to that process on timeout, error or missing worker support; every failure returns the result unchanged; the headless profile exposes no host MCP tool, so recovery uses the store through the configured MCP server |
| Cursor | native `postToolUse` hook (`updated_mcp_tool_output`) | **No adapter** | **Audited from official docs, not implemented** | MCP entry only, by hand (`~/.cursor/mcp.json`) | — | Cursor fires `postToolUse` for all tools but only replaces MCP tool output; built-in tool output cannot be replaced. No SUTRA hook is claimed. |

## Which lifecycle stage each adapter reaches

An optimizer can only act where the host hands it control. Seven stages matter:
before the conversation is constructed, before the prompt is assembled, before
the model request is sent, before a tool call executes, after a tool call
returns, after the model produces its answer, and provider usage reporting. A
"yes" below means the adapter really runs at that stage; "—" means the host
exposes no such boundary, and SUTRA does not claim it. Each cell describes what
an adapter does once its host has installed it and it is enabled; it does not
describe what one machine happens to have deployed. The request policy is
exercised directly by `tests/test_prompt.py`, while `tests/test_host_gate.py`
asks an installed `hermes` to admit the plugin and to compare its declared
hooks and middleware with what `register()` registered.

| Adapter | Before conversation | Before prompt | Before model request | Before tool call | After tool call | After generation | Usage reporting |
|---|---|---|---|---|---|---|
| Hermes Agent | — | — | **mode-enabled** | **yes** | yes | — | **observed** |
| Claude Code | — | — | — | — | yes | — | — |
| Codex CLI | — | — | — | — | yes | — | — |
| OpenCode / OpenChamber | — | — | **mode-enabled** | — | yes | — | — |
| OpenClaw | — | — | — | — | yes | — | — |
| MCP clients | — | — | — | — | explicit call | — | — |
| CLI | — | — | — | — | explicit call | — | — |
| Cursor | — | — | — | — | audited only | — | — |

OpenClaw's `agentToolResultMiddleware` runs after the tool returns and before
the host bounds that result for the model, but it sees only the current tool
result, not the assembled provider request, so OpenClaw stays "—" for
request-wide shortening.

**Before model request** on Hermes is the `llm_request` stage: the plugin
receives the assembled provider request and may return a replacement. That frame
sees the whole conversation — every system, user, assistant and tool message —
which is the only place an adapter can shorten material SUTRA did not produce.
Both payload shapes hosts use are handled: `messages` for the chat and Anthropic
modes, and `input` for the Responses and Codex modes, where a tool result is a
`function_call_output` item. A top-level system prompt (`system` or
`instructions`) is never read for trimming and never rewritten.
SUTRA uses it for one job: trimming *older* tool results. Two kinds of result
qualify. One that already carries a recovery marker is shortened in place. One
that does not (a result the host produced unmodified) is first written to the
recovery store and then shortened against the id that write returned; if the
store declines — disabled, over quota, entry too large — the result goes out
byte-identical. Nothing is removed from a request unless an id can bring it
back. The result a later message refers to stays whole: when a later assistant or
user message cites a result's recovery id, or names a distinctive token inside it
— a path, a symbol, an id-like name — that result is mandatory and is not
shortened in any mode, because removing it would delete the text the message is
about. Ordinary words such as `error` or `output` do not count, so the protection
does not freeze a noisy result the conversation merely mentions in passing.
When the same payload appears more than once in the older window, every
repeat after the first is replaced by a pointer to the id of the copy already in
the request, which is the cheapest removal available because the bytes are
redundant rather than merely large. The pointer goes into the payload's own
container — a string stays a string and a block list stays a block list, with
the pointer in the first text block and any non-text block left where it was.
The stage is enabled by the optimization mode in
`balanced`/`aggressive`/`beast`, disabled in `off` mode, and still opt-in on the
legacy `SUTRA_SEARCH` path (`SUTRA_PROMPT=1`). `SUTRA_PROMPT=0` explicitly
disables it in an active mode. The balanced default floor refuses a trim that
removes less than 25% of the request (10% in aggressive, 0% in beast) because a
rewrite moves the cached prefix; `SUTRA_PROMPT_MIN_SAVING_PERCENT` overrides it.
The stage never touches system, user or assistant text in either shape, never
touches the most recent messages, and never modifies the stored conversation.
`SUTRA_PROMPT_STORE_HOST=0` limits it to results that already carry a marker, at
the cost of leaving host-produced output alone. The stage also needs a host
running a plugin copy that declares it; a gateway that installed an earlier copy
keeps executing only the stages that copy declared, which is a deployment state
rather than a capability the repository can assert. A gateway runs as a service,
so `SUTRA_MODE` (and any explicit `SUTRA_PROMPT=0` override) has to reach that
process: export it in the unit (a
`~/.config/systemd/user/hermes-gateway.service.d/sutra.conf` drop-in with
`[Service]` and `Environment=SUTRA_MODE=balanced`, then `systemctl --user
daemon-reload` and restart) or the process keeps its own mode while everything
else works. `sutra doctor` compares the installed copy with this package; it
cannot see the service environment, so an enabled copy with the stage disabled
still reports `status=pass`.
Installation keeps the previous plugin in `<HERMES_HOME>/plugin-backups`, outside
the directory Hermes scans. A backup named `sutra.bak-<stamp>` beside the plugin is
itself a plugin directory with the same manifest name, and the host can load the
stale copy instead of the one just written.

What the stage costs is measured rather than assumed. `bench/request_stage.py`
builds a synthetic conversation, runs the real policy for each mode, and reports
bytes before and after alongside median and p95 wall-clock time and peak
allocation; it can also run the policy from several threads at once. On a
513,592-byte request with 40 recoverable results a call costs 21.7 ms median
(balanced), 23.5 ms (aggressive) and 24.5 ms (beast) with under 90 KiB peak, and
a 1,698,032-byte request with 80 results stays under 64 ms. Each candidate body
is scanned once and dependency protection consults a suffix token set built once
per request, so the cost follows request size rather than results multiplied by
body size.

A shortened result also keeps the lines that say what failed. From the stretch
that neither the head nor the tail reaches, a body whose text carries
`Traceback`, `FAILED`, `ERROR`, a `…Error:` name, `File "…", line N` or an
`assert` line contributes up to 2,048 bytes of those lines to the preview, and
they are paid for out of the head's own budget: the request does not grow by a
byte, a failure line simply replaces a line of context that said nothing. The
idea comes from a paired `pytest-fail` session in which the trim removed the
failure text, the agent re-ran the suite, and the pair cost more than it saved.

Synthetic requests say what the stage costs; recorded ones say what it finds.
`bench/replay_requests.py` reads request bodies a host saved before submission,
rebuilds the message list the middleware would see, and reports the same
figures together with two safety checks: every touched message must still carry
an id whose stored copy is byte-identical to the original, and every untouched
message must be byte-identical to what was recorded. A replay of twelve recorded
Hermes request bodies (1,075,715 bytes of conversation, 197 tool results) removed
1.1% in balanced, 4.3% in aggressive and 12.8% in beast, at a median of 13 to 17 ms
per call, with both checks passing for every file. The small balanced
figure is a property of that corpus rather than of the policy: those results
have a median size of 662 bytes and only three of the 197 exceed the balanced
8 KiB threshold, and the policy never touches the newest six messages. A corpus
of long command output, which is what the stage is aimed at, moves the same
threshold from marginal to consequential.

The host's own session store gives a second, larger sample that no failure was
needed to record. `bench/replay_sessions.py` opens `state.db` read-only,
rebuilds each conversation from its active messages and replays it: 200 sessions
(9,086,662 bytes, 5,698 stored tool results) lose 4.1% in balanced, 6.8% in
aggressive and 13.3% in beast, at a median of 0.2 to 0.8 ms per conversation, with
every touched result restorable and every untouched message byte-identical. A
result that already carried an id is counted as "already marked" rather than
re-verified, because its original belongs to the host store the benchmark does
not open.

The stage also keeps the prefix it already sent. A request whose results already
carry the notice comes back unchanged, so the second submission of the same
conversation differs from the first only where the conversation grew, and a
provider that caches processed prefixes is never asked to re-read text SUTRA
already shortened. When a host supplies a session id, Hermes `llm_request` and
the HTTP proxy also record the sent prefix in the bounded in-memory
`cache_state.py` ledger and replay it byte-for-byte on matching later requests
while it is within TTL, optimizing only newly appended messages; a cold-miss
report refreshes the freeze epoch for one full pass. The ledger is per-process
in-memory state: restarting the host or proxy, or using a fresh subprocess per
turn (the OpenCode plugin or stateless `sutra optimize-request`), loses
frozen-prefix replay and cache-hit accounting and can cold-rewrite the prefix,
while recovery stays exact. Missing or unrecognized
sessions fall back to the plain per-request path without a ledger entry. See
[cache.md](../reference/cache.md#cache-aware-request-state-in-memory). Retention itself is
single-flight: two sessions retaining the same payload at the same moment agree
on one id, and the store holds one entry, not two.

Three consequences follow, and they are the reason the capability set differs by
host rather than by SUTRA version:

1. **Skipping work is possible only in Hermes.** `tool_execution` is the single
   shipped frame that sees a call before it runs, so it is the only place the
   replay store can serve a recorded result instead of executing again. Every
   other adapter sees the result already produced and can only compress it —
   see [redundancy.md](../architecture/redundancy.md).
2. **Shortening the request before the model reads it is possible in Hermes
   only.** `llm_request` receives the assembled request and accepts a
   replacement, so the adapter can shorten older results that stay recoverable.
   Full selection is not implemented on that boundary: dropping whole items and
   returning a reordered set against a caller's budget still needs a caller, so
   `sutra context` takes its items explicitly and the selection code in
   [context-intelligence.md](../architecture/context-intelligence.md) runs where a caller can
   supply them and consume the plan.
3. **Provider usage is observed by Hermes and the HTTP proxy.** Hermes fires
   `post_api_request` with the usage summary of the response it already
   received and the payload's `session_id`, `model` and `provider`; the proxy
   reads the usage object from the answer it forwards and derives a session key
   only from an allowlist of non-auth headers (`x-opencode-session`,
   `x-session-id` and related names), never from authorization headers or API
   keys. SUTRA counts the buckets there — requests, reported versus unreported
   summaries, input and output tokens, and the cache read and write tokens when
   the provider sends them — and exposes them under `provider` in
   `sutra.metrics_snapshot()`. The same normalized usage updates the in-memory
   cache ledger when a session is known. On the loopback proxy these session
   headers are client-supplied; scoping rows by host/profile/store/upstream and
   keeping the exact raw-prefix hash as the content gate means a spoofed header
   can at most pollute that row's warm/cold state, never replay another
   session's content. That is observation: SUTRA never sets a cache flag, moves
   a cache breakpoint or asks a provider to cache anything, because a cache it
   cannot control would be a claim rather than a measurement.
   `sutra cost --usage-file` still prices a payload the caller supplies, and
   cache buckets stay labelled unavailable where the payload does not carry
   them.

### Request-stage status by host

The lifecycle table says which boundaries exist; this one says how far each host
has got, using the same vocabulary the rest of the documentation uses: something
is **implemented and verified** only when the code, its tests, the host's own
admission check and the host's own dispatch all agree. Admission alone is not
enough — a plugin can declare a stage that never runs — so
`tests/test_hermes_dispatch.py` starts a host plugin manager in a throwaway
`HERMES_HOME`, lets it discover and load this plugin, submits a request through
`hermes_cli.middleware` and asserts on what the host returns: a 92,984-byte
conversation goes out as 3,297 bytes with one marker whose stored copy is
byte-identical, a second submission comes back unchanged, and the
`post_api_request` hook records the usage it was handed. That test is opt-in
(`SUTRA_TEST_HERMES_DISPATCH=1`, `SUTRA_HERMES_SRC=<checkout>`) because it needs
a separate installation; what it does not prove is that a *running* gateway has
the current copy loaded, which the deployment note below still applies to.

The check that separates *installed* from *current* is `hermes.deployment()`: it compares the stages the installed `plugin.yaml` declares with the stages this package declares, and compares the code files byte for byte. A copy that declares fewer stages is reported as stale rather than healthy, because Hermes executes exactly what the directory declares. On the machine this was written on the installed copy predates the request stage, so `sutra doctor` prints `copy=stale missing_stages=llm_request, post_api_request probe=the installed copy predates this package: it does not declare llm_request, post_api_request; run sutra install --client hermes and restart the gateway`. That report is the honest state of this installation: implemented, verified in the repository, not yet running live.


| Host | Boundary | Status |
|---|---|---|
| Hermes Agent | `llm_request` | **Implemented and verified in the repository.** The policy has tests, the host executes it end to end in `tests/test_hermes_dispatch.py` (discovery → middleware → rewritten request → observation hook), and `hermes plugins validate` accepts the declared stage. It is **pending deployment** in any gateway whose installed plugin copy predates it, and `sutra doctor` names that state instead of passing it: `copy=stale` with the stages the installed copy does not declare. |
| Claude Code | none for the request | **Not implemented, and audited.** Claude Code 2.1.268 accepts `SessionStart`, `SessionEnd`, `Notification`, `UserPromptSubmit`, `PreToolUse`, `PermissionRequest`, `PostToolUse`, `Stop`, `SubagentStop` and `PreCompact`. None of them receives the assembled provider request; `UserPromptSubmit` may add context and `PostToolUse` may replace the result of the call that fired it, and neither can shorten the conversation already built. |
| Claude Code | `ANTHROPIC_BASE_URL` (forwarding proxy) | **Implemented in the repository, opt-in, not verified against the live client.** Claude Code honours `ANTHROPIC_BASE_URL` (the string appears 54 times in the 2.1.268 bundle), so `sutra proxy` gives the policy a request boundary the hook system does not: the client sends `/v1/messages` here, older recoverable tool results are shortened, and the request continues to the upstream with every other header, path and query untouched; the response streams back byte for byte. A rewrite failure leaves the request intact — the original bytes are forwarded once. `tests/test_proxy.py` drives a real socket pair (client → proxy → fake upstream) and asserts the credential header survives, a host-produced result's id restores the exact bytes, non-messages paths and malformed JSON pass through, `off` mode forwards untouched, a streamed `text/event-stream` answer arrives as four intact events, `HEAD`/`OPTIONS` are forwarded with their headers, the CLI process serves the same request when started the way an operator starts it, and a dead upstream returns 502 without echoing the URL. A Messages-API body is handled in its own shape: a `tool_result` block inside a user message is shortened in place, `tool_use_id`, `is_error` and `cache_control` survive, and only a message carrying a single result is ever replaced by a pointer, so no `tool_use` loses its answer. When a session header from the non-auth allowlist is present, the proxy also records the sent prefix and the answer's usage in the in-memory cache ledger and replays a matching frozen prefix on later turns; without one it falls back to the plain rewrite path. A live attempt on this machine reached the proxy — the client sent its `HEAD /w/claude/api/hello` check, which the proxy answered from the upstream — but the installed client's OAuth session had expired (`Failed to authenticate: OAuth session expired and could not be refreshed`), so that attempt did not complete a model turn and the rewrite path is proven by the socket tests, not by a live turn. |
| Codex CLI | none for the request | **Not implemented.** The Responses `input` shape is handled whenever a host supplies it, but Codex CLI offers no hook at that boundary. |
| OpenCode | `experimental.chat.messages.transform` | **Implemented in the repository, mode-enabled in active modes, plugin-contract tested.** OpenCode 1.19.6 hands a plugin the assembled conversation before the provider call, so the generated plugin sends `part.state.output` strings together with message order and roles to `sutra shorten-results` in one subprocess; setting `SUTRA_OPENCODE_SPOKEN_TEXT=1` opts into sending writable system/developer/assistant spoken text as an additive `spoken_texts` field. The command applies the same policy as Hermes `llm_request`: `SUTRA_PROMPT_KEEP_LAST`, `SUTRA_PROMPT_MIN_REQUEST_BYTES`, `SUTRA_PROMPT_MIN_MESSAGE_BYTES`, `SUTRA_PROMPT_MIN_SAVING_PERCENT`, citation/dependency protection, duplicate collapse, `SUTRA_PROMPT_MAX_MESSAGES` and `SUTRA_PROMPT_STORE_HOST`. It writes back only a string whose original the store kept, fails open, touches nothing but that string, and the marker's id restores the exact bytes. The generated module exports a default definition with `id`, `server()` (OpenCode 1.19.6 module loader) and `setup(ctx)` (V2 loader), plus the legacy named `Sutra` factory; helper functions are not exported, so neither loader mistakes one for a plugin. `tests/test_opencode_request_stage.py` pins the command seam and policy parity with `prompt.prepare`; the loader shape is checked by the OpenCode doctor and Node probes. In a live OpenCode v2 2.6.6 session (OpenChamber 2.11.1 bundled server, isolated HOME/XDG, managed `OPENCODE_CONFIG`), the V2 `context` hook shortened a 43,719-byte tool result in an older message to 2,978 bytes in the provider request (93.19% saved) with a `[sutra: request copy … id="su_…" sutra_restore]` marker, and the id restored all 43,719 bytes byte-identically. The V1 1.19.x request hook remains plugin-contract tested. |
| OpenClaw | none for the request | **Not implemented.** OpenClaw 2026.12.4's `agentToolResultMiddleware` sees only the current tool result before it is bounded for the model, not the assembled conversation already built. |
| MCP clients | none | **Technically unavailable.** A server sees only the requests addressed to it. |
| CLI | none | **Not applicable.** A subprocess filter has no request to read. |

Those "none" rows are checked, not assumed: the Claude Code row comes from the
hook event names the installed 2.1.268 bundle accepts, the OpenCode row from
`tool.execute.after`, and the OpenClaw row from the 2026.12.4
`agentToolResultMiddleware` / `tool_result_persist` contract, which carries only
the tool result.

## Detection and diagnosis

`sutra detect` is read-only and reports concrete evidence, the selected
mechanism, and an honest capability tier for Hermes, Claude Code, OpenCode,
OpenChamber, OpenClaw, Cursor, Codex CLI, DeepSeek Harness, and
Windsurf/Cascade. Codex is `automatic` only when the SUTRA hook is installed.
OpenChamber is detected from its executable, its app config directory
(`~/.config/openchamber`, overridable with `OPENCHAMBER_DATA_DIR` or
`OPENCHAMBER_CONFIG_DIR`), or the shared installed OpenCode plugin. OpenClaw is
detected from its executable, its generated `plugins/sutra.js` (it can be
installed before the host exists), or a host config that names SUTRA (or cannot
be parsed); an unrelated `<config>/openclaw.json` alone is not reported as an
installed SUTRA integration. DeepSeek Harness is detected from its profile
manifest or copied bundle. `sutra doctor` reports all automatic clients by
default, including `not-installed` rows; it executes the Hermes, Claude Code,
OpenCode, OpenChamber, OpenClaw, Codex and DeepSeek Harness probes, and reports
Codex's trust state. OpenCode's probe includes a real CLI round-trip, V1 and V2
hook-shape checks when Node is available, a directly callable V2
`sutra_restore`, and a protected diff that must stay byte-identical;
`--client openchamber` additionally checks the OpenChamber host evidence rather
than the `opencode` CLI. See
[universal-integration.md](../guides/universal-integration.md) for the host audit and
[automatic-install.md](../guides/automatic-install.md#read-only-detection) for detection.

## Adapter usage

### Claude Code (automatic)

The supported path is the installer; it detects Claude Code, writes the user
settings, registers the MCP recovery server, backs up every edit, and then runs
the same probe as `sutra doctor`:

```bash
sutra install --client claude
sutra doctor
```

For a manual checkout install, add the hook to project or user settings, with
an absolute path. An install provides `sutra-hook`; a checkout runs the script
it wraps:

```json
{
  "hooks": {
    "PostToolUse": [
      {"hooks": [{"type": "command",
                  "command": "/home/you/.sutra-venv/bin/sutra-hook"}]}
    ]
  }
}
```

Checkout alternative: `python3 /path/to/sutra/scripts/sutra-claude-code-hook.py`.

Add the MCP server for recovery:

```json
{"mcpServers": {"sutra": {"command": "/home/you/.sutra-venv/bin/python",
                          "args": ["-m", "sutra.mcp"]}}}
```

Checkout alternative: `python3 /path/to/sutra/scripts/sutra-mcp-server.py`.

The hook and the MCP server must use the same store. Set `SUTRA_STORE_DIR` in
both environments (or set `HERMES_HOME` for both); otherwise the marker's id
resolves against a different directory and `sutra_restore` answers
`not_found`. With the defaults, both use `$HERMES_HOME/cache/sutra-store`.

The hook is fail-open: a parse error, a missing `tool_response`, a non-text
result, an envelope that is not valid UTF-8, or any internal failure prints `{}`
and leaves the original tool result untouched. It never decodes its protocol
input with replacement characters. When storage is unavailable it still
returns the original result unchanged, logs a warning to stderr, and quotes no id.

A tool result reaches the hook in three shapes, and all three are trimmed: a
plain string, a dict whose named text fields (`output`, `stdout`, `stderr`,
`content`, `text`, `result`, `data`) hold the text, and a dict whose text sits
one level down. `Read` answers with the second nested kind —
`{"type": "text", "file": {"filePath": …, "content": …}}` — and that
`file.content` slot carries the host's largest result type, so it is trimmed in
place while `filePath`, `numLines`, `startLine` and `totalLines` are copied
through unchanged. The caller's object is never mutated, and a shape the seam
does not recognise comes back identical.

When Claude Code persists a large Bash/PowerShell result, the hook reads the
full file named by `persistedOutputPath` only if it is a regular `.txt` file of
the declared size under that session's `tool-results` directory. It never
compresses the 30,000-character preview: if the file cannot be read safely, the
result is left alone. The evidence and the failure cases are in
[automatic-install.md](../guides/automatic-install.md).

### CLI

```bash
# compress a tool output (stdin or --file), one JSON object out
python3 scripts/sutra-cli.py compress --tool bash < output.txt
# retrieve retained evidence; the recovery protocol, verbatim
python3 scripts/sutra-cli.py restore --session-id my-session --id su_… --mode search --query "error" --context 2
# search is case-sensitive by default; --ignore-case matches without case
python3 scripts/sutra-cli.py restore --session-id my-session --id su_… --mode search --query "error" --ignore-case
# explicit operator escape when no session context is available (owned entries only)
SUTRA_RESTORE_UNSCOPED=1 python3 scripts/sutra-cli.py restore --id su_… --mode full
# or pass the CLI flag directly
python3 scripts/sutra-cli.py restore --unscoped --id su_… --mode full
# resolved configuration (no secrets)
python3 scripts/sutra-cli.py config
```

`--case-sensitive` and `--ignore-case` are mutually exclusive. Omitting both
keeps the recovery protocol's default, which is case-sensitive.

Exit codes: `0` a result was produced (including explicit recovery statuses,
and a `--file` the engine refuses to rewrite as too large); `1` internal
failure, stdin above 64 MiB, or input that is not valid UTF-8 (JSON error on
stdout); `2` usage error. Invalid bytes are rejected, never replaced with
U+FFFD. Only stdin is size-checked by the CLI: a larger `--file` is read and
returned unchanged by the engine (`too-large-kept`) with exit 0. Uninstall:
delete the scripts; retained originals live under `HERMES_HOME` (see
[troubleshooting](../guides/troubleshooting.md#removing-it)).

### MCP server

The package ships the same server as `sutra-mcp` and `python -m sutra.mcp`;
the checkout path remains available. `sutra install` registers it for OpenCode
by editing that client's config textually (backup written first);
`sutra install --dry-run` prints the change and writes nothing, and
`sutra uninstall` removes exactly the entry it added. For any other client,
add:

```json
{"mcpServers": {"sutra": {"command": "python3",
                          "args": ["/path/to/sutra/scripts/sutra-mcp-server.py"]}}}
```

The server speaks newline-delimited JSON-RPC 2.0 on stdio, exposes
`sutra_compress` and `sutra_restore`, and exits cleanly on stdin EOF. A request
line that is not valid UTF-8 receives one `-32700` parse error and the loop
keeps serving; it does not kill the server. Point `HERMES_HOME` at a dedicated
directory to isolate its store from a Hermes profile.

MCP stdio has no per-call session id. The server never reads `session_id` or
`unscoped` from tool arguments; an entry owned by a session answers `denied`
unless the operator explicitly starts the process with
`SUTRA_RESTORE_UNSCOPED=1`. The Claude Code, Codex, OpenCode and DeepSeek
Harness installers add that environment variable to the MCP server entry
they configure, because their hooks/tool stages store entries with the host
session id and their recovery path goes through that stdio process. Add the
same environment entry to a hand-written MCP configuration if you need to
restore hook-owned entries through it; entries written without a session remain
restorable without it. Uninstall: remove the server entry from the client
config.

## What is verified where

- **Real host (Hermes)**: scripted-provider E2E runs the real gateway, real
  terminal tool, real middleware, real store and recovery through the host's
  Tool Search bridge — `scripts/e2e/run.sh`; recorded 8/8 lifetime and 2/2 on
  2026-10-24. This harness is manual (it needs a Hermes installation), not CI.
- **Real host (OpenCode)**: OpenCode 1.19.5 with a scripted provider; the
  model-facing request log is the evidence (48,436 B → 18,649 B, marker seen,
  clue recovered; see [automatic-install.md](../guides/automatic-install.md#opencode)).
- **Real host (OpenChamber / OpenCode v2)**: OpenChamber 2.11.1's bundled
  OpenCode 2.6.6 server, isolated HOME/XDG and managed config, scripted
  provider and real `shell` tool: 43,719 B → 3,251 B balanced (92.56%) and
  1,202 B aggressive/beast (97.25%), marker + id, direct `sutra_restore`
  recovered the clue, exact 43,719-byte restore; the V2 `context` hook shortened
  43,719 B → 2,978 B in the request; `SUTRA_ENABLED=0` left 43,719 B unchanged;
  see [automatic-install.md](../guides/automatic-install.md#openchamber).
- **Live host (OpenClaw)**: OpenClaw 2026.12.4, isolated config and state, a
  scripted provider and the real `exec` tool: a 43,718-byte tool result
  reached the model at 3,250 bytes in balanced and 1,202 bytes in aggressive and
  beast, with the marker and id, the clue hidden, `sutra_restore` returning
  781 B (`status: ok`), and a paged MCP restore byte-identical to the original.
  `SUTRA_ENABLED=0` and the plugin-disabled control stayed at 31,965 B with no
  marker; see [host-validation.md](host-validation.md).
- **Live host (Claude Code)**: Claude Code 2.1.268, isolated `HOME` and
  `CLAUDE_CONFIG_DIR`, a scripted Anthropic-compatible provider and a real
  Bash tool call. The model-facing request carried the compressed 18,645-byte
  (18,641-character) result for a 70,888-byte persisted output, and
  `sutra_restore` returned the buried clue through MCP. The run used the scripted provider; see
  [automatic-install.md](../guides/automatic-install.md). A 2.1.330 run on 0.1.1
  (`ac4f57e`) compressed a 43,719-byte fixture to 3,250 B balanced (1,201 B
  aggressive and beast), restored 43,719 bytes identically through MCP, and
  verified `sutra install --client claude`, `sutra doctor --client claude` and
  `sutra uninstall --client claude` end to end.
- **Hook level (Claude Code)**: `tests/test_claude_code_hook.py` invokes the real
  hook process with `PostToolUse` events, including the persisted-output shape,
  its size/symlink/tool-name refusals, recovery through the MCP server,
  pass-through and fail-open.
- **Unit + protocol tests (CI, every push)**: engine rules, store, recovery
  protocol, Hermes middleware contract, the `core` seam, and adapter contracts
  (CLI/MCP over real subprocesses and pipes; the hook over real stdin/stdout).
- **Live-model experiments**: the frozen A/B protocols
  ([ab-benchmark.md](../development/ab-benchmark.md)) — v1 (8 tasks, default), v2 (30 tasks)
  and v3 (6 large-result tasks); measurement records and their caveats live in
  that document.

These layers are not interchangeable and are never reported as each other.

### Running the proxy

The proxy is a separate foreground process, because it has to sit between the client and the provider:

```
sutra proxy --port 8787 --upstream https://api.anthropic.com
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude
```

It binds `127.0.0.1` only and answers `GET`, `HEAD`, `OPTIONS`, `PUT`, `PATCH` and `DELETE` by forwarding them unchanged; only a `POST` whose path ends in `/v1/messages` (Anthropic Messages) or `/chat/completions` (OpenAI Chat Completions) is read. It never reads, logs or rewrites a credential header, never changes the model, the path or the query, and never stores the request itself — only the tool results the policy chose to shorten, under the same recovery ids the rest of SUTRA uses. `GET` requests and every other path are forwarded unchanged, so a host that calls other endpoints keeps working. Stopping the proxy puts the client back on the direct path as soon as it points at the provider again. A target that names another origin — `http://…`, `//…`, a backslash or whitespace — is answered with `400` instead of being forwarded, and a header whose name or value carries a control character is dropped on both legs rather than relayed.

The answer is the one place where a session reports what the provider charged for. Anthropic sends `input_tokens`, `output_tokens`, `cache_read_input_tokens` and `cache_creation_input_tokens`; OpenAI sends `prompt_tokens`, `completion_tokens` and `prompt_tokens_details.cached_tokens`. The proxy reads at most the first 256 KiB of each modelled answer — a streamed answer's `message_start` event too — maps the two cache buckets onto the names the rest of SUTRA counts, and records them through `metrics.record_provider_usage()`. The bytes the client receives are the provider's, unchanged; an answer that reports no usage is counted as not reported rather than as zero.

### Pointing a host at the proxy

A host connects through the proxy by pointing its OpenAI- or Anthropic-compatible base URL at the loopback port. Nothing else about the host changes: its model, credentials, headers and responses stay its own, and only the body of a tool-heavy request is rewritten.

### DeepSeek Harness: one command for both stages

DeepSeek Harness has no settings file a third party may edit; a capability arrives as a *bundle* — a package directory that carries a `dsh.bundle.patch` — and the supported way to attach it is the harness's own plugin command. `sutra install --client dsh` does exactly that:

```
sutra install --client dsh
sutra doctor --client dsh
```

It copies one small bundle to `$DSH_HOME/sutra-host`, fills in the interpreter that can import SUTRA, runs `dsh plugin --profile <profile> add <bundle>`, and wires the bundle according to the profile's shape. Profiles that declare agent presets (a `preset-*` entry in `cordis.yml`/`cordis.patch.yml`, or a preset-declaring bundle such as `@deepseek-ai/dsh-web-app`) require the bundle inside a preset, because the harness scopes `tools/post-execute` to the calling agent's scope chain; install inserts it into the first editable preset block and warns when none exists. Headless and preset-free profiles (`headless`, `acp`, `sdk`) declare no agent presets, so the profile-level bundle is active; install reports that wiring instead of warning, and the real `dsh --profile <name> headless` run trims correctly. An existing bundle is backed up as `sutra-host.bak-<stamp>` before a changed rewrite. The bundle wires the two stages this harness exposes: `tools/post-execute` trims an oversized tool result through `python -m sutra process-result` (the same seam every other host calls), and `mcpManager.register` exposes the recovery server so the id the marker quotes can be exchanged for the exact bytes the store kept. Restart the harness once after installing; a loaded bundle logs `sutra: host bundle loaded`. The proof that it is working is not the doctor line but a tool result the model receives: an oversized one arrives as head and tail around a marker like `[sutra: partial · 45,781 bytes elided (large output) · id=su_… · retrieve: sutra_restore(id="su_…", mode="bytes", start=12249, end=58030)]`.

The bundle resolves its recovery store and `stats.jsonl` under `$DSH_HOME/sutra` (`~/.dsh/sutra` when `DSH_HOME` is unset), matching the Python adapter and `sutra doctor` even when `DSH_HOME` points outside the home directory. The doctor line answers a different question from `attached`. `sutra doctor --client dsh` reads that same `stats.jsonl` and reports `stage=saved rewrites=N saved=… last=…` once a tool result has actually been through it; until then it reports `stage=never` and names `no tool result has been trimmed in this harness yet` as a problem, so a wired-but-idle install is not mistaken for a working one. Preset profiles report `preset=wired` when the bundle is inside a preset and `preset=missing` when it is not; headless/preset-free profiles report `preset=profile-level` and pass once the bundle is current, attached and saving. An attached bundle and a saving stage are different claims, and both are visible.

The same seam log backs `sutra stats`: point `SUTRA_STATS_FILE` at `$DSH_HOME/sutra/stats.jsonl` and the command reports rewrites, bytes, rules and tools for this harness, beside the request-stage section.

The request stage is deliberately absent. The harness hands a plugin a model route on `agent/request` (a provider and model, not the outbound message array), and its history rewriting belongs to compaction, so a plugin that claimed to trim the outbound prompt there would be describing a hook the harness does not expose. A harness that wants the request stage can still point a provider's `baseURL` at `sutra proxy`, as below.

DeepSeek Harness reads its providers from the `llm-pi-ai` entry in `~/.dsh/profiles/desktop/cordis.patch.yml`. Adding a provider whose `baseURL` names the proxy routes that provider's traffic through the policy, while the key stays where the entry already keeps it:

```yaml
- id: llm-pi-ai
  name: "@deepseek-ai/dsh-llm-pi-ai"
  config:
    providers:
      sutra:
        displayName: SUTRA proxy
        apiKeyEnv: COMMANDCODE_API_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:8787
        models:
          - id: deepseek/deepseek-v4.1-flash
            name: DeepSeek V4.1 Flash
            contextWindow: 1000000
            maxTokens: 65536
```

The matching upstream is the origin the provider entry used before — `sutra proxy --upstream https://api.commandcode.ai` for a `commandcode` base URL of `https://api.commandcode.ai/provider/v1`. The client's own path, `/provider/v1/chat/completions`, arrives at the proxy unchanged and is forwarded to the same path on that origin, because the rewrite matches a path suffix rather than a fixed path.

OpenCode takes the same base URL under `provider.<id>.options.baseURL` in `opencode.json`, and Codex CLI honours `OPENAI_BASE_URL` for an API-key login. Claude Code uses `ANTHROPIC_BASE_URL`, shown above. Each of these hosts keeps its own native integration where one exists — Hermes uses its middleware, OpenCode its transform hook — and the base URL is the fallback for a host that exposes no hook at all.


## Request-wide hybrid layer

Active modes run the request-wide hybrid controller (`hybrid.py`) where the host boundary exposes enough of the request:

- **Hermes `llm_request`**: full request messages, system/instructions and tool catalog.
- **HTTP proxy** (`/v1/messages`, `/chat/completions`): full JSON body; the controller runs before the existing compact re-encode and fails open to the original bytes.
- **Standalone CLI**: `sutra optimize-request` accepts a full request JSON object on stdin and prints the optimized request plus a JSON report (`changed`, bytes/tokens, weighted cost, output benefit, cache penalty, net weighted saving, tokenizer, weights, baseline SHA-256, restores, retries, layers, reason).
- **OpenCode `experimental.chat.messages.transform`**: the existing `shorten-results` protocol is unchanged, and an additive opt-in `spoken_texts` extension lets the plugin send writable system/developer/assistant spoken text for compaction when `SUTRA_OPENCODE_SPOKEN_TEXT=1` is set (off by default). Top-level system prompts and tool catalogs are outside this hook; route OpenCode through the proxy when those layers are needed.
- **Post-call-only hosts** (Claude Code hook, Codex hook, DeepSeek Harness, OpenClaw) remain tool-result only unless routed through the proxy.

The controller preserves the existing request-stage contracts: newest messages, user messages, roles and container shapes stay intact, patches and JSON shapes are untouched, and tool schemas keep names, types, `required`, `enum`, `default`, ordering and other keys while `$schema` annotations are stripped and `description` strings are compacted/capped. Tool-result, assistant-history, tool-history and retained instruction previews remain byte-recoverable by marker id, including re-preview of older previews and bounded citation-window/closed-fence excerpts; host-retainer ids are keyed per store with a per-store secret, while engine ids stay content-addressed. Prose and description compaction are preserve-gated wording reduction with no recovery id, `off` is byte-identical, and all existing tests remain green. Deterministic combined-stack results and limits are reproducible with `bench/hybrid_stack.py` and described in the [hybrid optimizer design](../architecture/hybrid-optimizer-design.md).
