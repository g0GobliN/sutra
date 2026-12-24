<p align="center">
  <img src="https://raw.githubusercontent.com/g0GobliN/sutra/main/public/logo/sutra-logo-v2.png" alt="SUTRA logo — the white SUTRA block mark, a notched block with a detached square at the top right, on a black tile." width="200">
</p>

<h1 align="center">Cut your coding agent's token costs by 60–90%</h1>

<p align="center"><sub>On the measured workloads below; the basis and limits sit beside every figure.</sub></p>

<p align="center">
  <strong>SUTRA sits between your agent and the model, shrinks what it sends — tool outputs, history, instructions, tool catalogs — and restores removed previews byte-for-byte when the agent needs it.</strong>
</p>

<p align="center"><sub>Deterministic in-process compression. Fail-open. Exact recovery.</sub></p>

<p align="center">
  <a href="https://pypi.org/project/sutra-agent/"><strong>pip install sutra-agent</strong></a>
  &nbsp;·&nbsp;
  <a href="#install">One-line installer</a>
  &nbsp;·&nbsp;
  <a href="#results">Results</a>
  &nbsp;·&nbsp;
  <a href="https://github.com/g0GobliN/sutra/actions/workflows/ci.yml">CI</a>
  &nbsp;·&nbsp;
  <a href="LICENSE">Apache-2.0</a>
</p>

<table align="center">
<tr>
<td align="center" width="50%">
<h3>62–73%</h3>
<strong>lower live API list cost</strong><br>
<sub>4-turn coding task · list cost, not billing</sub>
</td>
<td align="center" width="50%">
<h3>70.8–76.1%</h3>
<strong>fewer content tokens across six multi-turn coding workloads</strong><br>
<sub>Python, Go, TypeScript, Rust, SQL, YAML · tokenizer measurement · 8 recorded Hermes sessions: 70.3–71.9% content, 66.1–67.6% rich</sub>
</td>
</tr>
<tr>
<td align="center" width="50%">
<h3>Up to 91.1%</h3>
<strong>fewer tokens on large tool-heavy requests</strong><br>
<sub>30,688 → 2,720–2,869 <code>o200k_base</code> tokens · fixture measurement · 24/24 exact restores</sub>
</td>
<td align="center" width="50%">
<h3>Byte-exact</h3>
<strong>recovery for removed previews</strong><br>
<sub>every previewed tool output, history block and instruction restores exactly via <code>sutra_restore</code>; preserve-gated wording compaction is lossy by design</sub>
</td>
</tr>
</table>

<p align="center">
  <strong>Same 4-turn coding task, SUTRA off → on</strong><br>
  <strong>184,952 → 46,901 tokens</strong> &nbsp;·&nbsp; <strong>$0.0106 → $0.0029 list cost</strong><br>
  <sub><code>beast</code> mode, 4/4 correct · provider prompt tokens over 4 turns · <code>balanced</code>: 61,139 tokens, $0.0040 (4/4 correct)</sub>
</p>

<p align="center">
  <strong>Works with</strong> Claude Code · Codex CLI · OpenCode · Hermes · DeepSeek Harness · OpenClaw · MCP · HTTP proxy · CLI
</p>

<p align="center">
  <strong>Install:</strong> <code>pip install sutra-agent</code><br>
  <sub>or the <a href="#install">one-line installer</a> (Linux, macOS, Windows) — one command wires every supported agent</sub>
</p>

<p align="center"><sub>Tokenizer counts (<code>o200k_base</code>) on fixtures and eight recorded Hermes sessions; live provider-reported list cost on one model for one synthetic four-turn conversation, not subscription billing or a billing forecast. Method, caveats and full tables: <a href="#results">Results</a>.</sub></p>

---

## Install

<p><strong>Linux / macOS one-liner</strong> — isolated virtual environment and automatic wiring:</p>

```bash
curl -fsSL https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.sh | bash
```

<p><strong>Windows PowerShell</strong> — same isolated virtual environment and automatic wiring:</p>

```powershell
irm https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.ps1 | iex
```

<p>One command finds your agents, wires the supported ones and verifies the install. Restart your agent. Run <code>sutra</code> to see what it saves.</p>

<p>Or run the steps by hand (requires Python 3.11 or newer):</p>

```bash
python -m pip install sutra-agent

# Choose the optimization pressure (balanced is the default)
sutra mode balanced

# Find supported clients (read-only)
sutra detect

# Preview the integration changes, then install
sutra install --dry-run
sutra install

# Or run the guided install (detect, configure, verify in one command)
sutra setup --dry-run
sutra setup

# Verify the installed integrations
sutra doctor

# Open the terminal dashboard, or print it as text
sutra
sutra --plain
```

<p>Running <code>sutra</code> with no subcommand opens the interactive dashboard; in a pipe or without a TTY the same command prints the plain panels and exits. Use <code>sutra --help</code> for every subcommand.</p>

<p>The installers create <code>~/.sutra-venv</code> and run <code>sutra install</code> automatically. They verify the CLI and wire every detected supported agent host. If no supported host is detected yet, the package still installs and prints the command to run once a host is available. Pass <code>--no-integrations</code> on Linux/macOS (<code>-NoIntegrations</code> on Windows, or <code>SUTRA_NO_INTEGRATIONS=1</code>) to install the package only.</p>

<p>Restart the relevant agent after installation. Codex CLI also requires a one-time review and trust action in <code>/hooks</code>. The installer backs up files it changes; <code>sutra uninstall</code> removes SUTRA-owned entries.</p>

<p><sub>On platforms without a published <code>cryptography</code> wheel (Intel macOS and 32-bit Windows), see the <a href="docs/guides/troubleshooting.md#platforms-without-a-cryptography-wheel">platform install note</a> before installing.</sub></p>

## Why SUTRA

<div align="center">

| Lever | What it does |
|---|---|
| **Optimize the whole request** | One deterministic controller evaluates tool results, instructions, tool catalogs, older assistant history, older tool results, memory and optional policy guidance against a single immutable baseline. Combined savings are the actual baseline-to-final delta — never summed layer percentages. |
| **Keep the evidence** | Tool-result elision, history previews, re-previewed older previews and retained instruction previews carry an opaque recovery id; `sutra_restore` returns exact bytes, lines, search hits, full content or a JSON field. |
| **Recoverable where it matters** | Previews are byte-recoverable through the SUTRA store: cited long lines use bounded citation windows, closed fences are kept whole or excerpted with a valid closing fence, and old previews can be re-previewed at the active mode's budgets without losing their existing markers. |
| **Protect what must stay exact** | Patches and diffs are never rewritten; JSON keeps its shape and validity; tool schemas keep their contract while `$schema` annotations are stripped and description prose is compacted/capped; user task, keep-last window and protocol groups stay intact. |
| **Price the cache, not just the bytes** | Relative weighted token cost covers uncached input, cached input, cache writes, output, restores and retries. A prefix-changing rewrite pays a cache-invalidation penalty once on the final combined candidate when cache state is supplied, and the final request must beat the baseline objective. With host session state, a warm prefix is replayed byte-for-byte while newly appended messages are optimized. |
| **Fail open, in-process** | Invalid input, a refused retention, a failed floor or any internal error returns the original unchanged. Compression runs deterministically in-process; provider credentials are not required for compression. The optional cache ledger is in-memory and bounded: no disk persistence, no content logging, and no credential access. Optional telemetry is off unless enabled. |
| **Pick your pressure** | `off`, `balanced` (default), `aggressive` or `beast` — one mode switch controls plans, request trimming, hybrid budgets, enhanced parsers and agent guidance. |
| **One engine, many hosts** | Shared core and policy across Hermes, OpenCode, Claude Code, Codex CLI, DeepSeek Harness, OpenClaw, HTTP proxy, CLI and MCP clients — no per-host compression logic. |

</div>

## Results

<p><strong>Does it save money? Yes — on the measured workloads below, with the basis stated beside each number.</strong> The headline tiles above come from these tables: live list cost on a synthetic four-turn coding task, the fixture-based six-workload multi-turn coding matrix, the fixture-based full-prompt aggregate over eight recorded Hermes sessions, the request-wide fixture, and the exact-recovery checks. Patches and a large JSON array are intentionally protected and show 0% by design; that protection caps the eight-fixture totals, and the TypeScript workload is the lowest matrix case (63.78% balanced, 66.85% aggressive, 68.61% beast) because its large JSON object and array must stay shape-valid.</p>

<p><sub>Unless marked live, figures below are deterministic fixture measurements using <code>o200k_base</code> token counts over serialized payloads. They are not provider bills or live task-quality evidence. Live figures are bounded provider-reported checks on one model, not billing forecasts.</sub></p>

### Request-wide hybrid optimizer — deterministic combined request

<p>One synthetic provider request (143,459 B baseline) with verbose instructions, nested tool-schema descriptions, older assistant history including a cited turn and an already-previewed turn, older tool results beyond the request-stage cap, a single-line cited tool result, an oversized cited fence, memory entries and a protected user task:</p>

| Mode | Bytes before → after | `o200k_base` tokens before → after | Token cut | Exact recoveries |
|---|---:|---:|---:|---:|
| `off` | 143,459 → 143,459 | 30,688 → 30,688 | 0.00% | 0/0 |
| `balanced` | 143,459 → 9,695 | 30,688 → 2,869 | 90.651% | 24/24 |
| `aggressive` | 143,459 → 9,639 | 30,688 → 2,869 | 90.651% | 24/24 |
| `beast` | 143,459 → 8,952 | 30,688 → 2,720 | 91.137% | 24/24 |

<p>Checks pass in every active mode: deterministic output; 24/24 marker restores exact; user task unchanged; tool-schema structure unchanged while <code>$schema</code> annotations are removed and descriptions compacted; fenced code intact; cited lines visible; instruction preview restored exact with its directive line visible; an existing preview re-previewed smaller with its marker preserved; single-line cited output restored exact; oversized cited fence closed, cited and restored exact.</p>

<p><sub>Reproduce with <code>python3 bench/hybrid_stack.py --json</code> after installing the benchmark extras in <a href="bench/requirements.txt">bench/requirements.txt</a> (<code>tiktoken</code> supplies the token count). Token counts can vary by a few tokens between environments because host-retainer marker ids are keyed per SUTRA store; the fixture normalizes marker ids to a fixed same-length placeholder for token counting while byte counts and recovery checks use the real ids. This is an fixture measurement, not a live model run or a billing estimate. Design details: <a href="docs/architecture/hybrid-optimizer-design.md">docs/architecture/hybrid-optimizer-design.md</a>.</sub></p>

### Full-prompt aggregate — eight recorded Hermes sessions

<p>Aggregate measurement over eight recorded Hermes sessions with host system prompts and tool catalogs, deterministic <code>o200k_base</code> token count; not provider billing or live task-quality evidence. Baseline: content 393,028 tokens, rich 418,184 tokens. Content-only excludes protocol metadata; rich includes <code>tool_calls</code> metadata. Opaque keyed marker ids can shift token counts by a few tokens between SUTRA stores.</p>

| Mode | Content-only saved | Rich saved | System tokens after | Catalog tokens after |
|---|---:|---:|---:|---:|
| `off` | 0.00% | 0.00% | 58,499 | 52,786 |
| `balanced` | 70.34% | 66.10% | 690 | 15,036 |
| `aggressive` | 71.59% | 67.29% | 704 | 15,036 |
| `beast` | 71.89% | 67.57% | 365 | 15,036 |

The system and catalog columns are from one measured run; opaque keyed marker ids shift system-prompt tokens between runs, while all active modes land on the same catalog count because they apply the same 16/8-byte description caps.

- **Fresh preview restore bytes verified against the stored original:** 336/336 `balanced`, 342/342 `aggressive`, 349/349 `beast` — 0 mismatches, 0 missing.
- **Instruction preview restore exact:** 8/8 in each active mode; 0 mismatches, 0 missing.
- **Idempotent:** a second pass changed 0/8 sessions in every active mode, and `off` changed 0/8.
- **Untouched:** user messages changed 0; protected `keep_last` tail changed 0; protocol metadata changed 0; schema structure and key order unchanged across modes.
- One source message already carried a pre-existing marker whose backing entry was absent from the isolated measurement store; it was preserved as-is without a new write and counted separately from fresh preview restores.

### Deterministic tool-output fixtures

<p>Eight tool-output fixtures, deterministic fixture run from <a href="docs/development/benchmark.md">docs/development/benchmark.md</a>:</p>

| Fixture | Rule | Before | After | Saved |
|---|---|---:|---:|---:|
| 3,000-frame traceback | `traceback` | 359.4 kB | 10.3 kB | 97.1% |
| 8,000-line build log | `head-tail` | 334.9 kB | 3.2 kB | 99.0% |
| test run, 2,000 cases | `head-tail` | 99.8 kB | 3.2 kB | 96.8% |
| JSON tool envelope | `json-fields` | 85.9 kB | 19.2 kB | 77.7% |
| 12,000-line command output | `head-tail` | 60.9 kB | 9.4 kB | 84.6% |
| 900-row SQL result | `parser:tabular` | 46.6 kB | 469 B | 99.0% |
| 432 kB patch | `diff-kept` | 432.1 kB | 432.1 kB | 0.0% |
| 8,000-item JSON array | `json-kept` | 206.9 kB | 206.9 kB | 0.0% |
| **Total** | | **1,626,501 B** | **684,740 B** | **57.9%** |

- `o200k_base` tokenizer count: **585,977 → 239,629 (−59.1%)**
- Excluding the two intentionally preserved payloads, the six compressible fixtures save **95.4% of bytes** and **95.4% of `o200k_base` tokens**.
- The protected patch and JSON array account for **638,977 of 1,626,501 input bytes** and **223,041 of 585,977 input tokens**; even reducing every other fixture to zero would cap the eight-fixture total at **60.7% of bytes / 61.9% of tokens**. The measured 57.9% / 59.1% is that protected-content floor with useful previews still kept, not a failed compression.
- Planted clues visible or recovered: **8/8**
- The patch and JSON-array zeros are intentional protection results, not failed compression. Deterministic fixture measurements are not live-agent or provider-billing measurements.

### Deterministic six-workload multi-turn coding matrix

<p>Six deterministic synthetic coding conversations (Python/pytest, Go test, TypeScript/JSON configuration, Rust cargo, SQL migration/deploy log, YAML incident log), four turns each. Active arms run tool-stage <code>core.process_text</code> then request-stage <code>hybrid.optimize_request</code> with an encrypted store and frozen-prefix replay; <code>off</code> sends raw tool outputs and uncompressed requests. Counts are fixture-based <code>o200k_base</code> over serialized requests, not provider billing or live task-quality evidence; opaque keyed marker ids can shift token counts by a few tokens between SUTRA stores.</p>

| Mode | Content tokens saved vs off | Rich tokens saved vs off | Exact marker restores | Facts recoverable | Prefix exact |
|---|---:|---:|---:|---:|---:|
| `off` | 0.00% | 0.00% | 0/0 | 62/62 | 18/18 |
| `balanced` | 70.75% | 70.49% | 96/96 | 62/62 | 18/18 |
| `aggressive` | 74.16% | 73.89% | 115/115 | 62/62 | 18/18 |
| `beast` | 76.08% | 75.81% | 127/127 | 62/62 | 18/18 |

| Task (content tokens saved vs off) | `balanced` | `aggressive` | `beast` |
|---|---:|---:|---:|
| Python/pytest | 76.27% | 79.23% | 81.22% |
| Go tests | 76.71% | 79.68% | 81.71% |
| TypeScript/JSON config | 63.78% | 66.85% | 68.61% |
| Rust cargo | 72.69% | 76.03% | 78.35% |
| SQL migration/deploy log | 68.91% | 72.02% | 73.81% |
| YAML incident log | 67.81% | 72.67% | 74.45% |

- **Protected residual:** TypeScript is 63.78% in `balanced`, 66.85% in `aggressive` and 68.61% in `beast` because its 50.9 kB JSON object (`json-kept`) and compacted 24.1 kB JSON array must stay shape-valid and recur in later frozen-prefix turns. This is the protected-content floor, not a compression failure.
- **Checks:** 62/62 facts recoverable in every mode (54/62 directly visible in `balanced`, 49/62 in `aggressive` and `beast`; the hidden mid-file lines restore byte-exactly by marker, with 0 unrecoverable facts); 0 structural violations; 18/18 consecutive-turn prefixes exact; 6/6 non-frozen turns idempotent per mode; stored entries are AES-GCM v2 with 0 plaintext sentinel hits (63/63 in `balanced`, 64/64 in `aggressive` and `beast`). Reproduce with `python3 bench/six_workload_eval.py --out /tmp/six-workloads` after installing `bench/requirements.txt`.

### Bounded live balanced-log check

<p>Live on <code>opencode-go/deepseek-v4.1-flash</code>: one synthetic single-turn deploy-log request (42,050 B log, verbose system prompt and tool catalog), one cold-start call per arm:</p>

| Mode | Provider prompt tokens | Prompt saved | Correct | Provider list cost | Cost saved |
|---|---:|---:|---:|---:|---:|
| `off` | 17,267 | — | 1/1 | $0.00537210 | — |
| `balanced` | 1,680 | −90.3% | 1/1 | $0.00062760 | −88.3% |

<p><sub>Run 2026-12-21 01:23 UTC, inside the provider's weekday 01:00–04:00 2× peak window: <code>opencode.list_cost</code> matched $0.30/M cache-miss input plus $1.20/M output, twice the 2026-12-17 rates ($0.15/M and $0.60/M), and both calls reported zero cached tokens. The tool stage reduced the log from 42,050 to 3,240 B (<code>head-tail</code>); 2/2 markers restored with exact stored bytes and the log marker restored byte-for-byte to the 42,050 B original; all three required facts remained visible in the outbound request. One synthetic request per arm, one model, one sample: not a billing forecast. A first prompt phrasing that only said "Read the deployment log…" made the balanced arm ask for a tool call and return no final text; the table above uses a prompt stating the log was already in the tool result.</sub></p>

### Narrow live provider-token check

<p>Live on <code>opencode-go/deepseek-v4.1-flash</code>; one large-result task per host (38 KB log), provider-reported prompt tokens:</p>

| Host / path | Prompt tokens off → on | Saved | Tool bytes off → on | Byte saving |
|---|---:|---:|---:|---:|
| OpenCode (Python core) | 28,479 → 23,702 | 4,777 (−16.8%) | 38,410 → 18,519 | 51.8% |
| OpenCode (Rust native) | 28,479 → 23,755 | 4,724 (−16.6%) | 38,410 → 18,519 | 51.8% |
| Hermes | 19,157 → 13,534 | 5,623 (−29.4%) | 38,804 → 18,770 | 51.6% |
| DeepSeek Harness | 36,721 → 30,146 | 6,575 (−17.9%) | 38,410 → 18,519 | 51.8% |

<p><sub>Single large-result task per host, provider-reported prompt tokens, not a billing forecast. Small outputs and structured JSON with many small fields may see 0%; overhead can cost a little on small results.</sub></p>

### Bounded live single-turn request-wide A/B check

<p>Live on <code>opencode-go/deepseek-v4.1-flash</code>: three small synthetic coding/context tasks (about 26 kB each; 7,093–7,548 provider-reported prompt tokens with <code>off</code>) sent once per mode through the request-wide optimizer with a fresh SUTRA store.</p>

| Mode | Provider prompt tokens | Saved vs off | Provider list cost | Saved vs off | Correct (primary) |
|---|---:|---:|---:|---:|---:|
| `off` | 22,042 | — | $0.00345570 | — | 3/3 |
| `balanced` | 5,377 | 75.6% | $0.00095835 | 72.3% | 3/3 |
| `aggressive` | 3,422 | 84.5% | $0.00077130 | 77.7% | 2/3 |
| `beast` | 4,131 | 81.3% | $0.00083385 | 75.9% | 3/3 |

<p><sub>12 primary calls plus one retry (13 paid calls, $0.00623677 total list cost including the retry). The initial <code>aggressive</code> <code>parse_ports</code> call spent all 300 output tokens on reasoning and returned no final answer; the retry at 400 tokens answered correctly, so 12/12 task-mode cells were correct after the retry. Every active-mode cell restored 7/7 recovery markers exactly; first calls reported 0 cached tokens and the retry reported 1,024 cached tokens. List cost uses the models.dev/OpenCode Go published prices retrieved 2026-12-17 (input $0.15/M, output $0.60/M, cache read $0.003/M), not the subscription's actual charge. Three synthetic tasks, one sample per cell, one model: not a statistical billing forecast. A separate four-turn pipeline check below measures warm-cache prefix replay; broad coding-workload task quality was not measured.</sub></p>

### Realistic multi-turn pipeline live A/B

<p>Live on <code>opencode-go/deepseek-v4.1-flash</code> on 2026-12-17, 13:08–13:09 UTC (off-peak): one deterministic four-turn coding conversation with large tool outputs (pytest failure log, source file, test-collection output, deployment log and cache policy file), sent once per mode with <code>max_tokens=900</code> and <code>reasoning_effort=low</code> — 16 calls = 4 turns × 4 modes. Active arms compressed each tool result at the tool stage (<code>core.process_text</code> with the encrypted v2 store), then ran request-stage hybrid optimization with the cache ledger and frozen-prefix replay on later turns; the <code>off</code> arm sent raw tool results and uncompressed requests.</p>

| Mode | Correct | Provider prompt tokens | Cached tokens (share) | Prompt change vs off | Provider list cost | List cost change vs off |
|---|---:|---:|---:|---:|---:|---:|
| `off` | 4/4 | 184,952 | 117,248 (63.4%) | — | $0.01061235 | — |
| `balanced` | 4/4 | 61,139 | 36,224 (59.2%) | −66.9% | $0.00404572 | −61.9% |
| `aggressive` | 3/4* | 50,955 | 31,872 (62.5%) | −72.5% | $0.00332347 | −68.7% |
| `beast` | 4/4 | 46,901 | 28,928 (61.7%) | −74.6% | $0.00287754 | −72.9% |

<p><sub>* The <code>aggressive</code> turn-1 call returned HTTP 200 with <code>finish_reason=stop</code>, null content and 389 completion tokens (278 reasoning tokens); no retry was made to stay inside the 16-call budget. Its outbound turn-1 request had the required facts and needles visible, so this was an empty model response rather than a compression failure. The <code>off</code> turn-1 answer wrapped the requested for-loop header in backticks; the correctness regex accepted it, but it was not the exact requested format.</sub></p>

- **Delivery and recovery:** a pre-send guard confirmed every outbound request in every arm had its expected facts, needles and recovery markers visible before send. Each active arm restored 22/22 markers exactly from its encrypted v2 store (66/66 across the three active arms) and wrote 7 v2 entries with 0 plaintext needle hits. Tool-stage compression reduced 5 large tool results from 208,061 bytes to 75,334 (<code>balanced</code>) and 57,972 (<code>aggressive</code> and <code>beast</code>).
- **Prefix and cache:** the previous outbound request was an exact prefix of the next on every T1→T2, T2→T3 and T3→T4 transition in every arm (100% preserved), and T2–T4 replayed the frozen prefix in the active arms. Provider cache hits on T2→T3 were 95.3% (<code>aggressive</code>) and 95.0% (<code>beast</code>).
- **`beast` failure-line fix:** <code>beast</code> kept both failure lines (<code>orion-7</code> and <code>port 907</code>) in its turn-3 preview and answered <code>TOKEN=orion-7 PORT=907</code>, with the 2,048-byte adaptive cap in place.
- **Pricing and caveats:** list cost uses DeepSeek V4.1 Flash off-peak rates retrieved 2026-12-17 from <code>api-docs.deepseek.com</code> and the OpenCode Go docs/console: cached hit $0.003/M, cache miss $0.15/M, output $0.60/M; peak is 2× on weekdays 01:00–04:00 and 06:00–10:00 UTC, and this run stayed off-peak. Provider-reported <code>list_cost</code> matched the computed rates on every call; it is not the subscription's actual charge or a billing forecast. One synthetic four-turn conversation, one sample per turn, one model: correctness differences are model stochasticity; warm-cache/provider semantics can vary and peak rates were not exercised.

## How it works

<p>SUTRA is a middleware between the agent host and the model provider. It never runs your command twice, never changes a tool's result type, and never mutates the caller's original request object.</p>

1. **One baseline, one controller.** The request-wide controller snapshots the complete request, runs the existing recoverable tool-result stage first, then evaluates the hybrid layers in deterministic order.
2. **Each layer proposes a validated candidate.**
   - **`tool_results`:** older recoverable tool results outside the keep-last window are shortened to previews with markers through `prompt.prepare`, with duplicate collapse, citation/dependency protection and strict preservation checks.
   - **`instructions`:** when a retainer is available and the preview is strictly smaller, top-level `system`/`instructions` and system/developer text become a line-based recoverable preview keeping head/tail lines, headings and hard-then-soft directive lines within the mode budget, and complete small fences. Otherwise a preserve-gated terse-prose pass compacts wording. Container shapes and non-text blocks stay intact.
   - **`tool_catalog`:** top-level and nested tool-description strings are compacted and capped at sentence/word boundaries; `$schema` keys are removed recursively. Tool names, types, `required`, `enum`, `default`, property order and every other schema key stay unchanged.
   - **`assistant_history`:** older assistant messages outside `keep_last` get preserve-gated prose compaction and, where strictly smaller, recoverable previews with citation-window excerpts for long cited lines and bounded, syntactically closed excerpts for large closed cited fences. Already-previewed messages can be re-previewed at the active mode's budgets while preserving their existing markers exactly.
   - **`tool_history`:** a bounded extra pass catches older tool results the request-stage cap left untouched, and re-previews existing previews at the mode's budgets. It is a no-op without a retainer.
   - **`memory`:** string memory entries are prose-compacted under the preservation gate, with keys and non-text fields untouched.
   - **`policy`:** terse-output/minimal-code guidance is delivered to every supported host while SUTRA is active (default `compact`: lean balanced, tiny aggressive/beast). The hybrid `policy` layer can also insert that text when explicit expected-output benefit beats the added input and cache cost; it is idempotent, skips a request that already carries the policy marker, and never overrides host, repository or user instructions.
3. **Cost and contract gates decide.** Every non-policy layer must save enough relative weighted tokens and bytes, keep the request smaller and pass preservation; policy guidance is considered only when explicit expected-output benefit clears its added input and cache cost. The controller compares relative weighted token costs — uncached input, cached input, cache writes, output, restores and retries — and charges one cache-invalidation penalty on the final combined candidate (including initial tool-result trimming) when cache state is supplied. With warm session state, the already-sent prefix is replayed byte-for-byte and only appended messages are optimized. The final request must clear the mode's savings floor and beat the baseline objective.
4. **Store writes happen only after selection.** Preview markers use reserved placeholders during evaluation; originals are retained and markers finalized only after the layer is selected and the final floor passes. Matching host-retainer ids are keyed by a per-store secret, so they are stable on this installation without exposing a raw content fingerprint; engine recovery ids remain content-addressed truncated SHA-256 hashes. Both are validated as `su_` plus 32 lowercase hex characters. Engine-generated preview notices and host/duplicate markers are compact; a fresh host-marker preview folds the notice and marker into one header line (`[sutra: request copy · id="su_…" sutra_restore]`), and the `[sutra: request copy ·` prefix, id grammar and `sutra_restore` pointer stay stable while older separate marker and notice forms remain recognised.
5. **The model gets signal, with a way back.** The host receives the smaller request. Markers quote the recovery id; `sutra_restore` serves bounded slices, literal search, field scope or verified full content with session ownership checks. Any error returns the original request or result unchanged.

## Modes

<p>One switch selects the optimization pressure. A mode changes search effort, budgets and guidance; it never changes the preservation contract. Only validated, smaller candidates are accepted, so a larger mode explores more but never guarantees a larger saving.</p>

| Mode | Optimization effort | Request floor / adaptive cap | Hybrid controller |
|---|---|---|---|
| `off` | Full disable, identical to `SUTRA_ENABLED=0`: no compression, markers, store writes, stats, request edits, enhanced parsers or agent guidance; restore, stats, doctor, mode and setup keep working | off | disabled; bytes stay unchanged |
| `balanced` | Default. Formatting and wording plans, safe exact reuse, enhanced parsers, balanced agent guidance | 25% floor; 4096 B adaptive cap | full six-layer pressure; balanced previews and caps |
| `aggressive` | Formatting + wording + pair combinations, reuse requiring revalidation, deeper request trimming, stronger guidance | 10% floor; 2048 B adaptive cap | tighter history/tool previews, smaller description caps, more history/tool reach |
| `beast` | Largest bounded search including triple combinations, deepest request trimming, aggressive guidance | 0% floor; 2048 B adaptive cap | tightest previews/caps, deepest budgets, no directive retention in instruction preview |

<p>Hybrid profile values from <code>mode_policy.py</code> (<code>sutra mode --json</code> and <code>sutra config --json</code> expose them under <code>mode_features</code>):</p>

| Mode | History preview H/T | Cited lines / fence keep | Extra tool min B / max msgs / preview H/T | Instruction preview H/T / directives | Instruction fence B / description caps top/nested |
|---|---:|---|---|---|---|
| `balanced` | 48 / 24 | 24 / 1024 B | 64 / 256 / 32 / 16 | 384 / 64; on, 192 B budget | 256 B / 16 / 8 |
| `aggressive` | 32 / 16 | 24 / 768 B | 64 / 256 / 24 / 12 | 384 / 64; on, 192 B budget | 256 B / 16 / 8 |
| `beast` | 24 / 12 | 32 / 512 B | 64 / 256 / 16 / 8 | 96 / 48; off, 0 B budget | 256 B / 16 / 8 |

<p>Additional active-mode profiles: request-stage <code>keep_last</code> 4/3/2, <code>min_message_bytes</code> 8192/1024/512, <code>min_request_bytes</code> 65536/8192/4096, <code>max_messages</code> 8/32/64, request-stage preview head/tail 1536/768, 512/256, 384/192, and hybrid <code>min_layer_ratio</code>/<code>min_layer_bytes</code> 5%/64 B, 2%/32 B, 0%/16 B, with hybrid <code>history_min_bytes</code> 64 B and <code>max_history_messages</code> 128 in every active mode, for balanced/aggressive/beast. Default plain-text result elision previews are 6144/3072 bytes in <code>balanced</code>, 4096/2048 in <code>aggressive</code> and 3072/1536 in <code>beast</code>; explicit <code>SUTRA_HEAD_BYTES</code>/<code>SUTRA_TAIL_BYTES</code> override them. <code>off</code> performs no compression, so the mode table's <code>off</code> values are unused, and both <code>off</code> and legacy <code>SUTRA_SEARCH</code> installs keep the hybrid controller disabled.</p>

```bash
sutra mode                 # show the resolved mode and its source
sutra mode balanced        # set balanced
sutra mode aggressive      # explore more combinations and tighter budgets
sutra mode beast           # use the largest bounded search
sutra mode off             # disable SUTRA completely (same as SUTRA_ENABLED=0)
sutra mode off --clear     # clear the saved mode selection
```

<p>The mode is stored in <code>~/.sutra/mode</code> unless <code>SUTRA_MODE_FILE</code> is set. An explicit <code>SUTRA_MODE</code> environment variable takes precedence; existing <code>SUTRA_SEARCH</code> settings remain supported for migration. Full tables, thresholds and migration: <a href="docs/reference/modes.md">Optimization modes</a> and <a href="docs/architecture/hybrid-optimizer-design.md">Hybrid optimizer design</a>.</p>

## Does it break my agent?

<p>No — SUTRA protects the parts that must stay exact and returns the original request or result unchanged whenever a rewrite cannot be proven safe.</p>

- **User task and conversation structure:** user message text, roles, non-text blocks, container shapes and tool-call identifiers stay intact. The newest `keep_last` messages and entire protocol message groups are never rewritten.
- **Citations and existing evidence:** a result or older message cited by later spoken user or assistant text (not later tool results or tool-call arguments), or matching a distinctive path/symbol/identifier token, keeps cited lines visible; existing `[sutra:` marker lines are preserved, including legacy marker forms. Long cited lines get bounded excerpts that keep every cited token whole; unclosed fences refuse safely rather than being split.
- **Patches and diffs:** never rewritten by the optimization layer; a payload that is or contains a patch is returned byte-identical (`diff-kept`).
- **JSON and schema contracts:** JSON stays valid and type-preserving; the 8,000-item array shape is untouched. Tool schemas keep names, types, `required`, `enum`, `default`, property order, `$id` and all other keys — only `$schema` annotations are removed and `description` prose is compacted/capped. Prose and description compaction carries no recovery marker because wording, not schema, changes.
- **Protected spans:** paths, URLs, commands, identifiers, numbers, negations, error and security terms, code fences, inline code, markers, quotes and templates are validated by the preservation gate before any prose candidate is accepted.
- **Exact recovery:** tool-result elision, assistant/tool history previews, re-previewed previews and retained instruction previews are byte-recoverable with `sutra_restore` (`bytes`, `lines`, `search`, `full`, `field`). An id is emitted only when the original was actually retained; refusal leaves the message unchanged. Restore enforces recorded session ownership and bounds every response.
- **Fail-open behaviour:** invalid input, an unexpected payload shape, a layer exception, a refused retention or a candidate that fails the floor/weighted objective returns the original request or tool result unchanged.
- **In-process privacy:** in this release compression runs in-process; optional OTLP telemetry is off unless `SUTRA_TELEMETRY=1` and carries no tool output. On POSIX the SUTRA store is `0600` files in a `0700` directory (on Windows, user-profile ACLs apply instead of mode bits), encrypted at rest with AES-256-GCM using a random 32-byte key in a separate `0600` key file beside the store (`sutra-store.key`, override with `SUTRA_STORE_KEY_FILE`), and bounded by size/count/TTL. A copied store without its key cannot be read; any process running as the same OS user, a copy that includes the key, and the plaintext metadata (sizes, SHA-256, tool and session labels) remain exposed. Python key/plaintext memory is not zeroized. Set `SUTRA_STORE=0` if you do not want originals retained.

<p>See <a href="docs/reference/contract.md">the contract</a>, <a href="docs/reference/recovery.md">recovery protocol</a>, <a href="docs/reference/store.md">store operations</a> and <a href="SECURITY.md">security model</a>.</p>

## Integrations

<p>SUTRA uses a shared core with small host-specific adapters. Request-wide hybrid layers run wherever the host seam exposes the assembled request; result-only hosts still get tool-result compression and can use the proxy for whole-request optimization.</p>

<div align="center">

| Client | Integration | Behaviour |
|---|---|---|
| Hermes Agent | Native `tool_execution` and `llm_request` middleware | Automatic result processing plus full-request hybrid layers; enable the `sutra` toolset for recovery |
| OpenCode | `tool.execute.after` (V1) / `execute.after` (V2) plugin + `sutra_restore` + MCP recovery; `context` / `experimental.chat.messages.transform` request stage | Automatic replacement of supported string results; request stage shortens older results; opt-in `SUTRA_OPENCODE_SPOKEN_TEXT=1` adds writable system/developer/assistant spoken text. Top-level system prompt and tool catalog are outside that hook — use the proxy for those layers |
| OpenChamber | Same OpenCode plugin loaded by OpenChamber's bundled OpenCode v2 server; direct `sutra_restore` | `sutra install --client openchamber` (or `--client opencode`) writes the shared OpenCode config tree; live-tested on OpenChamber 2.11.1 / OpenCode 2.6.6 |
| HTTP proxy | `sutra proxy` loopback boundary | Full-request hybrid layers on `/v1/messages` and `/chat/completions`; preserves credentials, paths and responses, and forwards the original bytes on any failure or non-shrinking candidate |
| CLI | `sutra optimize-request` (full request JSON on stdin) and `sutra shorten-results` | Full-request optimization with a JSON report for custom pipelines, plus the request-stage batch command |
| Claude Code | `PostToolUse` hook + MCP recovery | Automatic result replacement when installed; hook and MCP server must share a store. Tool-result stage only; route through the proxy for request-wide layers |
| Codex CLI | Trusted `PostToolUse` feedback hook + MCP recovery | Automatic after the one-time `/hooks` trust review; tool-result stage only; use the proxy for request-wide layers |
| DeepSeek Harness | Host bundle on `tools/post-execute` + MCP recovery | Automatic once `sutra install --client dsh` attaches the bundle (profile level for headless/preset-free profiles, inside the profile's agent preset when it declares presets) and the harness restarts; tool-result stage only; use the proxy for request-wide layers |
| OpenClaw | Generated plugin + `sutra_restore` tool | Automatic result processing (`agentToolResultMiddleware` before the host caps the result for the model), pre-call reuse checks, and `sutra_restore`; host limitations are documented in the integration matrix |
| Other MCP clients | MCP server | Explicit `sutra_compress` and `sutra_restore` calls; MCP registration alone does not intercept other tools |
| Cursor / Windsurf | Manual MCP configuration only | No automatic built-in tool-result replacement adapter; use MCP tools or the proxy explicitly |

</div>

<p>The exact mechanisms, tested versions, installation details and host-specific limitations are maintained in the <a href="docs/integrations/integrations.md">integration matrix</a>. To install one client only, use <code>sutra install --client hermes|claude|opencode|openchamber|openclaw|codex|dsh</code>.</p>

## Configuration

<p>Most users only need <code>sutra mode</code>. The full configuration reference documents every setting and its default.</p>

<div align="center">

| Setting | Default | Purpose |
|---|---|---|
| `SUTRA_MODE` | `balanced` | Selects `off`, `balanced`, `aggressive` or `beast`: plans, request stage, hybrid budgets, enhanced parsers, guidance and policy level; `off` is a full disable identical to `SUTRA_ENABLED=0` |
| `SUTRA_ENABLED` | `1` | Disables SUTRA completely when set to `0` (same as `SUTRA_MODE=off`): no compression, markers, store writes, stats or request edits |
| `SUTRA_MAX_BYTES` | `24576` | Results at or below this size are left untouched (active modes may use a lower adaptive cap for test/log-shaped results) |
| `SUTRA_HEAD_BYTES` / `SUTRA_TAIL_BYTES` | by mode | Bytes kept from the start/end of an elided plain-text result: `6144`/`3072` balanced, `4096`/`2048` aggressive, `3072`/`1536` beast; `off` writes nothing so its table values are unused; explicit values override in active modes |
| `SUTRA_STORE` | `1` | Set to `0` to stop retaining originals and disable recoverable previews |
| `SUTRA_STORE_TTL_HOURS` | `168` | Original retention lifetime |
| `SUTRA_STORE_KEY_FILE` | `<store_dir>.key` | Store keyring file for encryption at rest (POSIX 0600, sibling of the store directory by default; Windows relies on user-profile ACLs) |
| `SUTRA_PROMPT` | by mode | `0` disables the request stage in active modes; `off` always disables it |
| `SUTRA_CACHE_TTL_SECONDS` | `3600` | How long a bounded in-memory frozen prefix stays eligible for replay; `0` disables freezing and replay |
| `SUTRA_POLICY` | by mode | Advanced override for agent guidance (`off`, `balanced` or `aggressive`) in active modes |
| `SUTRA_POLICY_VARIANT` | `compact` | Policy text selector: `compact` (lean balanced, tiny aggressive/beast), `standard`, `lean` or `tiny` |
| `SUTRA_COST_WEIGHT_*` | see docs | Relative hybrid cost weights: `UNCACHED_INPUT=1.0`, `CACHED_INPUT=0.1`, `CACHE_WRITE=1.25`, `OUTPUT=5.0`, `RESTORE=1.0`, `RETRY=1.0` — policy defaults, not provider prices |

</div>

<p><code>SUTRA_MODE</code> controls the full engine: optimizer plans, request-stage trimming, hybrid controller budgets, enhanced parsers and agent guidance on every supported host. <code>balanced</code> (the default) enables the balanced policy level with the lean text and a 25% request-stage savings floor; <code>aggressive</code> and <code>beast</code> enable the aggressive policy level with the tiny text and deeper trimming. <code>off</code> is a full disable identical to <code>SUTRA_ENABLED=0</code>: no compression, markers, store writes, stats or request edits, and an empty policy section that leaves the prompt byte-identical; restore, stats, doctor, mode and setup keep working. <code>SUTRA_POLICY</code>, <code>SUTRA_POLICY_VARIANT</code> and <code>SUTRA_PROMPT=0</code> remain advanced explicit overrides in active modes. Policy guidance is bounded, never overrides host or repository instructions, and never tells an agent to skip required work.</p>

<p>See <a href="docs/reference/configuration.md">all configuration options</a> and <a href="docs/reference/agent-policy.md">agent policy details</a>.</p>

## Documentation

<div align="center">

| Start here | What it covers |
|---|---|
| [Integrations](docs/integrations/integrations.md) | Supported clients, mechanisms, evidence and limits |
| [Optimization modes](docs/reference/modes.md) | Mode selection, effort bounds, hybrid layer pressure and migration |
| [Hybrid optimizer design](docs/architecture/hybrid-optimizer-design.md) | Request-wide controller: layers, weighted cost, cache guard, host seams |
| [Architecture](docs/architecture/architecture.md) | Core engine, storage, recovery, hybrid optimizer and adapters |
| [Configuration](docs/reference/configuration.md) | Environment variables, defaults and storage bounds |
| [Recovery](docs/reference/recovery.md) | Markers, restore modes, statuses and paging |
| [Contract](docs/reference/contract.md) | Behavioural guarantees and their tests |
| [Benchmark method](docs/development/benchmark.md) | Fixtures, measurements, limitations and reproduction |
| [Optimization model](docs/architecture/optimization-model.md) | Scoring formulas and implementation map |
| [Terminal dashboard](docs/reference/tui.md) | `sutra` dashboard panels, keys, theme, data sources and limits |
| [CLI theme](docs/reference/ui.md) | Shared CLI/TUI palette, themed commands, and plain/JSON fallbacks |
| [Rust engine](docs/architecture/rust-engine.md) | What runs natively, how it is built, what Python still owns, and what it measured |
| [Context intelligence](docs/architecture/context-intelligence.md) | Explicit budgeted context selection |
| [Troubleshooting](docs/guides/troubleshooting.md) | Integration and recovery problems |
| [Security](SECURITY.md) | Threat model and responsible disclosure |
| [Contributing](CONTRIBUTING.md) | Development workflow and pull-request expectations |

</div>

<p>The complete documentation index is in <a href="docs/README.md">docs/README.md</a>. Benchmark fixtures, measurements, limitations and reproduction are in <a href="docs/development/benchmark.md">docs/development/benchmark.md</a>; the frozen live-model A/B protocols and measured pairs are in <a href="docs/development/ab-benchmark.md">docs/development/ab-benchmark.md</a>. CI also uploads per-Python benchmark reports as workflow artifacts.</p>

## Development

```bash
git clone https://github.com/g0GobliN/sutra.git
cd sutra
python -m pip install -e ".[dev]"
python -m pytest -q
ruff check .
```

<p>For benchmark reproduction, install the benchmark extras listed in <a href="bench/requirements.txt">bench/requirements.txt</a> and follow <a href="docs/development/benchmark.md">docs/development/benchmark.md</a>.</p>

## License

SUTRA is released under the [Apache License 2.0](LICENSE).
