# Automatic installation and the client audit

The authoritative per-client matrix and status definitions are in [integrations.md](../integrations/integrations.md). This page records what `sutra install` changes, how it rolls back, and the evidence for each host.

The target is one command, then normal agent work. The bootstrap installers
in `scripts/` install the package into `~/.sutra-venv` and then run
`sutra install` automatically:

```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.sh | bash
# Windows PowerShell
irm https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.ps1 | iex
```

Both support a dry run (`--dry-run` / `-DryRun`) and a package-only opt-out
(`--no-integrations` / `-NoIntegrations`, or `SUTRA_NO_INTEGRATIONS=1`). If no
supported host is detected or an adapter fails, the installer keeps the
package installed, warns, and prints the `sutra install` command to run later.

The individual CLI commands remain available:

```bash
sutra detect           # read-only: what is installed, and what it can support
sutra install          # detect and configure every safely supported client
sutra setup            # guided install: detect, configure every client, and verify
sutra doctor             # prove every client path, including host limits
```

`sutra setup` combines `sutra detect`, `sutra install`, and `sutra doctor`
into a single guided command. It recommends the default `balanced` optimization
mode, shows the current mode and how to change it (`sutra mode
aggressive|beast|off`), and accepts `--mode` to persist another choice after a
successful setup; without `--mode` it leaves the mode file unchanged. It is
non-interactive when stdin is not a TTY (so CI and scripts cannot hang), accepts
`--client/--all/--yes/--mode/--dry-run/--config/--json`, and writes nothing in
`--dry-run` mode.

`sutra install` never asks the user to edit JSON, register an MCP server by
hand, or launch a second process. `sutra uninstall` removes only what SUTRA
added. SUTRA backs up every host config, plugin, bundle or preset file it edits
itself; edits performed by a host's own CLI (for example `hermes plugins enable`
or `dsh plugin add`) remain the host's.

## What is shipped today

| Client | Automatic interception | Installer | Verified how |
|---|---|---|---|
| **Claude Code** | **Yes** — native `PostToolUse` hook replacing `updatedToolOutput` | **Yes** — user settings + user-scope MCP entry, then a doctor probe | Live Claude Code 2.1.268 with a scripted provider; real Bash tool execution; marker seen by the model; retained original restored through MCP |
| **Hermes Agent** | **Yes** — native `tool_execution` middleware | **Yes** — copies the plugin, runs `hermes plugins validate`, then `hermes plugins enable sutra` | Real gateway E2E on 0.22.5 (2026-10-31): 38,925 B → 22,597 B, marker present, clue hidden, deferred `tool_search` found `sutra_restore`, and the bridge restored `ok: true`; optional live test covers plugin validate/enable |
| **OpenCode** | **Yes** — generated plugin replaces `tool.execute.after` output (V1) or `execute.after` result (V2) | **Yes** — plugin + MCP recovery entry when a config exists | Live OpenCode 1.19.5/1.19.6 with a scripted provider; real Bash tool; 48,436 B → 18,649 B model-facing; clue restored through the plugin's `sutra_restore`. Live OpenCode v2 (2.6.6) via OpenChamber 2.11.1: 43,719 B → 3,251 B balanced / 1,202 B aggressive and beast, direct `sutra_restore` restored the clue, request stage 43,719 B → 2,978 B |
| **OpenChamber** | **Yes** — the bundled OpenCode v2 server loads the same generated plugin | **Yes** — `sutra install --client openchamber` (or `--client opencode`) writes the shared OpenCode plugin and MCP entry | Live OpenChamber 2.11.1 with its bundled OpenCode 2.6.6 server, isolated HOME/XDG, managed config and real shell tool: balanced 92.56% saved, aggressive and beast 97.25%, marker + id, direct `sutra_restore` recovered the clue, exact 43,719-byte restore, `SUTRA_ENABLED=0` unchanged |
| **OpenClaw** | **Yes** — generated plugin compresses tool results in `agentToolResultMiddleware` (async pre-model transform), with a synchronous `tool_result_persist` fallback, compresses outbound strings in `message_sending`, and blocks a recorded repeat in `before_tool_call`; the legacy `Sutra` factory keeps `tool.execute.after` | **Yes** — writes `<config>/plugins/sutra.js` and sibling `openclaw.plugin.json`, and names the plugin in the host config; no host needed to install | Isolated live OpenClaw 2026.12.4 run with a scripted provider and real `exec` tool on a 43,718 B result: balanced 3,250 B (92.57% saved), aggressive and beast 1,202 B (97.25%), marker + id, clue recovered through host `sutra_restore` (781 B); `SUTRA_ENABLED=0` and plugin-disabled controls stayed 31,965 B; paged MCP restore byte-identical. Earlier: OpenClaw 0.1.0, 48,436 B → 18,649 B, clue restored through MCP |
| **Codex CLI** | **Yes** — `PostToolUse` feedback replacement (`continue: false`) | **Yes** — writes `$CODEX_HOME/hooks.json` and registers MCP with `codex mcp add` | Codex 0.166.0 with a scripted Responses provider and a real Bash call: 10,110 B → 4,837 B model-visible, marker present, omitted middle line restored; Codex logged `hook: PostToolUse Stopped`; trust is a one-time `/hooks` review |
| **DeepSeek Harness** | **Yes** — host bundle on `tools/post-execute` replaces changed text blocks, with a `tools/pre-execute` deny and `mcpManager` recovery | **Yes** — copies `$DSH_HOME/sutra-host`, runs `dsh plugin --profile <profile> add`, and composes the bundle inside the profile's agent preset when the profile declares presets; headless/preset-free profiles use the profile-level bundle | Deterministic seam runs and a running session trim (53,890 B → 18,340 B with a restore id); `sutra doctor --client dsh` reads the seam's saved-bytes log |
| **Cursor** | **No** — `postToolUse` replaces MCP tool output only | Not auto-configured | Official hooks and MCP documentation read; no host run |
| **Windsurf / Cascade** | **No** — no documented output-replacement hook | Not auto-configured | Official MCP documentation read; no host run |

The rest of this page records the evidence behind those labels. A client is not
listed as automatic because its config file resembles another client's.

## Read-only detection

```bash
sutra detect
sutra detect --json
sutra detect --client opencode
```

Detection checks for an executable on `PATH` (with a bounded `--version` probe)
or a known configuration file. An empty directory with a familiar name is not
evidence, and a binary alone never upgrades a client's capability tier.
DeepSeek Harness is detected from its executable or its profile manifest
(`$DSH_HOME/profiles/<profile>/package.json`, or the copied bundle directory).

OpenClaw is also detected from its generated plugin. `sutra install --client
openclaw` is allowed before the host exists, so `<config>/plugins/sutra.js` is
concrete evidence of the config tree. A host config that names SUTRA is
evidence too; an unrelated `<config>/openclaw.json` that does not name SUTRA is
not reported as an installed SUTRA integration, although `sutra install
--client openclaw` can still configure that host. `<config>` is `SUTRA_OPENCLAW_CONFIG` when set,
otherwise the parent of `OPENCLAW_CONFIG_PATH` when the host names its own
config file, otherwise `~/.openclaw`; the config file is `OPENCLAW_CONFIG_PATH`
itself when set, otherwise `<config>/openclaw.json`.

OpenChamber shares OpenCode's global config tree, so its row is detected from
the `openchamber` executable, an OpenChamber app config directory (`~/.config/openchamber`
or `$XDG_CONFIG_HOME/openchamber`, overridable with `OPENCHAMBER_DATA_DIR` or
`OPENCHAMBER_CONFIG_DIR`) carrying OpenChamber files, or the installed
`<config>/opencode/plugins/sutra.js` plugin. `sutra detect --client openchamber`
reports the same row on its own; `sutra doctor --client openchamber` names the
OpenChamber evidence in its `host` check.

| Client | Tier when installed | Mechanism |
|---|---|---|
| Hermes Agent | `automatic` | native `tool_execution` middleware |
| Claude Code | `automatic` | `PostToolUse` replacement + MCP recovery |
| OpenCode | `automatic` | generated `tool.execute.after` (V1) / `execute.after` (V2) plugin + `sutra_restore` |
| OpenChamber | `automatic` | generated OpenCode plugin on OpenChamber's managed OpenCode v2 server + `sutra_restore` |
| OpenClaw | `automatic` | generated `agentToolResultMiddleware`/`tool_result_persist`/`message_sending` plugin + `sutra_restore` |
| Cursor | `mcp-only` | MCP server; built-in output cannot be replaced |
| Codex CLI | `automatic` when the SUTRA hook is installed, otherwise `mcp-only` | `PostToolUse` feedback replacement + MCP recovery |
| DeepSeek Harness | `automatic` | host bundle (`tools/pre-execute`, `tools/post-execute`) + MCP recovery |
| Windsurf / Cascade | `mcp-only` | MCP server; no documented replacement hook |

`detect` writes nothing: no backups, no config edits, no plugin installs. The
JSON envelope is `{"read_only": true, "clients": [...]}`; each row includes
`installed`, `tier`, `automatic`, `mechanism`, `executable`, `version`,
`version_error`, `config`, and the concrete `evidence` strings used. A version
probe that times out leaves the executable as evidence and reports the timeout.

## Hermes Agent

`sutra install --client hermes` copies the native plugin from the installed
Python package into `$HERMES_HOME/plugins/sutra` (or `~/.hermes/plugins/sutra`),
including the required native extension packages under `rust/` because Hermes
loads plugins in its own isolated interpreter, writes a generated marker, runs
`hermes plugins validate <dir>`, and then `hermes plugins enable sutra`. An existing SUTRA plugin is backed up by
renaming it; a foreign plugin or symlink is refused. The installer restores the
old directory if validation or enablement fails. Restart the gateway so the
middleware is loaded. `sutra uninstall --client hermes` disables and removes only
the generated directory. The plugin's real-gateway E2E harness remains
`scripts/e2e/run.sh`.

## Claude Code

### What the installer changes

`claude_code.py` writes the user settings file and registers the MCP server with
Claude Code's own CLI:

- user settings: `$CLAUDE_CONFIG_DIR/settings.json`, or `~/.claude/settings.json`
  when the variable is unset;
- one `PostToolUse` group containing
  `{type: "command", command: "<python>", args: ["-m", "sutra.hook"], timeout: 60}`;
- one `SessionStart` group with the same handler; it returns the bounded
  `SUTRA cost policy` text as `hookSpecificOutput.additionalContext` while
  SUTRA is active and stays silent when SUTRA is off;
- MCP: `claude mcp add --scope user --transport stdio sutra -e SUTRA_RESTORE_UNSCOPED=1 -- <python> -m sutra.mcp`.
  The server name comes before `-e`: Claude Code 2.1.330 parses `-e` as a
  variadic option and rejects a name placed after it with
  `Invalid environment variable format: sutra`.

Existing hooks, other settings, and other MCP servers are preserved. The
settings write is atomic, uses a timestamped `.bak-*` backup, and a second
install is a no-op. A different existing `sutra` MCP entry is refused rather
than overwritten; `sutra uninstall --client claude` is the documented repair.

The installer does not claim success from a written file alone: after both edits
it asks Claude Code for the MCP status, then runs the same probe as
`sutra doctor`. Diagnosis is read-only: `sutra status` and `sutra doctor` read
the user-scope entry from `.claude.json` and never run `claude mcp get` (which
creates the file when absent). The doctor starts the configured MCP command and
restores the probe id through it, so a configured but unusable server is a
failure, not a green label.

### The host limit that matters

Claude Code's `bashOutputMaxChars` defaults to **30,000 characters** ("how many
characters of a successful Bash or PowerShell command's output Claude receives
inline"). Larger output is persisted by Claude Code; the hook receives a
30,000-character preview plus:

```json
{
  "persistedOutputPath": "/…/<session>/tool-results/<id>.txt",
  "persistedOutputSize": 70888
}
```

Compressing that preview would store a truncated "original" and hand the model
an id that cannot restore what the tool printed. The hook therefore:

1. accepts `persistedOutputPath` only for `Bash`/`PowerShell`;
2. requires an absolute `.txt` file directly under a `tool-results` directory,
   inside the session tree named by `transcript_path`;
3. refuses symlinks (`lstat` + `O_NOFOLLOW`), requires the declared size to match
   the file, caps the read at 64 MiB, and decodes UTF-8 strictly;
4. if any check fails, returns `{}` and leaves the tool result untouched — never
   a compressed preview.

When the checks pass, the full file replaces `stdout`, the persisted metadata is
removed, and the normal SUTRA seam compresses it. The model receives one inline
compressed result with a recovery id for the complete original.

This is a real host constraint, not a SUTRA preference. Claude Code versions that
persist output differently, or a tool that does not set these fields, fall back
to the old behaviour: only the text the hook actually received is eligible.

### Live-host evidence (2026-10-29, reproduced 2026-10-30)

Environment: Claude Code **2.1.268** on Linux, an isolated `HOME` and
`CLAUDE_CONFIG_DIR`, and a scripted Anthropic-compatible endpoint that one
Bash tool call. The run used the scripted provider.

1. `sutra install --client claude` wrote the hook and MCP entry; Claude Code
   reported `✔ Connected`.
2. The scripted turn ran a Bash command that emitted **70,888 bytes** and buried
   a `CLUE` token in the middle.
3. Claude Code persisted the full result and gave the hook a 29,999-character
   preview plus the path. The hook read the file, compressed the full text, and
   returned **18,645 bytes** (18,641 characters) in the model-facing result.
4. The next model request contained the marker and the id, with **no**
   `<persisted-output>` pointer and no clue (the clue was in the omitted middle).
5. `sutra_restore(id=…, mode="search", query=…)` returned `status: ok` and the
   original clue through the MCP server.
6. `sutra doctor` passed with the same synthetic persisted-output shape.

This is host-level proof: a real Claude Code process executed a real tool and
the model-facing request was inspected. It is not a live-model task-success or
billing measurement.

### Limitations

- The hook uses `python -m sutra.hook`; the interpreter that installed SUTRA must
  still exist. `sutra uninstall` uses the same command to find its entry.
- The `args` form of a hook handler is verified on 2.1.268 and 2.1.330.
  Older releases may use a different handler schema; the installer does
  not edit project-scope settings, and no claim is made for unexercised versions.
- Windows CI covers the core, CLI, wheel and OpenCode adapter; this live Claude
  probe remains Linux-only. `O_NOFOLLOW` is omitted where the platform lacks it,
  and Windows access is governed by ACLs rather than POSIX mode bits.
- MCP must be connected for `sutra_restore` to work. If the MCP registration
  fails or the server cannot connect, install returns a non-zero status and
  rolls back both the MCP entry it added and the hook; it does not leave a
  marker with no recovery path as a "success".
- The doctor probe uses a temporary store and synthetic text. It proves the
  installed command and the recovery seam; it does not prove a model will choose
  to restore.

## The other clients

### OpenCode

`sutra install --client opencode` writes one generated plugin to
`~/.config/opencode/plugins/sutra.js` (or `$XDG_CONFIG_HOME/opencode/plugins/`).
OpenCode loads that directory automatically, so the installer does not add a
`plugin` array entry; the A/B host adapter treats the auto-discovered file as
the on arm and, for the off arm, parks it at `<config dir>/sutra.js.disabled`
beside the config so it is not discovered, restoring it for the on arm. A
legacy `"plugin": ["file://.../plugins/sutra.js"]` entry is not a valid local
plugin shape in current OpenCode: it logs `configured plugin path must be a
directory` and skips the entry while directory auto-discovery loads the same
file. `sutra install --client opencode` and the A/B arm switch remove that
legacy entry while keeping other plugin entries, comments and formatting, and
`sutra doctor` reports `config=fail` with the repair command until it is
removed. The plugin runs the installed
Python core as a short-lived subprocess for each string tool result above the
threshold and mutates `output.output` in place. Its request-stage hook sends
older tool results with message order and roles to `sutra shorten-results`
(spoken text is included only when `SUTRA_OPENCODE_SPOKEN_TEXT=1`), which applies the same keep-last, byte-floor, savings-floor,
citation and duplicate policy as Hermes. The module exports a default definition
with `id`, `server()` and `setup(ctx)`, plus the legacy named `Sutra` factory;
helper functions stay internal so both the OpenCode 1.19.x loader and the V2
loader accept the file. In V2, `setup(ctx)` registers `sutra_restore` with
`options: { codemode: false }` so the recovery tool is directly callable rather
than hidden behind Code Mode, and its `execute.after` and `context` hooks accept
the V2 result and AI-message shapes (`result.output`, `result.content[]` text
blocks, `{type: "tool-result", result: {type: "text"|"content", value}}`). It
does not run a daemon, open a port, or hold a token. The interpreter and a
dedicated `~/.sutra` store home are baked into the generated file. If OpenCode's
config already exists, the installer also adds the `sutra` MCP recovery entry;
if it does not, the automatic plugin is still installed and the MCP entry is
skipped (the plugin has its own `sutra_restore` tool). Only the SUTRA `mcp`
entry is edited: comments, formatting, trailing commas and existing keys such
as `plugins` (`opencode-mem@3.1.1`) survive, with a timestamped backup beside
the config.

An explicit `--config` path must exist and be a readable file, and a malformed
JSONC config is refused before any plugin is written; a config write failure
rolls the plugin back. Restart OpenCode after installation. The plugin is global for that config tree
and loads on the next start. `SUTRA_MAX_BYTES` overrides the 24,576-byte tool
threshold; the request stage is governed by the mode policy and the
`SUTRA_PROMPT_*` settings, and `SUTRA_PROMPT_MAX_BYTES` is only an optional
plugin-side pre-filter (unset by default). `SUTRA_OPENCODE_HOME` overrides the
store home. A second install is a
no-op; a changed interpreter rewrites the plugin with a timestamped backup, and
an existing file without SUTRA's generated marker is refused, not overwritten.

Real-host evidence (2026-10-31, OpenCode 1.19.5): an isolated config loaded the
generated plugin; a real Bash tool produced 48,436 bytes with a buried clue at
line 750; the model-facing request contained 18,649 bytes with the marker and no
clue; the model called `sutra_restore` with a malformed id (`error`), an unknown
id (`not_found`), and the marker's id (`ok`), which returned the exact buried
lines. The session completed normally. The adapter's Node tests use the real
Python CLI and cover install, idempotence, backup, foreign-file refusal,
uninstall, and recovery; OpenCode itself is not run in CI.

Limitations: the tool stage is tested on OpenCode 1.19.5 and 1.19.6 and on
OpenCode v2 2.6.6 through OpenChamber 2.11.1; the V1 request hook remains
plugin-contract tested, while the V2 request hook was driven in a live session
(the 2.6.6 run below). The module contract is checked against both loader
shapes and the installed `opencode` binary loads the generated plugin. A plugin
process failure is fail-open (the original result reaches the model), so no
compression is guaranteed if the interpreter disappears; the 2.5 s native
timeout and the subprocess timeout bound each oversized result. Windows CI
exercises install and the CLI contract, not a live OpenCode model session.

### OpenChamber

OpenChamber 2.11.1 runs a bundled OpenCode v2 server (2.6.6) against the same
global config tree, `~/.config/opencode`, and injects its own managed plugins
with `OPENCODE_CONFIG`. The global `<config>/plugins/sutra.js` file is discovered
by that server automatically, so the existing OpenCode installer already reaches
it. `sutra install --client openchamber` is a first-class alias for the same
adapter and writes the same plugin and MCP entry; `sutra uninstall --client
openchamber` removes them. `sutra detect` has an `openchamber` row (executable,
OpenChamber config directory, or the installed plugin), and
`sutra doctor --client openchamber` reports the OpenChamber host evidence.

Real-host evidence (2026-12-22, OpenChamber 2.11.1 bundled OpenCode 2.6.6): an
isolated HOME/XDG tree loaded the generated plugin from
`<config>/opencode/plugins/sutra.js` through the bundled server launched with
`ELECTRON_RUN_AS_NODE=1` and the OpenChamber managed config
(`OPENCODE_CLIENT=openchamber`, `OPENCODE_CONFIG=<instance>/opencode.managed.json`).
A scripted loopback provider issued a real `shell` tool call on a 43,719-byte,
700-line log fixture with a buried clue. The model-facing request carried 3,251
bytes in balanced (92.56% saved) and 1,202 bytes in aggressive and beast (97.25%
saved), with the marker and id and no clue; `sutra_restore` appeared directly in
the tool list, returned `status: ok` and the clue in 781 bytes, and restoring the
id returned all 43,719 bytes with a matching SHA-256. With `SUTRA_MAX_BYTES`
raised above the fixture so only the V2 `context` hook acted, the tool result
was shortened in the provider request to 2,978 bytes (93.19% saved) with a
`request copy` marker and id, also restorable byte-identically.
`SUTRA_ENABLED=0` left the model-facing result at 43,719 bytes with no marker
and the clue visible. `sutra doctor --client openchamber` passed its plugin,
host, interpreter, CLI, protected-output, loader and V1/V2 hook checks;
`sutra detect --client openchamber` reported `automatic`. Install, idempotence
and uninstall were verified on a JSONC config that kept its comment and its
existing `opencode-mem@3.1.1` entry. The OpenChamber desktop UI itself was not
driven; the managed OpenCode v2 server it launches is the process under test.

### OpenClaw

`sutra install --client openclaw` generates
`<config>/plugins/sutra.js` and its sibling `<config>/openclaw.plugin.json`
manifest. OpenClaw 2026.12.x reads static contracts from the manifest, not from
the JavaScript entry: it declares `id: "sutra"`, `contracts.tools:
["sutra_restore"]`, `contracts.agentToolResultMiddleware: ["openclaw"]`,
`contracts.conversationAccess: ["read"]` and
direct-catalog `toolMetadata` profiles (`coding`, `messaging`, `full`). Without
it the host rejects the tool registration and cannot attach the tool-result
middleware or run the prompt hook. The installer also writes
`plugins.load.paths`, `plugins.allow: ["sutra"]` and
`plugins.entries.sutra.hooks.allowConversationAccess: true`, because OpenClaw
2026.12.4 requires the explicit conversation-access permission for a
non-bundled plugin's `before_prompt_build` hook. An existing manifest that is not valid JSON or whose `id` is not
`sutra` is refused and left untouched; a reinstall updates only a SUTRA-owned
manifest. The config directory defaults to `~/.openclaw`, can be redirected
with `SUTRA_OPENCLAW_CONFIG`, and otherwise follows the parent of
`OPENCLAW_CONFIG_PATH`. That variable names the config file the host reads
whenever it is set, even when the directory came from `SUTRA_OPENCLAW_CONFIG`,
because only the host knows which file it opens; the entry therefore lands where
OpenClaw will look for it. That config file is a
JSON document SUTRA edits structurally, so the entry is added by rewriting it as
JSON with two-space indentation: the values and key order survive, hand-written
whitespace and comments do not, and the file keeps its own permission bits. The
text the rewrite replaced is kept beside it as
`openclaw.json.<digest>.sutra-bak`, and the install prints that path, because a
whole-file rewrite is the only way to add one entry and the file belongs to the
host. The name carries a digest of the text it holds, so each distinct text is
kept exactly once: a later rewrite after the host has edited its config adds a
second copy instead of burying the first. `OPENCLAW_CONFIG_PATH` decides the file
whether or not a directory is named, because only the host knows which file it
opens: `SUTRA_OPENCLAW_CONFIG` moves where the plugin goes, and the entry still
lands in the file the host reads. `doctor` resolves the same layout from the
same environment variables; its `config` check names the file it looked at when
the entry is missing.
Its `entry` check requires the SUTRA marker and then runs the plugin's
`register()` against a recording context, so a plugin that loads but throws
while wiring itself up is reported before the host starts. An
install refuses to start when that file exists but cannot be read or cannot take
the entry, rather than writing and rolling back, and it stops before the rewrite
when that copy cannot be made. The rewrite replaces the file only while it still
holds the text the install read, compared immediately before the rename, so the
window in which another writer could lose its change is one system call wide;
when another process edits the file in between, the install reports that and
leaves the newer text alone. A config that does not exist yet is created
exclusively: if another process creates it during the install, SUTRA reports
that and leaves the file alone instead of overwriting it, and treats it as done
when that file already names the plugin. A plugin file this run wrote stays in
place when the config write fails, because the two writes are separate and a
re-run will register it: a plugin whose text is already current is only
reported as "nothing to do" when the config names it and the manifest declares
the contracts. No host process is needed to write the plugin, so it can be
installed before OpenClaw and is picked up when OpenClaw starts. The generated
file embeds the configuring interpreter and the dedicated store home; a
reinstall updates only a SUTRA-generated file and leaves a backup, while a
foreign `sutra.js` is refused. `sutra uninstall --client openclaw` removes the
generated `sutra.js`, its SUTRA-owned `openclaw.plugin.json` manifest, the load
path and the `plugins.entries.sutra` conversation-access entry from the host
config; it leaves a foreign manifest and `plugins.allow` alone, because the id
is a permission rather than a loader and a second tree may rely on it. The
`doctor` `config` check reports the missing permission instead of passing an
install whose prompt hook cannot run.

The generated plugin registers these hooks and the recovery tool:

- `agentToolResultMiddleware`: OpenClaw's async pre-model transform, run before
  the host bounds a tool result for the model, so the full output is retained
  and the model receives the compressed text. It requires the
  `openclaw.plugin.json` middleware contract.
- `before_prompt_build`: while SUTRA is active, returns
  `{appendSystemContext: "<SUTRA cost policy>"}` unless the prompt already
  carries the policy marker; the installed `openclaw.plugin.json` declares
  `contracts.conversationAccess: ["read"]` for it.
- `tool_result_persist`: the synchronous fallback for hosts without the
  middleware contract, using the compiled N-API binding or `spawnSync` because
  the host ignores promises from this hook.
- `before_tool_call`: asks `sutra pre-execute` and blocks only an exact
  recorded read repeat; every other answer or error lets the call run.
- `message_sending`: compresses large outbound message content and returns
  `{content}` when it shrank.
- `after_tool_call`: observation-only in OpenClaw 2026.12.4 and limited to a
  truncated preview; the plugin uses it to record call arguments for the
  pre-call seam and keeps the legacy in-place rewrite for older hosts.
- `sutra_restore`: a directly callable factory tool (`catalogMode:
  "direct-only"`) with a `parameters` schema and the host's
  `execute(toolCallId, params, signal, onUpdate)` signature, backed by
  `sutra restore --id … --session-id …`; the session comes from the host tool
  context, never from model arguments.

`test_openclaw_adapter.py` covers replacement, recovery through the real MCP
server, pass-through, idempotence, fail-open, uninstall, the middleware and
synchronous persist hooks, and manifest install, foreign-manifest refusal and
removal; `test_openclaw_doctor.py` covers the live Node probe, the manifest
check and verdicts. Tested on OpenClaw 2026.12.4 (isolated scripted-provider
run with the real `exec` tool: 43,718 B → 3,250 B balanced, 1,202 B aggressive
and beast; host `sutra_restore` and paged MCP restore verified) and earlier on
OpenClaw 0.1.0 (48,436 B → 18,649 B); Windows is not covered by the live-host
run.

### Codex CLI

Codex 0.166.0 supports lifecycle hooks. The installer writes a user-level
`PostToolUse` handler to `$CODEX_HOME/hooks.json` (or the `CODEX_HOME` it finds)
and keeps the MCP entry for recovery:

- the `PostToolUse` handler runs `<python> <site-packages>/sutra/scripts/sutra-codex-hook.py`
  for `Bash|exec_command`, with a 30-second timeout;
- the hook extracts the string `tool_response`, runs the shared SUTRA seam, and
  returns `{"continue": false, "stopReason": "<compressed text + marker>"}`;
- a `SessionStart` handler with the same command returns the bounded
  `SUTRA cost policy` text as `hookSpecificOutput.additionalContext` while SUTRA
  is active and stays silent when SUTRA is off;
- Codex replaces the model-visible tool result with that text, records the hook
  run as `Stopped` (not `Blocked`), and continues the turn. The original result
  is not re-sent;
- `codex mcp add sutra -- <python> -m sutra.mcp` supplies `sutra_restore`. The
  hook and MCP server share `SUTRA_STORE_DIR` / `HERMES_HOME`.

Codex rejects `updatedMCPToolOutput` as unsupported, so the feedback contract is
the only supported replacement path; it is not a transparent field rewrite, and
the host records an intervention. **Trust is a one-time Codex decision**: user
hooks are skipped until reviewed. The installer prints `/hooks`; it does not
edit Codex's trust ledger, which would bypass that review. `sutra doctor`
reports `limited` until the trusted hash is recorded and `ok` afterwards.

Large-output limit: Codex truncates very large tool output before the hook runs
(the observed shape begins with `Warning: truncated output` and is about 10 KB).
The adapter therefore uses 8,192-byte eligibility with 3,072/1,536-byte head and
tail budgets. The marker restores exactly the text Codex supplied; output Codex
already discarded cannot be recovered.

Live evidence (2026-11-01): Codex CLI 0.166.0, isolated `CODEX_HOME`, a scripted Responses provider and a real Bash `seq 1 20000` call. The next model
request carried **4,837 bytes** with the marker and id instead of the 10,110-byte
host-truncated result (no middle `10000` line); Codex logged `hook: PostToolUse
Stopped`; `sutra restore --id <id> --mode lines --start 1000 --end 1002` returned
`status: ok` and the omitted line. The run used the scripted provider.

Installation edits are idempotent, preserve other hooks and settings, write a
timestamped backup, refuse malformed JSON, and support `--dry-run`. Uninstall
removes only the SUTRA handler and MCP entry, and preserves unrelated hooks.

### DeepSeek Harness

`sutra install --client dsh` copies the host bundle to `$DSH_HOME/sutra-host`
and attaches it to the selected profile (`DSH_PROFILE`, default `desktop`) with
`dsh plugin --profile <profile> add`. The profile's shape decides the rest:

- Profiles that declare agent presets (`cordis.yml`/`cordis.patch.yml` preset
  entries, or a preset-declaring bundle such as `@deepseek-ai/dsh-web-app`)
  need the bundle composed inside a preset. The installer inserts it into the
  first preset block in `cordis.patch.yml`; if no block is editable, it warns
  that the preset was not wired. `sutra doctor --client dsh` reports
  `preset=missing` and fails while that preset entry is absent.
- Headless and preset-free profiles (`--from-default-profile headless`, `acp`,
  `sdk`) have no agent presets, so the profile-level bundle is active. Install
  reports profile-level wiring instead of warning, and `sutra doctor --client
  dsh` reports `preset=profile-level` and treats the wiring as complete.

The bundle keeps its recovery store and `stats.jsonl` under `$DSH_HOME/sutra`
(`~/.dsh/sutra` when `DSH_HOME` is unset), the same location `sutra doctor`
reads, including custom `DSH_HOME` paths. `SUTRA_STATS_FILE` can point `sutra
stats` at the same log. While SUTRA is active the bundle registers a
`sutra:cost-policy` system-prompt section carrying the same bounded policy text
as every other host. `sutra uninstall --client dsh` removes the bundle, the
profile dependency and any preset entry without requiring the `dsh` binary.

### Cursor

- Global MCP config is `~/.cursor/mcp.json`; project config is
  `.cursor/mcp.json`; the `mcpServers` entry uses `type: "stdio"`, `command`,
  `args`, and optional `env`.
- `postToolUse` fires for all tools, but the only output-replacement field is
  `updated_mcp_tool_output`, and it applies to MCP tools only. Built-in Shell,
  Read, Write, and other tool output cannot be replaced. That is not enough for
  SUTRA's generic interception, so Cursor is MCP-only and not auto-configured.

### Windsurf / Cascade

The legacy Cascade agent reads `mcp_config.json` under
`~/.config/devin/mcp_config.json` on macOS/Linux (`%APPDATA%\devin\mcp_config.json`
on Windows), with a top-level `mcpServers` object. The current documentation is
published under the Devin Desktop name, which is a moving target; the file has no
documented post-tool output hook. It remains a manual MCP client and is not
auto-configured.

## Why MCP registration is not called automatic

MCP is a tool protocol, not an interception layer. Registering `sutra` gives the
model two tools; it does not make another server's results pass through SUTRA.
Only a host hook that replaces the result before the model reads it is automatic.
Hermes, Claude Code, OpenCode/OpenChamber, OpenClaw, Codex and DeepSeek Harness
each have such a path; the installer configures all of them (OpenChamber shares
the OpenCode adapter), and Codex's hook additionally needs the one-time `/hooks`
trust review before Codex will run it.

## Diagnostic

```bash
sutra doctor                         # all automatic clients, including not-installed rows
sutra doctor --client opencode       # focus on one integration
sutra doctor --client openchamber    # OpenChamber host + OpenCode v2 plugin checks
sutra doctor --client codex          # hook probe, trust state and MCP
sutra doctor --json                  # machine-readable list of reports
```

`doctor` does not accept a configuration file as proof. For Claude Code it
checks the hook is present in the exact settings file, reads the MCP entry from
`.claude.json` without invoking the Claude CLI, runs the configured hook command
on a synthetic persisted-output event, then starts the configured MCP server and
restores the marker's id through it. Status and doctor create no files and make
no backups in the user's config.

For OpenCode it checks the generated plugin at the global path, parses the
interpreter baked into it, confirms that interpreter can import `sutra.cli`,
and runs the same CLI path the plugin uses against a temporary store. That probe
must replace an oversized synthetic result with a marker plus id, restore the
buried clue through the shared core, and leave a diff byte-identical. When Node
is available it additionally loads the installed plugin file, requires the
legacy/V2 export shape (`id` with `server()`/`setup(ctx)`, one function plugin
export, no helper function exports), checks the `tool.execute.after` contract
and the V2 `execute.after` result (content-block and output-string) and
`context` message shapes with a directly callable `sutra_restore`
(`options.codemode: false`), compresses and restores through the plugin's own
`sutra_restore`, and repeats the protected-diff check. A missing Node is
reported as `skip`, not as a pass and not as a failure. For
`--client openchamber`, the host check reports the openchamber executable or
OpenChamber config evidence instead of the `opencode` CLI.

For DeepSeek Harness it checks the copied bundle, the profile dependency, the
`dsh` binary, the seam's `$DSH_HOME/sutra/stats.jsonl` and the profile's wiring:
`preset=wired` for a preset entry in `cordis.patch.yml`, `preset=profile-level`
for a headless/preset-free profile with the bundle attached, and
`preset=missing` when a profile that declares agent presets has no preset entry
composing the bundle. A wired bundle that has not yet trimmed a result is
reported as `partial` rather than `pass`; once a trim is logged the headless
profile passes with `stage=saved`.

Every check is reported as `pass`, `fail`, or `skip` with a reason. Codex is
reported as `limited` with `automatic=no` when its MCP entry is valid; absent
clients are reported as `not-installed` instead of being silently skipped.
Exit status is non-zero only for a real failure; a skipped optional hook check
yields `partial` with exit `0`, and a host limitation does not masquerade as a
successful automatic integration. Temporary stores are used, so doctor never
reads or writes the user's recovery entries. `sutra status` remains the short,
configuration-oriented view; `sutra doctor` is the executed proof.
