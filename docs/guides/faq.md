# Frequently asked questions

Short, source-grounded answers to the questions developers ask first. Each
answer links to the document that owns the detail.

## 1. What is SUTRA?

SUTRA is a deterministic optimizer that sits between your coding agent and the
model provider. In 0.1.5 it shrinks what the agent sends — tool outputs, older
history, instructions and tool catalogs — in-process, and restores removed
previews byte-for-byte through `sutra_restore` when the agent asks for them. It
also delivers bounded execution guidance to every supported host while active.
See the [README](../../README.md), [architecture](../architecture/architecture.md) and
[optimization model](../architecture/optimization-model.md).

## 2. How does it cut cost?

One request-wide controller snapshots the full request, first shortens
recoverable tool results, then evaluates deterministic layers for instructions,
tool descriptions, older assistant history, additional tool history, memory and
delivery of the bounded agent policy. Each layer proposes a smaller candidate; candidates
must pass preservation checks and the mode's savings floor, and the final
request must beat the baseline under the relative weighted token cost model
(uncached input, cached input, cache writes, output, restores and retries).
Combined savings are the actual baseline-to-final delta, never summed layer
percentages. Fewer input tokens mean a lower provider bill on metered plans;
output tokens are not rewritten. Diffs and patches, JSON shapes and tool-schema
structure are protected, and the controller fails open to the original request
when it cannot prove a rewrite safe. See
[hybrid optimizer design](../architecture/hybrid-optimizer-design.md),
[modes](../reference/modes.md) and [contract](../reference/contract.md).

## 3. Does it call another model or need an API key?

Compression runs deterministically in-process through the Python orchestrator
and its required native Rust hot-path extensions, with fail-open behavior and
exact recovery. In 0.1.5 provider API keys are not read or needed for
compression, and the agent policy is static text delivered to the host. Network
activity in this release comes from what you explicitly invoke: optional
telemetry when you set `SUTRA_TELEMETRY=1`, opt-in Impact collection and upload
after `sutra impact enroll` with `SUTRA_IMPACT=1`, `sutra update` checking the
package index, or `sutra proxy` forwarding your host's requests to the upstream
you configure. See
[SECURITY.md](../../SECURITY.md), [telemetry](../reference/telemetry.md) and
[configuration](../reference/configuration.md).

## 4. Where does my data go, and is it encrypted at rest?

Retained originals are stored on this machine. The default store directory is
`$HERMES_HOME/cache/sutra-store` (`HERMES_HOME` defaults to `~/.hermes`; override
with `SUTRA_STORE_DIR`). Each stored payload is AES-256-GCM ciphertext under a
random 32-byte key in the sibling keyring file `sutra-store.key` (POSIX `0600`,
override `SUTRA_STORE_KEY_FILE`). On POSIX the store directory is `0700` and
files are `0600`; Windows relies on user-profile ACLs instead of mode bits.

The default bounds are 128 MiB total, 32 MiB per entry, 2,000 entries and a
168-hour TTL. Entry metadata stays plaintext (sizes, SHA-256, tool and session
labels, timestamps). The protection has limits: any process running as the same
OS user can read the key file, a copy of the store that includes the key can be
decrypted, Python key/plaintext memory is not zeroized, and there is no FIPS,
secure-erase or compliance claim. Losing the key makes encrypted entries
unreadable; legacy v1 plaintext entries are migrated lazily. Set
`SUTRA_STORE=0` to disable retention (content-eliding rewrites are then refused
and returned unchanged, while lossless formatting and wording passes still run).
The savings log records sizes, rule, id, duration and stored flag, never tool
output. See [store operations](../reference/store.md), [SECURITY.md](../../SECURITY.md),
[configuration](../reference/configuration.md) and
[troubleshooting](troubleshooting.md#restore-statuses-and-markers).

## 5. How does recovery work, and how do I call `sutra_restore`?

Every recoverable elision or preview carries an opaque id of the form `su_`
followed by 32 lowercase hex characters. The agent restores removed content
through `sutra_restore` (or the CLI `sutra restore --id <id> ...`):

| Argument | Meaning |
|---|---|
| `id` | Recovery id from the marker |
| `mode` | `bytes`, `lines`, `search` or `full` (default `bytes`) |
| `field` | Optional JSON pointer to scope the request to one string field |
| `start`, `end` | Byte offsets (`bytes`) or 1-based line numbers (`lines`) |
| `query`, `context`, `case_sensitive` | Literal substring search and surrounding lines |
| `max_bytes`, `max_matches` | Response caps; default 8 KiB (hard cap 64 KiB), default 5 matches (hard cap 20) |

Responses are paged through `next`, and `search` is a literal scan, not a
regular expression. Restoration checks the entry's recorded session owners:
a matching caller session is allowed, a mismatched supplied session is denied,
and an owned entry with no caller session is denied unless the operator
uses `sutra restore --unscoped` or `SUTRA_RESTORE_UNSCOPED=1`. The raw stdio MCP
server has no per-call session id; installers that register a stdio MCP
entry (Claude Code, Codex, OpenCode/OpenChamber and DeepSeek Harness) configure it with
`SUTRA_RESTORE_UNSCOPED=1` so hook-owned entries remain recoverable. Statuses
are `ok`, `not_found`, `expired`, `too_large`,
`unavailable`, `denied` and `error`.

Removed previews and elisions restore exact bytes. Preserve-gated prose and
description compaction changes wording without a recovery marker and is lossy
by design. See [recovery protocol](../reference/recovery.md),
[configuration](../reference/configuration.md#recovery-bounds) and
[troubleshooting](troubleshooting.md#restore-statuses-and-markers).

## 6. Which agents are supported, and is integration automatic or explicit?

Automatic interception means the host replaces the tool result before the
model reads it. Explicit integration means the model or pipeline must call
SUTRA itself. The authoritative per-client matrix, tested versions and limits
are in [integrations.md](../integrations/integrations.md) and
[automatic-install.md](automatic-install.md).

- **Automatic:** Hermes Agent (`sutra install --client hermes`), Claude Code
  (`--client claude`), OpenCode (`--client opencode`) and OpenChamber
  (`--client openchamber`, sharing the OpenCode config tree; live-tested on
  OpenChamber 2.11.1 / OpenCode v2 2.6.6: 43,719 B → 3,251 B balanced, 1,202 B
  aggressive and beast, clue recovered through direct `sutra_restore`, request
  stage 2,978 B, `SUTRA_ENABLED=0` unchanged), Codex CLI (`--client codex`;
  one-time `/hooks` trust review required), DeepSeek Harness (`--client dsh`;
  restart after install) and OpenClaw (`--client openclaw`; live-tested on
  OpenClaw 2026.12.4, isolated scripted-provider run with a real `exec` tool:
  43,718 B → 3,250 B balanced, 1,202 B aggressive and beast, clue recovered
  through host `sutra_restore`).
- **Explicit / MCP:** Cursor and Windsurf/Cascade have no automatic adapter and
  are manual MCP configuration only; SUTRA never installs into them. Any other
  MCP client gets `sutra_compress` and `sutra_restore` tools that must be called
  explicitly — MCP registration alone does not intercept other tools. The CLI
  (`sutra compress`, `sutra optimize-request`, `sutra shorten-results`) and the
  HTTP proxy (`sutra proxy`) are explicit surfaces too; the proxy provides
  full-request optimization for hosts whose only automatic hook is tool-result
  level.

`sutra detect` is read-only; `sutra install --dry-run` previews wiring changes
without writing.

## 7. What modes exist?

`off`, `balanced` (default), `aggressive` and `beast`. `off` (environment or
persisted mode file) is a full disable identical to `SUTRA_ENABLED=0`: no
compression, markers, store writes, stats or request edits, and an empty agent
policy section; `sutra restore`, `sutra stats`, `sutra doctor`, `sutra mode` and
setup keep working, and previously stored entries still restore. Active modes
run base head/tail compression plus their optimization plans, request trimming,
the hybrid controller, enhanced parsers and agent guidance; they increase
search effort, lower savings floors and tighten preview budgets (result
head/tail defaults are 6144/3072 bytes in `balanced`, 4096/2048 in `aggressive`
and 3072/1536 in `beast`; `off` performs no compression so its table defaults
are unused; the request-stage `keep_last` windows are 4/3/2). A larger mode
explores more candidates but never guarantees a larger saving and never changes
the preservation contract. Set a mode with `sutra mode <name>` (stored in
`~/.sutra/mode` or `SUTRA_MODE_FILE`); `SUTRA_MODE` takes precedence, and
legacy `SUTRA_SEARCH` settings remain supported for migration. An explicit
legacy `SUTRA_SEARCH=off` still only turns off the search layer and keeps base
compression. See [modes](../reference/modes.md), [configuration](../reference/configuration.md) and
[agent policy](../reference/agent-policy.md).

## 8. What savings has SUTRA measured, and what do the numbers mean?

The headline is 60–90% **on the measured workloads**, with the basis beside
each number in [README Results](../../README.md#results) and the frozen protocols
in [ab-benchmark.md](../development/ab-benchmark.md) and [benchmark.md](../development/benchmark.md):

- **Live four-turn pipeline check:** one deterministic synthetic coding
  conversation on one model (`opencode-go/deepseek-v4.1-flash`), provider-reported
  prompt tokens: `off` 184,952 tokens ($0.01061235 list cost), `balanced` 61,139
  (−66.9% tokens, −61.9% list cost), `beast` 46,901 (−74.6% tokens, −72.9% list
  cost). Correctness was 4/4 for `off`/`balanced`/`beast` and 3/4 for
  `aggressive` (one HTTP 200 empty-content response). List cost uses published
  rates retrieved 2026-12-17, not subscription billing; one synthetic
  conversation, one sample per turn and one model are not a billing forecast,
  and peak rates were not exercised.
- **Deterministic fixture measurements:** `o200k_base` token counts, not provider
  bills or live task-quality evidence. The request-wide fixture fell 30,688 →
  2,720–2,869 tokens (up to 91.1% fewer, 24/24 exact restores); eight recorded Hermes sessions saved 70.34–71.89% of content tokens and 66.10–67.57% of rich
  tokens; a six-workload four-turn coding matrix saved 70.75–76.08% of content
  tokens across balanced–beast (TypeScript 63.78–68.61% because its large JSON
  object and array are protected); tool-output fixtures saved 57.9% of bytes
  (59.1% of tokens), with a patch and an 8,000-item JSON array at 0% by design.
  Those two protected payloads alone cap the eight-fixture total at 60.7% of
  bytes / 61.9% of tokens, while the six compressible fixtures save 95.4% /
  95.4%. Token counts can vary by a few tokens between SUTRA stores because
  keyed marker ids differ.
- **Bounded balanced-log check:** one synthetic single-turn deploy-log request
  on the same model cut provider prompt tokens from 17,267 to 1,680 (−90.3%,
  $0.00537210 → $0.00062760 provider list cost in the weekday peak window),
  with both arms correct, 2/2 markers restored with exact stored bytes, and all
  required facts visible.
- **Narrow live host checks:** one large-result task per host reduced
  provider-reported prompt tokens by 16.6–29.4% on the same model.

Small prompts and outputs may see about 0%, and overhead can cost a little on
small results; structured JSON with many small fields may also see 0%.
Patches/diffs and large JSON arrays are intentionally preserved. Broad
real-world task quality and provider billing have not been measured; see the
caveats beside every table in [README](../../README.md#results) and
[provider matrix](../reference/provider-matrix.md).

## 9. Can SUTRA break my diffs, JSON, tool schemas or task?

The preservation contract keeps the user task, roles, non-text blocks,
container shapes, tool-call identifiers, the newest `keep_last` messages and
protocol groups intact. Patches and diffs are returned byte-identical; JSON
stays valid and type-preserving; tool schemas keep names, types, `required`,
`enum`, `default`, property order and other keys while `$schema` annotations are
removed and description prose is compacted or capped. Protected spans (paths,
URLs, commands, identifiers, numbers, negations, error and security terms,
fences, inline code, markers, quotes, templates) gate wording changes. Any
layer error, refused retention or failed floor returns the original unchanged
(fail open). Removed previews restore exactly; prose/description compaction is
lossy by design and has no recovery marker. See
[contract](../reference/contract.md) and [README](../../README.md#does-it-break-my-agent).

## 10. What Python and platform requirements apply?

Python **3.11 or newer** (CI runs 3.11–3.14). The distribution name is
`sutra-agent`; the import package and commands are `sutra`. The single runtime
dependency is `cryptography>=46`, used for AES-256-GCM store encryption.

As of `cryptography 51.0.1` (checked 2026-12-18), PyPI publishes wheels for
macOS 11+ arm64, Linux (manylinux and musllinux) and Windows amd64/arm64, but
**not** Intel macOS (`macosx x86_64`) or 32-bit Windows (`win32`). On those
platforms pip tries to build `cryptography` from source (needing a Rust
toolchain and OpenSSL headers) or fails. Build `cryptography` first, install on
a platform with a wheel, or install without the dependency
(`pip install --no-deps sutra-agent`) and set `SUTRA_STORE=0`: content-eliding
rewrites are then refused and returned unchanged, while lossless formatting and
wording passes still run. See
[troubleshooting](troubleshooting.md#platforms-without-a-cryptography-wheel).

## 11. What is the status of the native Rust extensions?

They are required hot-path implementations bundled directly inside the one
`sutra-agent` platform wheel; there are no separate `sutra-agent-native-*`
distributions to install. The wheel is platform-specific (cp39 abi3) and its
only unconditional runtime dependency is `cryptography>=46`. A missing or
broken bundled extension fails clearly at import rather than silently running a
second Python implementation. The Python layer still owns orchestration,
structured parsers, JSON field budgeting, prose compaction orchestration and
preservation diagnostics. A source sdist build requires a Rust toolchain
(`cargo`) with a clear error when missing; prebuilt platform wheels need no
Rust. The optional Node binding is published to npm as `@goblin01/core`, with
prebuilt binaries for Linux x86_64/aarch64, macOS x86_64/arm64 and Windows x64.

There is no `[native]` extra and the old `SUTRA_RUST_*` diagnostic switches are
gone. Linux x86_64/aarch64, macOS x86_64/aarch64 and Windows x64 platform
wheels are built by the manual `native-wheelhouse.yml` workflow; Linux
x86_64 proof installs one wheel from the wheelhouse. See
[rust engine](../architecture/rust-engine.md).

## 12. How do I upgrade SUTRA?

- `sutra update` checks the package index configured for this Python environment
  and reports whether a newer release exists; it does not install anything.
- `sutra update --apply` upgrades this interpreter's environment with pip. On
  Windows, when the running console launcher is locked, it performs an in-place
  swap; if the new release needs new dependencies it refuses the swap and
  prints the manual `python -m pip install --upgrade sutra-agent` command,
  leaving the installed version unchanged.
- Manual install: `python -m pip install --upgrade sutra-agent` (use the same
  interpreter or virtual environment as the installed `sutra`).
- One-line installer: re-running `install.sh` or `install.ps1` reuses the
  existing `~/.sutra-venv` (or `SUTRA_VENV`), upgrades the package and re-runs
  `sutra install`.
- Source checkout: `git pull`; `sutra update` detects an editable/directory
  install, tells you to use `git pull`, and `sutra update --apply` exits 1
  without running pip.

After upgrading, preview and refresh host wiring with `sutra install --dry-run`
then `sutra install`, run `sutra doctor`, and restart the agent. Existing store
entries stay readable; losing the key makes encrypted entries unreadable, and
downgrading to an older SUTRA version loses encrypted v2 cache entries. Full
steps, per-client uninstall details and cleanup paths are in
[upgrade and uninstall](upgrade-and-uninstall.md) and
[migration](migration.md).

## 13. How do I uninstall SUTRA, and what stays behind?

Run `sutra uninstall` to remove SUTRA-owned entries for detected clients,
`sutra uninstall --client <hermes|claude|opencode|openchamber|openclaw|codex|dsh>`
for one client, or `--all` for every supported client. Add `--dry-run` to preview the
change or `--json` for machine-readable output. Uninstall removes only the
generated plugin, hook or MCP entries SUTRA added and preserves unrelated host
configuration; Cursor and Windsurf are MCP-only and nothing is installed into
them.

It does not remove the Python package or your retained data. Remove the package
with `python -m pip uninstall sutra-agent`; if you used the one-line installer,
remove its virtual environment (`~/.sutra-venv` by default, or `SUTRA_VENV`).
Retained originals and the key remain by default under
`$HERMES_HOME/cache/sutra-store` and `$HERMES_HOME/cache/sutra-store.key`
(OpenCode, OpenChamber and OpenClaw default to a dedicated `~/.sutra` store
home, overridden by `SUTRA_OPENCODE_HOME` / `SUTRA_OPENCLAW_HOME`); the savings log is
`$HERMES_HOME/cache/sutra-stats.jsonl` and the mode file is `~/.sutra/mode`.
Host config backups created by installers (`.bak-*` and
`openclaw.json.<digest>.sutra-bak`) also remain unless you delete them. Deleting
the store permanently deletes every retained original; back up anything you
need first. See [upgrade and uninstall](upgrade-and-uninstall.md),
[automatic install](automatic-install.md) and
[troubleshooting](troubleshooting.md#removing-it).

## 14. Is telemetry on? Does SUTRA collect data?

Telemetry is **off by default**: no OpenTelemetry modules are imported, no
background threads start and outbound network activity comes only from optional telemetry you enable
`SUTRA_TELEMETRY=1`. When enabled, OTLP metrics carry rule/status labels, byte
counts, ratios and latency to the configured endpoint — never tool output or
stored originals. The savings log also contains no tool output. The
optional telemetry dependencies are installed with
`pip install "sutra-agent[telemetry]"`.

SUTRA Impact is a separate opt-in: `SUTRA_IMPACT=1` collects content-free
aggregate counters in `SUTRA_IMPACT_DIR/impact.db` (default
`~/.sutra/impact/impact.db`; non-Hermes hosts also need naming in
`SUTRA_IMPACT_HOSTS`), and uploads only after `sutra impact enroll`. See
[telemetry](../reference/telemetry.md), [SECURITY.md](../../SECURITY.md) and
[configuration](../reference/configuration.md).

## 15. Is SUTRA open source, and how do I report a problem?

Yes — SUTRA is released under the [Apache License 2.0](../../LICENSE). For bugs, missing
documentation or feature proposals, use the GitHub issue templates (the beta
feedback form is for beta reports). For anything that could expose stored
output, escape the store directory or corrupt protected content, use the
private security advisory route in [SECURITY.md](../../SECURITY.md); do not open a
public issue. Development and test expectations are in
[CONTRIBUTING.md](../../CONTRIBUTING.md); the documentation map is in
[docs/README.md](../README.md).
