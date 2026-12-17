<p align="center">
  <img src="public/logo/sutra-logo.png" alt="SUTRA logo — the winged stone guard on a navy field." width="200">
</p>

<h1 align="center">SUTRA</h1>

<p align="center"><strong>Less output. More signal.</strong></p>

<p align="center">
  <a href="https://pypi.org/project/sutra-agent/"><img src="https://img.shields.io/pypi/v/sutra-agent.svg" alt="PyPI version"></a>
  <a href="https://pypi.org/project/sutra-agent/"><img src="https://img.shields.io/pypi/pyversions/sutra-agent.svg" alt="Python versions"></a>
  <a href="https://github.com/g0GobliN/sutra/actions/workflows/ci.yml"><img src="https://github.com/g0GobliN/sutra/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/g0GobliN/sutra" alt="MIT license"></a>
</p>

<p align="center"><strong>Keep the thread. The model reads signal.</strong></p>

<p>Coding agents drown in tool output and repeated prompt context. SUTRA is a deterministic, mode-controlled cost optimizer: it compresses tool results, trims older recoverable results, compacts verbose instructions, tool descriptions, older assistant history and memory, and can add cost-gated terse-output and minimal-code guidance — no second model in the loop, with recoverable originals one <code>sutra_restore</code> call away.</p>

<p>Patches stay exact, protected spans survive, failures fall open, and one engine serves Hermes, OpenCode, DeepSeek Harness, Claude Code, Codex CLI, OpenClaw and any MCP client.</p>

<table align="center">
<tr>
<td width="25%"><h3>97.1% smaller</h3>3,000-frame traceback<br><sub>359.4 kB → 10.3 kB; deterministic offline fixture</sub></td>
<td width="25%"><h3>55.2% fewer tokens</h3>across 8 tool-output fixtures<br><sub>585,977 → 262,517 <code>o200k_base</code> tokens</sub></td>
<td width="25%"><h3>16.6–29.4% fewer prompt tokens</h3>live on <code>opencode-go/deepseek-v4.1-flash</code><br><sub>OpenCode · Hermes · DeepSeek Harness · one 38 KB log task</sub></td>
<td width="25%"><h3>8/8 clues recoverable</h3>patches unchanged · JSON shape preserved<br><sub>0 patch bytes changed</sub></td>
</tr>
</table>

<p><sub>Offline fixture numbers are deterministic and documented in <a href="docs/benchmark.md">docs/benchmark.md</a>. Live numbers are one large-result task per host, provider-reported prompt tokens, not a billing forecast. See <a href="#results">Results</a>.</sub></p>

## Install

<p><strong>Linux / macOS one-liner</strong> — isolated virtual environment and automatic wiring:</p>

```bash
curl -fsSL https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.sh | bash
```

<p>One command finds your agents, wires the supported ones and verifies the install. Restart your agent. Run <code>sutra-tui</code> to see what it saves.</p>

<p><strong>Windows PowerShell</strong> — same isolated virtual environment and automatic wiring:</p>

```powershell
irm https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.ps1 | iex
```

<p><strong>From PyPI</strong> — install into your current environment, then detect, wire and verify supported hosts (requires Python 3.11+):</p>

```bash
pip install sutra-agent
sutra setup
```

## Why SUTRA hits

<div align="center">

| Lever | What it does |
|---|---|
| **Shrink the read** | Oversized logs, tracebacks, test and build output and JSON envelopes shrink: measured up to 97.1% smaller offline, 51.6–51.8% fewer tool bytes on one 38 KB log task per host. |
| **Keep the evidence** | The marker quotes the recovery id; `sutra_restore` serves bytes, lines, search or full content; 8/8 planted clues stay visible or recoverable. |
| **Protect exactness** | Patches and diffs are never rewritten; structured JSON keeps its shape; protected spans are validated; failures fall open; 0 patch bytes and the JSON-array fixture stay unchanged. |
| **Kill repeats** | Exact repeated output becomes a reference only when the stored copy is verified fresh and byte-identical. |
| **Pick your effort** | `off`, `balanced` (default), `aggressive` or `beast`; no prompt guesswork. |
| **Optimize the whole request** | Hybrid controller combines tool-result recovery with prose/instruction, tool-description, assistant-history and memory compaction under weighted cost and cache guards. |
| **One engine, six hosts** | Shared core and mode policy; no per-host compression logic. |

</div>

<p><strong>No compression API calls. No extra model. No key. Local-first rules and a local recovery store.</strong></p>

## Results

### Live provider-token check

<p>Live on <code>opencode-go/deepseek-v4.1-flash</code>; one large-result task per host (38 KB log), provider-reported prompt tokens:</p>

<div align="center">

| Host / path | Prompt tokens off → on | Saved | Tool bytes off → on | Byte saving |
|---|---:|---:|---:|---:|
| OpenCode (Python core) | 28,479 → 23,702 | 4,777 (−16.8%) | 38,410 → 18,519 | 51.8% |
| OpenCode (Rust native) | 28,479 → 23,755 | 4,724 (−16.6%) | 38,410 → 18,519 | 51.8% |
| Hermes | 19,157 → 13,534 | 5,623 (−29.4%) | 38,804 → 18,770 | 51.6% |
| DeepSeek Harness | 36,721 → 30,146 | 6,575 (−17.9%) | 38,410 → 18,519 | 51.8% |

</div>

<p><sub>Single large-result task per host, provider-reported prompt tokens, not a billing forecast. Small outputs and structured JSON with many small fields may see 0%; overhead can cost a little on small results.</sub></p>

### Offline combined-stack benchmark

<p>Request-wide hybrid optimizer on one synthetic provider request (102,541 B; verbose instructions, nested tool schema descriptions, older assistant history including short and medium replies, multiple older tool results, memory, protected task), deterministic offline, <code>o200k_base</code> tokens — not a live billing claim:</p>

| Mode | Bytes before -> after | `o200k_base` tokens before -> after | Token cut | Applied layers |
|---|---:|---:|---:|---|
| off | 102,541 -> 102,541 | 21,798 -> 21,798 | 0.0% | none |
| balanced | 102,541 -> 39,695 | 21,798 -> 9,422 | 56.8% | assistant_history, instructions, memory, tool_catalog, tool_history |
| aggressive | 102,541 -> 36,717 | 21,798 -> 8,768 | 59.8% | + smaller previews |
| beast | 102,541 -> 35,155 | 21,798 -> 8,447 | 61.2% | + smaller previews |

<p><sub>Reproduce with <code>python bench/hybrid_stack.py --json</code>. User task, tool schema structure and fenced code stayed intact; all 17 marker recoveries were exact. An offline aggregate replay over 8 local Hermes sessions (281,687 <code>o200k_base</code> tokens) recorded tool results as 67.7% of tokens; session bodies, system prompts and tool catalogs were not stored, and this is a tokenizer measurement, not provider billing or live task evidence. Live task correctness and billing remain unmeasured; see <a href="docs/research/hybrid-cost-optimizer.md">research paper</a> and <a href="docs/hybrid-optimizer-design.md">design</a>.</sub></p>

### Offline deterministic benchmark

<p>Eight tool-output fixtures, deterministic offline run from <a href="docs/benchmark.md">docs/benchmark.md</a>:</p>

| Fixture | Rule | Before | After | Saved |
|---|---|---:|---:|---:|
| 3,000-frame traceback | `traceback` | 359.4 kB | 10.3 kB | 97.1% |
| 8,000-line build log | `head-tail` | 334.9 kB | 18.6 kB | 94.5% |
| test run, 2,000 cases | `head-tail` | 99.8 kB | 18.6 kB | 81.4% |
| JSON tool envelope | `json-fields` | 85.9 kB | 19.2 kB | 77.7% |
| 12,000-line command output | `head-tail` | 60.9 kB | 18.6 kB | 69.5% |
| 900-row SQL result | `head-tail` | 46.6 kB | 18.5 kB | 60.2% |
| 432 kB patch | `diff-kept` | 432.1 kB | 432.1 kB | 0.0% |
| 8,000-item JSON array | `json-kept` | 206.9 kB | 206.9 kB | 0.0% |
| **Total** | | **1,626,501 B** | **742,727 B** | **54.3%** |

- `o200k_base` tokenizer count: **585,977 → 262,517 (−55.2%)**
- Planted clues visible or recovered: **8/8**
- The patch and JSON-array zeros are intentional protection results, not failed compression. Offline deterministic fixture measurements are not live-agent or provider-billing measurements.

## Quick start

Requires Python 3.11 or newer.

The installers create `~/.sutra-venv` and run `sutra install` automatically. They verify the CLI and wire every detected supported agent host. If no supported host is detected yet, the package still installs and the installer prints the command to run once a host is available. Pass `--no-integrations` on Linux/macOS (`-NoIntegrations` on Windows, or `SUTRA_NO_INTEGRATIONS=1`) to install the package only.

Or run the individual steps by hand:

```bash
python -m pip install sutra-agent

# Choose the optimization effort (balanced is the default)
sutra mode balanced

# Find supported clients; this command is read-only
sutra detect

# Preview the integration changes, then install
sutra install --dry-run
sutra install

# Or run the guided install (detect, configure, verify in one command;
# it recommends balanced and accepts --mode to persist another choice)
sutra setup --dry-run
sutra setup

# Verify the installed integrations
sutra doctor

# Open the terminal dashboard (or print it as text with `sutra-tui --plain`)
sutra-tui
```

Restart the relevant agent after installation. Codex CLI also requires a one-time review and trust action in `/hooks`. The installer backs up files it changes; `sutra uninstall` removes SUTRA-owned entries.

### Choose one mode

For normal use, the mode is the only optimization choice you need. SUTRA selects its deterministic plans, pass limits, combinations and reuse policy from that mode. Advanced environment variables remain available for compatibility and debugging, but are not required.

<div align="center">

| Mode | Behaviour |
|---|---|
| `off` | Disables optimization plans, request trimming, enhanced parsers and agent guidance; base compression and recovery remain active |
| `balanced` | Default. Runs the essential formatting and wording plans with safe exact reuse, agent guidance, request trimming with a 25% savings floor, and enhanced parsers |
| `aggressive` | Explores more passes and combinations, allows reuse that requires revalidation, and deepens request trimming (10% floor, 2048 B adaptive cap) |
| `beast` | Uses the largest bounded search effort, including triple combinations, and the deepest request trimming (0% floor, 1024 B adaptive cap) |

</div>

```bash
sutra mode                 # show the resolved mode and its source
sutra mode balanced        # set balanced
sutra mode aggressive      # explore more combinations
sutra mode beast           # use the largest bounded search
sutra mode off             # disable optimization plans
sutra mode off --clear     # clear the saved mode selection
```

The mode is stored in `~/.sutra/mode` unless `SUTRA_MODE_FILE` is set. An explicit `SUTRA_MODE` environment variable takes precedence. Existing `SUTRA_SEARCH` settings remain supported for migration. See [Optimization modes](docs/modes.md).

A mode changes search effort, not the preservation contract. A candidate is applied only when it is smaller and passes the protected-span validator. A larger mode does not guarantee a larger saving or a better result.

## Why SUTRA exists

Tool output can dominate an agent's context. A test command may return thousands of lines when the agent needs one failure. The full result can then be carried through later turns even when most of it is no longer useful.

SUTRA reduces the visible result and leaves a marker that explains what was omitted and how to retrieve it.

## How it works

1. **The host runs its tool normally.** SUTRA does not re-run or change the command.
2. **An adapter passes the result to the shared core.** The core checks size, payload shape, tool type and protection rules.
3. **Deterministic transformations are evaluated.** Oversized text can be reduced; active modes can try bounded formatting and wording plans.
4. **Candidates are validated.** Protected spans must survive, and a candidate must be smaller before it can replace the input.
5. **The original is retained locally when storage is enabled.** Retention has size, count and lifetime limits.
6. **The model receives the smaller result and a recovery marker.** The marker identifies the omitted content and provides the relevant `sutra_restore` request.
7. **Exact repeats can become references.** Reuse is allowed only when the earlier stored result is verified and the repeated bytes match exactly.

Unexpected payloads, parsing errors and internal failures are handled fail-open: the host receives the original result unchanged.

## What SUTRA protects

- **Patches and diffs:** never rewritten by the optimization layer.
- **Structured JSON:** never byte-sliced; rewrites must remain valid JSON and preserve the document's shape. Formatting may be normalised when a JSON document is re-encoded.
- **Protected spans:** paths, URLs, commands, identifiers, numbers, negations, error terms, security terms and code fences are checked before an optimization is accepted.
- **Recovery:** an id is emitted only when the original has actually been retained. If storage is disabled or retention fails, the original is returned unchanged rather than a marker that cannot be restored.
- **Failure behaviour:** unexpected adapter or core errors leave the host's original result untouched.

The local store is **not encrypted**. It is permission-protected and bounded, but processes running as the same user can read it. Tool output may contain secrets; set `SUTRA_STORE=0` if you do not want originals retained.

See [the contract](docs/contract.md), [recovery protocol](docs/recovery.md) and [security model](SECURITY.md).

## Integrations

SUTRA uses a shared core with small host-specific adapters. Automatic replacement is possible only when a host exposes a supported result-replacement mechanism.

<div align="center">

| Client | Integration | Behaviour |
|---|---|---|
| Hermes Agent | Native `tool_execution` and `llm_request` middleware | Automatic result processing, plus request-stage trimming of older recoverable results before submission; enable the `sutra` toolset for recovery |
| Claude Code | `PostToolUse` hook + MCP recovery | Automatic replacement when the hook is installed; hook and MCP server must share a store |
| OpenCode | `tool.execute.after` plugin + MCP recovery | Automatic replacement of supported string results |
| OpenClaw | Generated plugin + MCP recovery | Automatic result processing |
| Codex CLI | Trusted `PostToolUse` feedback hook + MCP recovery | Automatic after the one-time `/hooks` trust review |
| DeepSeek Harness | Host bundle on `tools/post-execute` + MCP recovery | Automatic once `sutra install --client dsh` has attached the bundle and the harness has restarted; the installer also composes it inside the profile's agent preset, because the harness scopes tool events to the calling agent |
| Other MCP clients | MCP server | Explicit `sutra_compress` and `sutra_restore` calls; MCP registration alone does not intercept other tools |
| Cursor / Windsurf | Manual MCP configuration only | No SUTRA automatic built-in-tool result replacement adapter |

</div>

The exact mechanisms, tested versions, installation details and host-specific limitations are maintained in the [integration matrix](docs/integrations.md). To install one client only, use `sutra install --client hermes|claude|opencode|openclaw|codex|dsh`.

## Evidence and benchmarks

The baseline benchmark uses eight deterministic fixtures shaped like common tool results: command output, a JSON envelope, test output, a traceback, a patch, SQL rows, a build log and a JSON array. Full per-fixture results are in [Results](#results); the measurement method and reproduction steps are in [docs/benchmark.md](docs/benchmark.md).

The unchanged patch and JSON-array cases are intentional protection results, not failed compression: 0 patch bytes changed and 0 JSON-array bytes changed. The measurements are offline and deterministic. They do not establish provider billing savings, live-model behaviour or task success.

The mode benchmark is separate: it compares `off`, `balanced`, `aggressive` and `beast` across committed and generated workloads, recording byte changes, recovery status and the orchestrator's decision trace. Its measurements do not turn byte savings into provider-token or cost claims.

- [Benchmark method, results and reproduction](docs/benchmark.md)
- [Optimization model and formulas](docs/optimization-model.md)
- [Mode benchmark harness](bench/modes.py)
- [Benchmark source and charts](bench/)
- [Benchmark workflow and run history](https://github.com/g0GobliN/sutra/actions/workflows/benchmark.yml)

The current results page is published at **https://g0goblin.github.io/sutra/**. CI also uploads per-Python benchmark reports as workflow artifacts, so a run can be reproduced without trusting the page.

## Configuration

Most users only need `sutra mode`. The full configuration reference documents every setting and its default.

A few useful controls:

<div align="center">

| Setting | Default | Purpose |
|---|---|---|
| `SUTRA_MODE` | `balanced` | Selects `off`, `balanced`, `aggressive` or `beast`, and the matching agent policy level |
| `SUTRA_ENABLED` | `1` | Disables compression and retention when set to `0` |
| `SUTRA_MAX_BYTES` | `24576` | Results at or below this size are left untouched |
| `SUTRA_STORE` | `1` | Set to `0` to stop retaining originals |
| `SUTRA_STORE_TTL_HOURS` | `168` | Original retention lifetime |
| `SUTRA_POLICY` | by mode | Advanced override for Hermes session guidance (`off`, `balanced` or `aggressive`) |

</div>

`SUTRA_MODE` controls the full optimization engine: optimizer plans, request-stage trimming, enhanced parsers and Hermes session guidance. `balanced` (the default) enables the standard guidance and request trimming with a 25% savings floor, `aggressive` and `beast` enable the stronger guidance and deeper request trimming, and `off` leaves the prompt byte-identical with an empty policy section and disables request trimming. `SUTRA_POLICY` and `SUTRA_PROMPT=0` remain advanced explicit overrides in active modes. The policy guidance is bounded, does not override host or repository instructions, and must never tell an agent to skip required work.

See [all configuration options](docs/configuration.md) and [agent policy details](docs/agent-policy.md).

## Documentation

<div align="center">

| Start here | What it covers |
|---|---|
| [Integrations](docs/integrations.md) | Supported clients, mechanisms, evidence and limits |
| [Optimization modes](docs/modes.md) | Mode selection, effort bounds, hybrid layer pressure and migration |
| [Hybrid optimizer design](docs/hybrid-optimizer-design.md) | Request-wide controller: layers, weighted cost, cache guard, host seams |
| [Hybrid optimizer research](docs/research/hybrid-cost-optimizer.md) | Research paper: related work, audit, cost model, offline validation |
| [Configuration](docs/configuration.md) | Environment variables, defaults and storage bounds |
| [Terminal dashboard](docs/tui.md) | `sutra-tui` panels, keys, theme, data sources and limits |
| [CLI theme](docs/ui.md) | Shared CLI/TUI palette, themed commands, and plain/JSON fallbacks |
| [Recovery](docs/recovery.md) | Markers, restore modes, statuses and paging |
| [Contract](docs/contract.md) | Behavioural guarantees and their tests |
| [Benchmark method](docs/benchmark.md) | Fixtures, measurements, limitations and reproduction |
| [Optimization model](docs/optimization-model.md) | Scoring formulas and implementation map |
| [Rust engine](docs/rust-engine.md) | What runs natively, how to build it, how to turn it off, and what it measured |
| [Context intelligence](docs/context-intelligence.md) | Explicit budgeted context selection |
| [Troubleshooting](docs/troubleshooting.md) | Integration and recovery problems |
| [Security](SECURITY.md) | Threat model and responsible disclosure |
| [Contributing](CONTRIBUTING.md) | Development workflow and pull-request expectations |

</div>

The complete documentation index is in [docs/README.md](docs/README.md).

## Development

```bash
git clone https://github.com/g0GobliN/sutra.git
cd sutra
python -m pip install -e ".[dev]"
python -m pytest -q
ruff check .
```

For benchmark reproduction, install the benchmark extras listed in [bench/requirements.txt](bench/requirements.txt) and follow [docs/benchmark.md](docs/benchmark.md).

## Limitations

- **Live evidence is narrow.** Live provider-token measurements cover one large-result task per host on one model; task-success impact and billing forecasts remain unmeasured.
- **Host capabilities differ.** Automatic replacement depends on the host's documented hooks. MCP registration by itself is an explicit tool interface, not interception.
- **Recovery is bounded.** The store has entry, total-size, count and TTL limits; each restore response is capped.
- **The store is not encrypted.** Use filesystem permissions appropriately or disable retention.
- **JSON formatting can change.** An over-budget document may come back without its indentation (`json-compact`): every element, key and value is unchanged and it is re-encoded with Python's default `(", ", ": ")` separators, but the layout is not restored. That rewrite only applies when the result fits the byte budget; a document too large to fit keeps its original bytes. A document that needs a recovery id for a rewritten field still stores the original bytes.
- **Request-stage trimming is implemented for one host.** The context selector is a library and CLI. Hermes Agent also exposes a request stage that receives the assembled conversation before submission, and SUTRA uses it to shorten older tool results that it can keep restorable — both results it produced earlier and results the host produced, which are retained first. That path is covered by unit tests and by the host's own plugin admission check; it has not been measured on a live gateway, and hosts whose hooks receive one tool result at a time (Claude Code, Codex CLI, OpenCode, OpenClaw) are not connected to it.
- **Larger modes are not guaranteed to save more.** They explore more bounded candidates; only validated, smaller candidates are accepted.

## License

SUTRA is released under the [MIT License](LICENSE).
