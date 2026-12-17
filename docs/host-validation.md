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
| OpenCode | `opencode.py`, `opencode_plugin.js` | generated plugin: default `{ id, server(), setup(ctx) }` plus legacy named `Sutra`; `tool.execute.after` (compatible native binding first, then `sutra compress` subprocess), `experimental.chat.messages.transform` (`sutra shorten-results` with the shared request policy), and a `sutra_restore` tool |
| OpenClaw | `openclaw.py`, `openclaw_plugin.js` | generated CommonJS plugin: `before_tool_call` (`sutra pre-execute`), `after_tool_call` and `message_sending` (compatible native binding first, then `sutra compress` subprocess), and a `sutra_restore` tool |
| DeepSeek Harness | `dsh.py`, `dsh_host_index.js` | host bundle: `tools/pre-execute` (`python -m sutra pre-execute`), `tools/post-execute` (`python -m sutra process-result`, or optional native binding), and `mcpManager` registration for the recovery server |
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
4. Repeat with compression off (`SUTRA_MODE=off` or the host's own switch): the
   result must be untouched.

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
provider (Claude Code 2.1.268, Codex 0.166.0, OpenCode 1.19.5/1.19.6 and
OpenClaw 0.1.0) recorded in [integrations.md](integrations.md) and
[automatic-install.md](automatic-install.md). Each record covers only the host
and version named in it. Two hosts were also driven end to end on a live
installation rather than through a fake seam, using the same 43,719-byte,
700-line log as the tool result.

### DeepSeek Harness

* bundle: `~/.dsh/sutra-host/` (the `dsh.bundle.patch` entry in `package.json`),
  attached to the profile and composed inside its agent preset
* the host had already stored 120 entries in `~/.dsh/sutra/store/`; an entry it
  wrote itself restored through `sutra restore`
* driving the documented seam (`process-result` with the same payload):
  marker `su_ce183632f22f8432a5fb00d4c37dbbbd`, 18,628 bytes returned
* paging `sutra restore --id … --mode bytes --start N` reassembled 43,719 bytes,
  identical to the original

### Hermes

* `sutra install --client hermes` refreshed a stale copy; `sutra doctor` reports
  `copy=current automatic=yes status=pass`
* driving `tool_execution` as the middleware does: marker
  `su_0a89916dcf6bdc787f614efebfdf9158`, 18,628 bytes returned, first and last
  lines retained
* paging the restore against `~/.hermes/cache/sutra-store` recovered 43,719
  bytes, identical to the original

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
  `opencode-go/deepseek-v4.1-flash`; it is not a billing forecast. The
  request-stage hook is plugin-contract tested, not live-session verified.
- **OpenClaw** — 0.1.0 with a scripted provider and real Bash tool: 48,436 B →
  18,649 B model-facing with the clue restored through MCP. On 2026.11.6 the
  plugin loads and is enabled, but end-to-end trim is not yet proven; the
  post-call hook argument order and `(event, ctx)` shape are corrected and a
  local rerun remains the proof.
- **MCP** — protocol and reference-client tests cover tools/list, explicit
  `sutra_compress` and `sutra_restore`; MCP registration alone is not automatic
  interception.
- **Proxy** — unit and real-socket tests cover the request boundary; no live
  provider pair is recorded.
