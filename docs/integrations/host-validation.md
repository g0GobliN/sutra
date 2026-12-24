# Host validation

SUTRA is only useful if the host actually replaces its tool result with the
compact one and can still recover the original bytes. This page describes how to
check that on a real installation, and what the test suite already covers so you
know which gaps you are closing yourself.

## The contract every host must satisfy

A host integration is correct when, for one tool result that SUTRA changed:

1. the host receives the compact text and the marker,
2. the marker quotes a recovery id, and
3. `sutra restore --id <id>` returns bytes identical to the original.

If any step fails, the host must keep the original text. SUTRA never trades
correctness for pressure: a failed store, an over-limit payload, a refused
rewrite or a host error all fall back to the original.

## Hosts shipped in this repository

| host | entry point | how it is wired |
|---|---|---|
| Hermes | `hermes.py` | native plugin hooks: `tool_execution` and `llm_request` middleware, plus a `sutra_restore` tool |
| Claude Code | `claude_code.py`, `scripts/sutra-claude-code-hook.py` | `PostToolUse` hook replacing `updatedToolOutput`; MCP server for `sutra_restore` |
| Codex | `codex.py`, `scripts/sutra-codex-hook.py` | `PostToolUse` feedback hook (`continue: false`) plus MCP recovery |
| OpenCode | `opencode.py`, `opencode_plugin.js` | generated plugin: default `{ id, server(), setup(ctx) }` plus legacy named `Sutra`; V1 `tool.execute.after` and `experimental.chat.messages.transform`; V2 `execute.after` and `context` hooks and a directly callable `sutra_restore` (`options.codemode: false`), backed by the compatible native binding first, then `sutra compress` / `sutra shorten-results` |
| OpenChamber | `opencode.py`, `opencode_plugin.js` | same generated plugin loaded from the shared global OpenCode config tree by OpenChamber's bundled OpenCode v2 server; `sutra install --client openchamber`, `sutra detect` and `sutra doctor --client openchamber` report the OpenChamber host |
| OpenClaw | `openclaw.py`, `openclaw_plugin.js` | generated CommonJS plugin plus sibling `openclaw.plugin.json` manifest: `before_tool_call` (`sutra pre-execute`), `agentToolResultMiddleware` (async pre-model transform of tool results) with a synchronous `tool_result_persist` fallback, `after_tool_call` (call-argument recording and legacy rewrite) and `message_sending` (compatible native binding first, then `sutra compress` subprocess), and a direct-only `sutra_restore` tool |
| DeepSeek Harness | `dsh.py`, `dsh_host_index.js` | host bundle: `tools/pre-execute` (`python -m sutra pre-execute`), `tools/post-execute` (`python -m sutra process-result`, or the compiled Node binding when enabled), and `mcpManager` registration for the recovery server |
| MCP | `mcp.py` | stdio server exposing explicit `sutra_compress` and `sutra_restore` tools; it does not intercept other servers automatically |
| CLI | `cli.py`, `scripts/sutra-cli.py` | explicit subprocess commands: `compress`, `restore`, `process-result`, `shorten-results`, `pre-execute`, `config`, `map` |
| Proxy | `proxy.py` | opt-in loopback request boundary for `/v1/messages` and `/chat/completions`; shortens older recoverable results |

The Node adapters try the optional compiled binding first only when it is
present and compatible (`processResultArity() >= 18`) and after reading the
resolved settings from `sutra config --json`. The binding answers only the
balanced default configuration and declines other modes, token budgets,
parser-claimed payloads and unsupported shapes, so the adapter falls back to the
Python seam and receives the same engine answer. OpenCode and OpenClaw fall back
to `sutra compress`; DeepSeek Harness falls back to `python -m sutra
process-result` and opts into the binding with `config.native` or
`SUTRA_NODE_NATIVE=1`. OpenCode's request stage uses `sutra shorten-results`.
Adapters still start Python for their own setup — live limits/config resolution,
the recovery server, or the load-time probe — and a missing or broken binding
never changes a result.

## What the suite covers

```
python3 -m pytest -q tests/test_adapter_contract.py \
    tests/test_cross_integration_conformance.py tests/test_cli_process_result.py \
    tests/test_dsh_plugin.py tests/test_hermes_adapter.py \
    tests/test_hermes_dispatch.py tests/test_host_gate.py \
    tests/test_opencode_adapter.py tests/test_openclaw_adapter.py \
    tests/test_node_binding.py tests/test_native_parity_modes.py
```

These tests drive each adapter's seam the way the host does (a fake hook or a
recorded payload), assert that the compact text carries a recoverable marker, and
assert the unchanged path when compression is off or refused. The conformance
and native parity tests also pin that the same payload gets the same decision and
bytes across surfaces, after normalising only the recovery id. They do **not**
run a live Claude Code, Codex, OpenCode, OpenClaw, DeepSeek Harness or Hermes
session, so they cannot prove that a particular host version calls the hook you
think it does.

## Checking a live installation

1. Install into the host as documented for that host, then run one command whose
   output is plainly repetitive, for example `ls -R` in a large tree, or a test
   run that prints a stack trace.
2. Look for the marker in the result the model sees. It has the shape
   `[sutra:<id> … omitted …]`; the ellipsis text differs per mode but the id does
   not.
3. Copy the id and run `sutra restore --id <id>`. The output must be byte-identical to
   the original command output; `sutra stats` must show the entry.
4. Repeat with SUTRA disabled (`SUTRA_ENABLED=0` or `SUTRA_MODE=off`, or disable
   or remove the host integration): the result must be untouched — no marker,
   store entry, stats record or request change. Both switches are a full
   disable (see [modes.md](../reference/modes.md)). Earlier 0.1.1 host runs kept base
   head/tail compression under `SUTRA_MODE=off` (43,719 bytes to 18,552 on
   OpenCode and 18,551 on Claude Code); the fix below supersedes that behavior.
   An explicit legacy `SUTRA_SEARCH=off` is different: it still only disables
   the search layer.

If step 2 shows no marker where you expected one, check `sutra stats` first: a
payload that was already small, already compressed, or marked as protected is
left alone by design.

## Reporting a validation

Record the host version, the command, the marker id and the `sutra restore` diff
in the pull request or issue. A host claim without that evidence is a guess, and
the parity rules in this repository treat it as one.

## Validations performed

Live evidence in this repository has two forms: direct host runs described
below, and host proofs captured from a real host process with a scripted local
provider (Claude Code 2.1.268, Codex 0.166.0, OpenCode 1.19.5/1.19.6,
OpenChamber 2.11.1 bundled OpenCode 2.6.6, OpenClaw 0.1.0 and OpenClaw
2026.12.4) recorded in
[integrations.md](integrations.md) and
[automatic-install.md](../guides/automatic-install.md). Each record covers only the host
and version named in it. Two hosts were also driven end to end on a live
installation rather than through a fake seam, using the same 43,719-byte,
700-line log as the tool result. A multi-host run on 0.1.1 (`ac4f57e`) added
2026-12-22 evidence for every host below, recorded under
[Multi-host run on 0.1.1 (2026-12-22)](#multi-host-run-on-011-2026-12-22).

### DeepSeek Harness

* bundle: `~/.dsh/sutra-host/` (the `dsh.bundle.patch` entry in `package.json`),
  attached to the profile and composed inside its agent preset
* the host had already stored 120 entries in `~/.dsh/sutra/store/`; an entry it
  wrote itself restored through `sutra restore`
* driving the documented seam (`process-result` with the same payload):
  marker `su_ce183632f22f8432a5fb00d4c37dbbbd`, 18,628 bytes returned
* paging `sutra restore --id … --mode bytes --start N` reassembled 43,719 bytes,
  identical to the original
* headless profiles (`--from-default-profile headless`) declare no agent
  presets, so the profile-level bundle is active and `sutra doctor --client
  dsh` reports `preset=profile-level`; profiles that declare presets (for
  example `web` or `desktop`) still require the bundle inside a preset
  (`preset=wired`, otherwise `preset=missing`)
* the bundle keeps its recovery store and `stats.jsonl` under `$DSH_HOME/sutra`
  (`~/.dsh/sutra` when unset), matching `sutra doctor` for custom `DSH_HOME`
  paths rather than always using `$HOME/.dsh/sutra`

### Hermes

* `sutra install --client hermes` refreshed a stale copy; `sutra doctor` reports
  `copy=current automatic=yes status=pass`
* driving `tool_execution` as the middleware does: marker
  `su_0a89916dcf6bdc787f614efebfdf9158`, 18,628 bytes returned, first and last
  lines retained
* paging the restore against `~/.hermes/cache/sutra-store` recovered 43,719
  bytes, identical to the original

### Multi-host run on 0.1.1 (2026-12-22)

Fixture: a 43,719-byte, 700-line synthetic log with a planted clue at line 350
and two failure lines at lines 351–352. Each host ran in an isolated home and
config directory against a local scripted provider and a real tool call; no
paid model call was made. Tested at `main` commit `ac4f57e` (`sutra 0.1.1`),
with OpenClaw re-run after the 2026.12.4 fix at commit `07f0685`.

- **OpenCode 1.19.6** — balanced 43,719 → 3,251 B, aggressive and beast →
  1,202 B; `SUTRA_ENABLED=0` left all 43,719 B unchanged and marker-free;
  `sutra_restore` recovered the clue and paged MCP restore returned 43,719
  bytes identical to the original.
- **OpenChamber 2.11.1 (bundled OpenCode 2.6.6 server)** — isolated HOME/XDG
  and managed `OPENCODE_CONFIG`, scripted loopback provider and real `shell`
  tool on the same 43,719-byte fixture: balanced 43,719 → 3,251 B (92.56%
  saved), aggressive and beast → 1,202 B (97.25%), marker and id present, clue
  hidden, direct `sutra_restore` tool returned 781 B `status: ok` with the clue,
  and restoring the id returned all 43,719 bytes with matching SHA-256. With
  the tool stage raised above the fixture, the V2 `context` hook shortened the
  model request to 2,978 B (93.19%) with a `request copy` marker and id that
  restored byte-identically. `SUTRA_ENABLED=0` left all 43,719 B unchanged and
  marker-free. `sutra install --client openchamber`, idempotence, config
  preservation (`opencode-mem@3.1.1` and a JSONC comment), `sutra detect
  --client openchamber`, `sutra doctor --client openchamber` and
  `sutra uninstall --client openchamber` were verified; the OpenChamber desktop
  UI was not driven, only the bundled OpenCode v2 server it launches.
- **Claude Code 2.1.330** — balanced 43,719 → 3,250 B, aggressive and beast →
  1,201 B; MCP `sutra_restore` restored 43,719 bytes identical to the original.
  `sutra install --client claude`, `sutra doctor --client claude` and
  `sutra uninstall --client claude` complete end to end; the installer places
  the server name before `-e` because 2.1.330 parses `-e` as variadic and
  rejects the older order with `Invalid environment variable format: sutra`.
  MCP tools are deferred behind `ToolSearch`.
- **Codex CLI 0.179.0** — Codex truncates the tool result to 10,108 B before
  the hook, so SUTRA only receives that text. Of the 10,108 B: balanced →
  3,294 B, aggressive and beast → 1,244 B; restore returned 10,108 bytes
  identical to the pre-hook payload. The clue line was already discarded by
  Codex before the hook. The hook requires trust: the vetted local hook was run
  with `--dangerously-bypass-hook-trust`, and the interactive `/hooks` review
  was not exercised.
- **DeepSeek Harness 0.2.2-rc.5** — balanced 43,719 → 3,251 B, aggressive and
  beast → 1,202 B; `SUTRA_ENABLED=0` left 43,719 B unchanged. At that commit
  `sutra doctor` reported `preset=missing`, which did not block headless
  trimming; current installs report `preset=profile-level` for that headless
  profile and pass `doctor` with `stage=saved` once the store and stats land
  under `$DSH_HOME/sutra`. The headless profile exposes no host MCP tool, so
  recovery was proven through the store and MCP server (43,719 bytes
  identical).
- **Hermes Agent 1.0.8** — balanced 43,719 → 3,383 model-facing bytes,
  aggressive and beast → 1,302 B; `SUTRA_MODE=off` → 18,931 B and
  `SUTRA_ENABLED=0` left the 44,462-byte tool-result envelope unchanged.
  `SUTRA_MODE` in `$HERMES_HOME/.env` took effect, while shell `SUTRA_MODE` was
  not forwarded to the long-lived gateway process; a stale gateway process
  cached a disabled state until it was restarted. Field restore of `/output`
  returned 43,718 bytes identical to the terminal output (which had no trailing
  newline); the repository E2E harness also passed (`ok: true`, 22,597 B, clue
  recovered through `tool_search` → `sutra_restore`).
- **OpenClaw 2026.12.4** — after the fix in `07f0685`, an isolated config and
  state directory with a loopback scripted provider and the real `exec` tool on
  the 43,719-byte log (43,718 B supplied to the middleware after the terminal
  trimmed the trailing newline): balanced → 3,250 model-facing bytes (92.57%
  saved), aggressive and beast → 1,202 bytes (97.25%). The result carried the
  marker and id, the line-350 clue was hidden, and the host-registered
  `sutra_restore` tool returned 781 B with `status: ok` and the clue visible; a
  wrong session is denied. Paged MCP restore returned 43,718 bytes with
  matching SHA-256. `SUTRA_ENABLED=0` and the plugin-disabled control both
  stayed at 31,965 B (the host's own ~32 KB cap, no marker). `plugins inspect
  --runtime` reported no diagnostics and `toolNames: ["sutra_restore"]`.
  The earlier run at `ac4f57e` had shown the plugin enabled but untrimmed: real
  2026.12.4 exposes tool results to `agentToolResultMiddleware` (an async
  pre-model transform) and persists transcript results through the synchronous
  `tool_result_persist` hook, while the legacy `after_tool_call` fired but its
  return value was not applied to the same-turn request. The plugin now
  registers `agentToolResultMiddleware` and ships the sibling
  `openclaw.plugin.json` manifest declaring `contracts.tools` and
  `contracts.agentToolResultMiddleware`, which is what lets `sutra_restore`
  register and the middleware attach.
- **OpenThunder 0.5.8** — its CLI and its own MCP server were exercised, but it
  is not an MCP client for external servers (its `mcp` commands only emit
  configuration for its own server), so SUTRA MCP cannot be attached to it in
  this version.

**Note (2026-12-22, after the runs above):** `SUTRA_MODE=off` and the persisted
`sutra mode off` are now a full disable identical to `SUTRA_ENABLED=0`: every
host seam returns the tool result unchanged with no marker, store write, stats
record or request edit, while `sutra restore`, `sutra stats`, `sutra doctor` and
`sutra mode` keep working and previously stored entries still restore. The
Hermes `SUTRA_MODE=off` → 18,931 B row in the 0.1.1 run above records the
earlier behavior, when off still ran base head/tail compression.

### Other recorded host evidence

- **Claude Code 2.1.268** — isolated config, real Bash tool and a local scripted
  Anthropic-compatible provider: a 70,888-byte persisted result reached the
  model-facing request as 18,645 bytes and restored through MCP; the hook probe
  compressed and restored 73,893 → 18,637 bytes. A live model turn was not
  completed in that record because the host's OAuth session had expired.
- **Codex CLI 0.166.0** — isolated `CODEX_HOME`, real Bash call and a local
  scripted Responses provider: 10,110 B → 4,837 B model-visible, marker present,
  omitted line restored through MCP; Codex logged `PostToolUse Stopped`. The
  one-time `/hooks` trust review is required before the hook runs.
- **OpenCode 1.19.5 / 1.19.6** — fixed tool stage with a scripted provider and
  real Bash tool: 48,436 B → 18,649 B model-facing with the clue restored. A
  1.19.6 run against a real model compressed 36,001 B → 18,671 B and 55,687 B →
  18,585 B tool results and the model answered the buried key. The README's
  live provider-token table reports one large-result task per host on
  `opencode-go/deepseek-v4.1-flash`; it is not a billing forecast. The V2
  request-stage hook is live-session verified (OpenChamber 2.11.1 bundled
  OpenCode 2.6.6, 43,719 B → 2,978 B model-facing, exact restore); the V1
  1.19.x request-stage hook remains plugin-contract tested.
- **OpenClaw** — 0.1.0 with a scripted provider and real Bash tool: 48,436 B →
  18,649 B model-facing with the clue restored through MCP. On 2026.11.6 the
  plugin loads and is enabled, but end-to-end trim was not proven there; the
  OpenClaw 2026.12.4 fix and run above supersede that note.
- **MCP** — protocol and reference-client tests cover tools/list, explicit
  `sutra_compress` and `sutra_restore`; MCP registration alone is not automatic
  interception.
- **Proxy** — unit and real-socket tests cover the request boundary; no live
  provider pair is recorded.
