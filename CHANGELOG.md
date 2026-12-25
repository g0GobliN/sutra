# Changelog

## Unreleased

### Added

- Savings records now include the host that produced them (`SUTRA_HOST`), and `sutra stats` reports `by_host` beside `by_rule` and `by_tool` in text and `--json` output. Entry points set their own default host while an explicit `SUTRA_HOST` wins: OpenCode, OpenChamber (detected from `OPENCHAMBER_*` environment variables in the shared OpenCode plugin), Claude Code, Codex CLI, Hermes, OpenClaw, DeepSeek Harness, MCP, the proxy and CLI subcommands. Values are normalised to lowercase `[a-z0-9._-]` and bounded to 32 characters; records written before host attribution are grouped as `unknown`, shown in the TUI as `unattributed (older records)`. The dashboard adds a top-host summary, the Savings panel adds by-host shares for tool results and request-stage rewrites, the Hosts panel shows saved bytes and rewrite counts beside each integration plus hosts seen only in the savings log, and `--plain`, `--json` and `--accessible` include the host breakdown.

### Fixed

- OpenCode 2.6.7 rejects a file path in the top-level `plugin` array (`configured plugin path must be a directory`) and loads `plugins/sutra.js` through config-tree auto-discovery instead. `sutra install --client opencode` now removes a legacy `"plugin": ["file://.../plugins/sutra.js"]` entry while keeping other plugin entries, comments and formatting; `sutra doctor` reports `config=fail` with the repair command until the entry is gone; the A/B OpenCode host treats the discovered plugin file as the only arm switch and stops writing or honoring the legacy file entry.

## 0.1.5 - 2026-12-25

### Added

- The optional Node binding is published to npm as `@goblin01/core`; the package carries prebuilt binaries for Linux x86_64/aarch64, macOS x86_64/arm64 and Windows x64 under `prebuilds/<triple>/sutra_node.node`, and the OpenCode, OpenClaw and DeepSeek Harness plugins resolve it from the installed package.
- Bare `sutra` now opens the terminal dashboard; `sutra --plain`, `--json`, `--accessible`, `--ascii`, `--no-color`, `--theme dark|light|auto|ansi|mono` and `--dry-run` are dashboard options. Non-TTY or piped invocations print the plain panels and exit without waiting for keys. The `sutra-tui` console script and `sutra tui` subcommand alias were removed; `sutra --help`, `sutra --version` and every existing subcommand are unchanged.
- The dashboard has a branded redesign: a compact block-mark tile derived from the SUTRA logo with `SUTRA` and `sutra alive`, a qualified brand promise that is hidden whole rather than clipped when narrow, a separate tiered status strip, semantic success/warning/error tokens with non-colour cues, light/auto/ANSI/mono themes, `--ascii` glyph fallback, and a flat labelled `--accessible` linear report for screen readers and pipes. Wide terminals cap the content measure at 112 columns. Muted text is brightened to `#8E89A6` (5.14:1 on the indigo field) and all dark/light true-colour and 256-colour tokens meet WCAG AA 4.5:1.
- The footer is tiered so `? keys` and `q quit` stay visible at 40 columns and above, restoring `m`/`r` and panel-specific selection hints at larger widths, while a hidden side rail shows the current panel position in the content title.
- Doctor opens with an immediate static "Running Doctor…" working state, runs its checks in a background thread with `Esc` cancel, formats TUI-native per-client verdicts (working, needs attention, not detected, not installed, failed) with wrapped detail text, and never reports "All probed clients are healthy" beside partial rows. A `--dry-run` badge is shown in the status strip, and mode picker/panel copy marks the current mode and wraps descriptions.

### Changed

- The Dashboard hero now has distinct fresh-install ("Welcome to SUTRA"), waiting-for-first-rewrite, log-unreadable and low-balanced-savings states, one dominant saved figure with the source honesty line and labelled 4 B/token estimate, and no duplicated slogan or Quick keys line. Help is reorganised with complete keys, panels, limits, data sources and display flags.
- Settings places the read-only Paths section near the top, marks the panel read-only except the Mode action, keeps all rows navigable, and shows the localhost telemetry default rather than "configured" unless `SUTRA_TELEMETRY_ENDPOINT` is actually set.
- `--plain` prints data panels without interactive key/shortcut hints; `--json` adds `next_steps` and an explicit not-run `doctor` object while keeping redaction and existing keys.

### Fixed

- POSIX key decoding now reads full CSI/SS3 sequences: `PgUp`/`PgDn`, `Home`/`End` (including `OH`/`OF` and modifier variants) scroll instead of being misread as Escape and quitting the dashboard. Unrecognised escape sequences are ignored; `Esc` cancels a picker/prompt, returns from Help to the previous panel, and no longer quits outside a picker (`q` or `Ctrl-C` quits).
- Unreadable or corrupt savings logs are surfaced as an error with the `sutra stats` check in Dashboard, Savings, status and Next steps instead of claiming "no savings recorded yet" or telling the user to use an agent; `--json` keeps the `unreadable_files` list.
- Disabled guidance now matches the blocking source: a mode file set to `off` points to `m` / `sutra mode balanced`, `SUTRA_MODE=off` points to the environment override, and only `SUTRA_ENABLED=0` uses the `SUTRA_ENABLED` wording. An invalid store path (regular file, non-directory or unwritable parent) is reported unavailable with the reason instead of healthy "enabled on" / "not created yet"; near-quota and disabled store states are explicit, and off-mode totals are marked historical.
- Terminal resize redraws and clears the screen immediately without a key press; long prose wraps at word boundaries with a hanging indent and overflow cues instead of clipping mid-word or mid-number; terminals below 40×12 show a sized "Terminal too small" fallback instead of wrapping a clamped 40-column frame.
- Host counts are consistent: a shared OpenCode plugin is labelled as OpenChamber not detected and is not counted as configured; boolean status fields use `yes`/`no` consistently; Hosts names the 7-host supported scope.
- Doctor raw ASCII report borders no longer leak into the TUI frame; unreadable log files and errors show exact checks; the `sutra --help` text is a concise usage block with examples instead of a reflowed docstring.

## 0.1.4 - 2026-12-24

### Added

- Uniform agent policy on every supported host: while SUTRA is active, Hermes, OpenCode/OpenChamber, OpenClaw, DeepSeek Harness, Claude Code, Codex CLI, the forwarding proxy, CLI and MCP deliver the same bounded `SUTRA cost policy` text once. The default `compact` variant uses the lean text for balanced and the tiny text for aggressive/beast; `SUTRA_POLICY_VARIANT=standard|lean|tiny|compact` and `SUTRA_POLICY=off|balanced|aggressive` remain explicit overrides. Claude Code and Codex installers add the `SessionStart` hook by default, OpenClaw writes the conversation-access manifest contract, and uninstall removes them. `SUTRA_ENABLED=0`, `SUTRA_MODE=off` and `SUTRA_POLICY=off` stay silent and byte-identical. On `opencode-go/deepseek-v4.1-flash` (one model), adding the compact policy on top of active compression lowered provider-reported list cost by 26.4% for balanced+lean and 24.1% for aggressive+tiny over a 20-task synthetic suite, and by 18.4% on 10 held-out tasks (80/80 checks both arms); combined dev+held-out was 100/100 vs 99/100 checks and −20.9% total list cost (task-cluster 95% CI [−$0.000603, −$0.000078]). These are single-model, synthetic-workload results, not a general billing forecast. Execution guidance shares efficiency intent with Caveman (terse brevity) and Ponytail (minimal-code reuse ladder); no third-party code is included.
- The `sutra-agent` platform wheel now bundles the required native Rust extensions (`core_rs`, `engine_rs`, `language_rs`, `parsers_rs`) built with `setuptools-rust`; the duplicate Python hot-path implementations and `SUTRA_RUST_*` switches are removed. There is no `[native]` extra and no separate `sutra-agent-native-*` distribution. The sdist carries the Rust workspace and requires `cargo` when building from source, with a clear error when missing; prebuilt platform wheels install without Rust.

### Changed

- Documentation is organized into topic subfolders (`guides/`, `reference/`, `architecture/`, `integrations/`, `development/`) with `docs/README.md` as the index; relative links, code references and workflow paths are updated.

### Fixed

- OpenCode 1.19.6 also calls the plugin's `setup()` with its V1 context (no session hook) while loading; the generated plugin now switches to V2 policy delivery only after the V2 `session.hook("context")` carrier is registered, so `experimental.chat.system.transform` continues to deliver the default-on cost policy exactly once on every main request. Previously only the first (title-generator) request received the policy.
- The OpenClaw installer now writes `plugins.entries.sutra.hooks.allowConversationAccess: true` in the host config, which OpenClaw 2026.12.4 requires for a non-bundled plugin's `before_prompt_build` prompt hook; `sutra doctor --client openclaw` checks the permission and `sutra uninstall --client openclaw` removes the entry it wrote. Previously the policy carrier was silent on a live OpenClaw install even though tool-result compression worked.
- When an OpenChamber / OpenCode v2 `context` request has no system message, the generated plugin now inserts the cost-policy system message with content blocks (`[{type: "text", text}]`) instead of a bare string. The v2 server maps message content as an array, so the bare string failed request preparation before any model call; the policy is now delivered once and the live session completes.
- `sutra install --client hermes` now copies the required native extension packages (`core_rs`, `engine_rs`, `language_rs`, `parsers_rs`) into the Hermes plugin under `rust/`; Hermes loads the plugin in its own isolated interpreter, so the copied tool stage previously failed open without them. `sutra doctor --client hermes` compares the copied native files as part of the deployment check.

## 0.1.2 - 2026-12-23

### Added

- Native OpenChamber support: `sutra install --client openchamber`, `sutra uninstall --client openchamber` and `sutra doctor --client openchamber` use the OpenCode adapter, while `sutra detect` and auto-detection add an `openchamber` row from the `openchamber` executable or the OpenChamber config directory (`~/.config/openchamber`, overridable with `OPENCHAMBER_DATA_DIR` or `OPENCHAMBER_CONFIG_DIR`), including the shared installed plugin. OpenChamber 2.11.1 runs a bundled OpenCode v2 (2.6.6) server over the same global OpenCode config tree, so `<config>/opencode/plugins/sutra.js` and the `mcp.sutra` entry serve both. `docs/guides/automatic-install.md`, `docs/integrations/integrations.md`, `docs/integrations/host-validation.md`, `docs/guides/faq.md`, `docs/guides/upgrade-and-uninstall.md`, `docs/guides/universal-integration.md` and `README.md` document the install, detection, doctor checks and live evidence.
- Live isolated OpenChamber 2.11.1 / OpenCode v2 2.6.6 verification (managed `OPENCODE_CONFIG`, isolated HOME/XDG, scripted provider, real `shell` tool) on the 43,719-byte fixture: balanced 3,251 B (92.56% saved), aggressive and beast 1,202 B (97.25%), marker + id, clue hidden, direct `sutra_restore` returned 781 B `status: ok` with the clue, exact 43,719-byte restore matched the fixture SHA-256; the V2 `context` hook shortened the model request to 2,978 B (93.19%) with a restorable marker; `SUTRA_ENABLED=0` left 43,719 B unchanged with no marker. Install was idempotent and uninstall preserved a JSONC comment and an existing `opencode-mem@3.1.1` entry.

### Changed

- README top logo now uses `public/logo/sutra-logo-v2.png` (1024 × 1024 white SUTRA block mark on the `#07080d` tile), a fresh URL so PyPI's image proxy and GitHub fetch the block mark instead of the cached earlier crest. `public/logo/` adds the vector master `sutra-logo.svg` and an asset note, and `docs/development/release.md` records that PyPI has no separate project-icon upload, takes the logo from the README long description (which updates with each release), and caches images by URL so a changed logo needs a fresh filename. `tests/test_readme_logo.py` pins the absolute URL, alt text and block-mark PNG/SVG assets.
- `SUTRA_MODE=off` and the persisted `sutra mode off` are now a full disable identical to `SUTRA_ENABLED=0`: every host adapter, CLI command, MCP tool, proxy and request stage returns input unchanged with no marker, store write, stats record or prompt/request edit, while `sutra restore`, `sutra stats`, `sutra doctor`, `sutra mode` and setup keep working and previously stored entries still restore. Explicit legacy `SUTRA_SEARCH=off` remains the search-only opt-out and keeps base compression. Active mode preview budgets are unchanged, and the generated/deterministic benchmark harness now treats `off` as a true raw-passthrough baseline.
- Active modes now use smaller default plain-text result previews: `head_bytes`/`tail_bytes` default to 6144/3072 in `balanced`, 4096/2048 in `aggressive` and 3072/1536 in `beast` (the `off` table values are unused because off performs no compression; explicit `SUTRA_HEAD_BYTES`/`SUTRA_TAIL_BYTES` still override). Protected diffs, JSON shapes, tracebacks and tool schemas are untouched, and every elided preview still carries its exact recovery marker. The request-stage `keep_last` windows are 4/3/2 messages in balanced/aggressive/beast so older assistant replies can be compacted while the newest tool result and user prompt stay untouched.
- On the deterministic six-workload four-turn coding matrix, content tokens saved vs off are now 70.75% `balanced` (rich 70.49%), 74.16% `aggressive` (rich 73.89%) and 76.08% `beast` (rich 75.81%), up from 64.17% / 64.69% / 70.39%; TypeScript remains the protected floor at 63.78% / 66.85% / 68.61% because its JSON object and array stay shape-valid. All 24 turn requests per mode retain 62/62 recoverable facts (0 unrecoverable; 54/62 directly visible balanced, 49/62 aggressive and beast), 0 structural violations, 18/18 exact prefix transitions, 6/6 non-frozen idempotent turns and exact marker restores (96/96 balanced, 115/115 aggressive, 127/127 beast; encrypted v2 store, 0 plaintext hits).
- The eight-session recorded Hermes full-prompt measurement now saves 70.34% / 71.59% / 71.89% of content tokens and 66.10% / 67.29% / 67.57% of rich tokens for balanced/aggressive/beast, with 336/336, 342/342 and 349/349 fresh preview restores exact, 8/8 instruction previews exact, 8/8 sessions idempotent, and the protected tail, user messages, protocol fields and schema contract unchanged. The deterministic eight-fixture set now measures 1,626,501 -> 684,740 bytes (57.9%) and 585,977 -> 239,629 `o200k_base` tokens (59.1%); the six compressible fixtures save 95.4% of both while the protected patch and JSON array remain at 0% and cap the suite at 60.7% / 61.9%.
- Added `bench/six_workload_eval.py` and `bench/six_workloads.py` so the synthetic six-workload four-turn coding matrix is reproducible from the repository (`python3 bench/six_workload_eval.py --out /tmp/six-workloads`, using `bench/requirements.txt`); README, `docs/development/benchmark.md`, `docs/reference/modes.md`, `docs/reference/configuration.md`, `docs/guides/faq.md`, `docs/architecture/hybrid-optimizer-design.md` and `docs/architecture/architecture.md` record the updated defaults and measured numbers.
- `sutra-tui` now opens with a **Savings at a glance** hero on the Dashboard showing measured saved bytes, percent smaller, before-to-after totals, rewrite counts, request-stage savings, a block bar and a clearly labelled 4 B/token estimate (not provider billing), followed by a dynamic **Next steps** block derived from real state (disabled, no hosts, no records, unreadable logs, store off or near quota, balanced mode with low savings, or all good with quick keys). The Savings panel presents the combined story with before/after bars, top rule and top tool, by-rule and by-tool share percentages, a request-stage headline with per-mode bars, and a get-started empty state while keeping log notes, latency and span details subordinate. Narrow terminals hide the panel list below 52 columns and use a 14-column list below 96 columns; section headings and bars use the brass accent, and the status line includes measured savings. Palette constants, panels, keys, exact width/height guarantees, redaction and `--plain`/`--json`/`--no-color`/`--dry-run` contracts are unchanged; `docs/reference/tui.md` and the Help panel describe the views, guidance rules and honest data-source limits.

### Fixed

- DeepSeek Harness installs and doctor checks now distinguish preset-bearing profiles from headless/preset-free profiles: `sutra install --client dsh` composes the bundle inside an agent preset when the profile declares presets (for example `web` or desktop) and warns if none is editable, while headless profiles (`--from-default-profile headless`, `acp`, `sdk`) report profile-level wiring without a misleading preset warning and install summary `dsh=installed, restart needed`. `sutra doctor --client dsh` reports `preset=profile-level` and passes for a current+attached headless bundle once the seam log has a saved result, while preset profiles still report `preset=missing` and fail when no preset composes the bundle. The host bundle now resolves its recovery store and `stats.jsonl` from `DSH_HOME` the same way the Python adapter and doctor do (`$DSH_HOME/sutra`, fallback `~/.dsh/sutra`), so custom `DSH_HOME` installs save where doctor reads and normal restore paths work. `docs/guides/automatic-install.md`, `docs/integrations/integrations.md`, `docs/integrations/host-validation.md`, `docs/guides/universal-integration.md`, `README.md`, `tests/test_dsh_plugin.py` and `tests/test_installer_dsh.py` record the semantics and regressions.
- `sutra detect` now names OpenClaw's 2026.12.4 `agentToolResultMiddleware`/`tool_result_persist`/`message_sending` plugin and sibling manifest/contracts instead of the stale `after_tool_call`/`message_sending` text.
- OpenCode v2 in OpenChamber now exposes the plugin's `sutra_restore` tool directly: OpenCode 2.6.6 treats a custom tool without explicit options as Code Mode-only, so the plugin registers `sutra_restore` with `options: { codemode: false }`. The V2 `execute.after` hook keeps handling both `result.output` strings and `result.content` text blocks, and `session.hook("context")` handles the V2 AI-message tool-result shapes; V1 OpenCode 1.19.6 behavior is unchanged. `sutra doctor --client opencode` and `--client openchamber` now execute the V1 and V2 hook/message shapes against the real CLI, check the direct-tool option, and report OpenChamber host evidence for the OpenChamber client.
- OpenClaw 2026.12.4 now trims tool results again: the generated plugin registers `agentToolResultMiddleware` (async pre-model transform) with a synchronous `tool_result_persist` fallback, ships a sibling `openclaw.plugin.json` manifest declaring `contracts.tools` and `contracts.agentToolResultMiddleware`, and registers `sutra_restore` as a direct-only factory tool with the host's `parameters` schema and `execute(toolCallId, params, signal, onUpdate)` signature; `after_tool_call` stays for call-argument recording because 2026.12.4 treats it as observation-only and its return value does not reach the same-turn request. On an isolated scripted-provider run with the real `exec` tool, a 43,718-byte tool result reached the model at 3,250 bytes in balanced (92.57% saved) and 1,202 bytes in aggressive and beast (97.25%), with marker and id, the clue hidden and recovered through host `sutra_restore` (781 B, `status: ok`), paged MCP restore byte-identical (SHA-256 matched), and `SUTRA_ENABLED=0` and plugin-disabled controls unchanged at 31,965 B (host cap, no marker). `docs/integrations/host-validation.md`, `docs/guides/automatic-install.md`, `docs/integrations/integrations.md`, `docs/guides/universal-integration.md`, `docs/guides/faq.md`, `docs/architecture/architecture.md` and `docs/guides/upgrade-and-uninstall.md` record the fix, manifest and updated OpenClaw status.
- `sutra install --client claude` now places the MCP server name before `-e` when calling `claude mcp add` (`claude mcp add --scope user --transport stdio sutra -e SUTRA_RESTORE_UNSCOPED=1 -- <python> -m sutra.mcp`). Claude Code 2.1.330 parses `-e` as variadic and rejected the previous order with `Invalid environment variable format: sutra`, then rolled back the hook; install, `sutra doctor --client claude` and `sutra uninstall --client claude` were verified end to end on 2.1.330. `docs/guides/automatic-install.md` records the corrected command.
- `docs/integrations/host-validation.md` records the 2026-12-22 multi-host validation on 0.1.1 (`ac4f57e`): OpenCode 1.19.6, Claude Code 2.1.330, Codex CLI 0.179.0, DeepSeek Harness 0.2.2-rc.5, Hermes 1.0.8, OpenClaw 2026.12.4 (trim unproven at that commit; fixed by the change above) and OpenThunder 0.5.8 (MCP server only, not an MCP client); it notes that `SUTRA_MODE=off` is now a full disable identical to `SUTRA_ENABLED=0`, and that the earlier Hermes `SUTRA_MODE=off` 18,931 B row records pre-fix behavior. `docs/integrations/integrations.md` notes the Claude Code 2.1.330 verification.
- Request-stage marker scanning now recognises every valid engine marker, including markers with a maximum-length JSON field pointer or multibyte pointer text, by bounding the character prefilter to the marker byte limit and measuring marker size in UTF-8 bytes; an already-recoverable result is no longer treated as unmarked and re-previewed.
- Repeat-collapse hints now quote an inclusive line range matching `mode="lines"` (`end = start + count - 1`) in the Python engine, the Rust core and `docs/reference/recovery.md`; previously the hint asked for one extra line. `docs/reference/recovery.md` also drops duplicated work-bound bullets.
- `sutra_restore` treats numeric arguments that overflow integer conversion (such as JSON `1e400` parsed as infinity) as absent and falls back to the defaults instead of returning an internal overflow error.
- DeepSeek Harness preset detection now validates bundle names and package-relative patch paths through the shared relative-path guard, rejecting Windows drive, rooted and backslash-traversal paths and NUL bytes so malformed profile metadata cannot escape `node_modules` or raise during inspection.

## 0.1.1 - 2026-12-21

### Changed

- README Results and `docs/development/benchmark.md` now record the deterministic six-workload four-turn coding matrix (balanced 64.17% content tokens saved, aggressive 64.69%, beast 70.39%; TypeScript 58.26% balanced / 58.28% aggressive due to protected JSON objects and arrays) and the protected-fixture savings ceiling for the eight-fixture suite: the patch and JSON array hold 638,977 of 1,626,501 bytes and 223,041 of 585,977 tokens, so even zeroing every other fixture would cap savings at 60.7% bytes / 61.9% tokens; the six compressible fixtures save 94.4% / 94.0%.
- SUTRA is now released under the Apache License, Version 2.0, replacing the MIT License. The repository `LICENSE` and `NOTICE`, package metadata, Rust crate manifests, packaging checks and public documentation now declare `Apache-2.0`.
- `balanced` now applies a 4,096-byte adaptive result cap to test- and log-shaped text, so a log or test transcript between 4 KiB and the configured `SUTRA_MAX_BYTES` threshold is shortened with the same recoverable head/tail preview and marker as the deeper modes. `aggressive` and `beast` keep their 2,048-byte cap, `off` and legacy `SUTRA_SEARCH` installs keep their historical thresholds, and JSON, diffs, tracebacks and ordinary prose are unaffected. The Node binding now declines balanced test/log-shaped payloads to the Python seam so the adaptive cap is applied identically on both paths. On the deterministic fixture set this lifts test-run byte savings from 81.4% to 96.8% and build-log from 94.5% to 99.0%, and the set now measures 585,977 -> 244,852 `o200k_base` tokens (-58.2%); a bounded single-turn live deploy-log check on `opencode-go/deepseek-v4.1-flash` cut provider prompt tokens 17,267 -> 1,680 (-90.3%) with 1/1 correct in both arms, exact log restore and all required facts visible.
- The TUI dashboard headline now reads `SUTRA — cut your coding agent's token costs by 60–90% on measured workloads`, replacing the retired `Less output. More signal.` tagline. The header and dashboard summary use the same qualified wording.
- The benchmark workflow uploads results as workflow artifacts instead of deploying a `gh-pages` branch; the orphaned benchmark page template and branch are removed.

### Fixed

- CLI install, status and detect tests in `tests/test_cli_main.py` now isolate `HOME` and the XDG config/data/cache directories per test, so they do not read a developer machine's real OpenCode or other host configuration and pass in both clean and configured environments.
- Tool-stage compression now covers more real log and table shapes without changing the recovery contract: verbose passing `go test` runs are summarized by the Go test parser, the ESLint detector ignores source files that merely mention a rule id and error text (such as an `eslint-disable` comment), and the tabular parser preserves a leading shell command and trailing footer lines around a psql-style pipe table while compressing only its rows.
- `sutra status` prints a `dsh:` row using DeepSeek Harness fields (`status`, `profile`, `copy`, `attached`, `preset`) instead of formatting it as an OpenCode row, and counts a passing DeepSeek Harness check as configured.
- `sutra mode <name> --json` and `sutra mode --clear --json` emit one JSON document instead of plain text, with the resolved state plus `action` and the `written` or `cleared` path; `sutra mode --json` keeps its existing payload.
- `sutra uninstall --client claude` removes SUTRA's `sutra` user-scope MCP entry from `.claude.json` directly when `claude` is absent or `claude mcp remove` fails, preserving unrelated config and writing a timestamped backup.
- `docs/reference/configuration.md` documents `SUTRA_IMPACT`, `SUTRA_IMPACT_DIR`, `SUTRA_IMPACT_HOSTS`, `SUTRA_OPENCODE_CONFIG` and `SUTRA_PYTHONPATH`; the mode, telemetry, FAQ and uninstall docs describe the user-visible behavior above.
- OpenCode installs validate an explicit `--config` path and parse the JSONC config before writing the generated plugin. A missing path or malformed JSONC now fails with an accurate error and leaves no plugin behind, and a config write failure rolls back a newly written or updated plugin.
- DeepSeek Harness uninstall removes SUTRA-owned artifacts (bundle, profile dependency and preset entry) without requiring the `dsh` binary; install warns when the profile has no `cordis.patch.yml` instead of implying the preset was wired, backs up SUTRA-owned files it edits, and rolls back the copied bundle and any partial profile dependency when `dsh plugin add` fails.
- Codex uninstall removes SUTRA's `[mcp_servers.sutra]` table and subtable from `config.toml` directly when the `codex` binary is absent, preserving comments and unrelated tables instead of exiting 0 with the MCP entry left behind.
- `sutra setup --dry-run` prints a truthful preview summary (`would configure` or `skipped`) without running a doctor failure report for uninstalled state.
- `sutra detect` and the default `sutra doctor` list DeepSeek Harness alongside the other automatic clients; detection and install auto-detection agree for Claude Code settings and OpenClaw configs.
- Docs now describe OpenClaw's actual `before_tool_call`/`after_tool_call`/`message_sending` plugin hooks, keep OpenClaw `plugins.allow` on uninstall, record DSH in the shipped matrix, and describe SUTRA's own backups accurately.
- README and docs: the dead GitHub Pages benchmark link is replaced with links to `docs/development/benchmark.md` and `docs/development/ab-benchmark.md`; current-version examples in the diagnostics, telemetry, rust-engine and versioning docs read `0.1.0` and the current release line is `0.1.x`; the architecture overview drops the retired tagline.
- `docs/reference/store.md` and `docs/reference/configuration.md` now document the real store defaults (128 MiB total, 32 MiB per entry, 2,000 entries, 168 h TTL), `SUTRA_STORE` instead of `SUTRA_STORE_ENABLED`, and configuration resolution as environment variables with validation fallback to defaults (no application config override); mode precedence is `SUTRA_MODE`, persisted mode file, legacy `SUTRA_SEARCH`, then `balanced`.
- Dependency wording in the pull request template, README/docs and `scripts/check_github_config.py` now states the single runtime dependency `cryptography>=46` instead of claiming none.
- README subtitle adds the measured-workloads qualifier and says SUTRA restores removed previews byte-for-byte, since preserve-gated wording compaction is lossy by design.
- `docs/guides/troubleshooting.md` adds a platform note for Intel macOS and 32-bit Windows, where `cryptography 51.0.1` publishes no wheel, and the README install section links to it.
- `docs/development/repository-settings.md` records the verified 2026-12-18 GitHub state (15 topics, discussions enabled, homepage URL, `pypi`/`testpypi` environments present without protection rules, 147 SBOM packages) and makes protecting the release environments the administrator action.
- `docs/reference/capability-matrix.md` and `.json` are regenerated from `scripts/gen_capability_matrix.py` with refreshed line anchors and a note that file and symbol names are the stable evidence. Counts are unchanged: 37 capabilities × 10 surfaces = 370 cells (188 full, 122 partial, 60 missing, 0 unverified).

## 0.1.0 - 2026-12-18

### Added

- Cache-aware request prefix ledger (`cache_state.py`): normalizes OpenAI/DeepSeek/Anthropic/Google and proxy/metrics usage shapes and keeps a bounded in-memory ledger keyed by `(provider, model, session_id)` with TTL (`SUTRA_CACHE_TTL_SECONDS`, default 3600, `0` disables freezing), entry and byte bounds (`SUTRA_CACHE_MAX_ENTRIES`, `SUTRA_CACHE_MAX_BYTES`), raw-prefix digest and transformed prefix snapshot. Hermes `llm_request`/`post_api_request` and the HTTP proxy (session keys from non-auth allowlisted headers only) replay a matching warm prefix byte-for-byte and optimize only appended messages; cold-miss observation, TTL expiry, new session/model/provider, mode/config change or raw-prefix mismatch refreshes the freeze epoch for one full pass. The ledger is memory-only, logs no content, never reads credentials and fails open. The hybrid cache guard now charges the invalidation penalty once on the final combined candidate (including initial `prompt.prepare` tool-result trims) instead of per layer, so combined savings are accepted when they beat one penalty; the cold/no-cache path is unchanged. Default `keep_last` still governs new-content compression; lowering `SUTRA_PROMPT_KEEP_LAST` is an explicit opt-in trade-off.

- Store encryption at rest (`store.py`, `store_crypto.py`): retained originals are AES-256-GCM ciphertext under a per-store sibling keyring (`sutra-store.key`, `0600`, override `SUTRA_STORE_KEY_FILE`) with multi-key rotation (`Store.rotate_key`/`Store.rewrap`). The 32-byte record header and AAD bind entry id, plaintext length and SHA-256; tampering or a wrong/missing key fails closed with no plaintext and no new plaintext writes. Legacy v1 plaintext entries stay readable and migrate lazily with crash-window completion; key loss loses cache entries, metadata (size/hash/tool/session) stays plaintext, and old plaintext backups are not erased. Runtime dependency: `cryptography>=46`. Native `sutra-store`/`sutra-node` implement the same format with RustCrypto `aes-gcm` and bump `processResultArity` to 21; host plugins refuse older bindings and fall back to the encrypted Python store. CI audits runtime dependencies and `verify_dist.py` allows exactly the expected requirement.
- Request-wide hybrid cost optimizer (`hybrid.py`, `prose.py`): one deterministic controller composes existing recoverable tool-result trimming with preserve-gated compaction of system/developer instructions (including nested text blocks), top-level and nested tool-schema descriptions (schema structure, names, types, enums, defaults and required fields unchanged), older assistant history (recoverable previews when retained, including short and medium replies), an additional recoverable `tool_history` layer for older tool results beyond the request-stage message cap, memory entries and conditional terse-output/minimal-code policy guidance. It uses a weighted token-cost model covering uncached input, cached input, cache writes, output, restores and retries, charges cache-invalidation penalties for cached-prefix rewrites, and reports combined savings as the actual baseline-to-final request delta, not summed percentages, and refuses a final candidate unless the combined weighted objective including output benefit and cache penalties beats the baseline.
- `HybridPolicy` mode pressure in `mode_policy.py` for `balanced`, `aggressive` and `beast`; `off` and legacy `SUTRA_SEARCH` installs keep the new stage disabled. No `greedy` mode was added.
- Host integration: Hermes `llm_request` and the HTTP proxy now run the hybrid controller; new `sutra optimize-request` CLI entry point; OpenCode's `shorten-results` gains an additive opt-in `spoken_texts` extension for assistant/system spoken text (enabled by `SUTRA_OPENCODE_SPOKEN_TEXT=1`, off by default) while preserving the existing payload and output shapes.
- Agent policy now includes terse-output and minimal-code/YAGNI guidance, compacted to 1,957/2,410 characters (406/498 `o200k_base` tokens) for balanced/aggressive while preserving the safety floor.
- Recoverable preview and marker hardening for the request-wide hybrid optimizer: cited long lines use bounded citation-window excerpts that keep cited token spans whole; cited lines are capped per mode (24/24/32) and closed cited fences are kept whole up to the mode fence cap or replaced by a bounded syntactically closed excerpt (unclosed cited fences refuse safely); already-previewed older assistant and tool messages can be re-previewed at the active mode's budgets while preserving existing markers exactly and without a new store write; top-level system/instructions and system/developer text get a recoverable line-based preview keeping head/tail lines, headings/directive lines within the mode budget and complete small fences before falling back to preserve-gated prose; host-retainer ids are keyed with a per-store secret so they are stable on this install while engine ids remain content-addressed truncated SHA-256 hashes.
- Combined preview header: a fresh preview with one host marker folds the notice and marker into one line (`[sutra: request copy · id="su_…" sutra_restore]`, 79 bytes / 33 `o200k_base` tokens with the benchmark placeholder id instead of 111 bytes / 42 tokens as two lines; instruction form `[sutra: request copy · instructions; id="su_…" sutra_restore]`, 93 bytes / 35 tokens instead of 125 bytes / 44 tokens). The `[sutra: request copy ·` prefix, `su_` plus 32 lowercase hex id grammar, `sutra_restore` pointer, exact byte recovery, preview body selection and existing recovery marker lines are unchanged; older separate notice and marker forms remain recognised, and a second pass is idempotent. Duplicate pointer payloads are also skipped on re-detection so repeated-result pointers cannot be re-collapsed on a second pass.
- Compact preview notices and request-stage host/duplicate markers while preserving the `[sutra: request copy ·` prefix, `su_` plus 32 lowercase hex id grammar and `sutra_restore` pointer; old marker and preview-notice forms remain recognised. With the benchmark placeholder id the host marker is 70 bytes instead of about 140 (47 → 32 `o200k_base` tokens), the duplicate marker drops from 55 to 39 tokens, the preview notice from 17 to 10, the history preview notice from 23 to 10, the instruction notice from 18 to 12, the prompt-removal notice from 42 to 17 and the repeat-collapse notice from 67 to 20. Later-text citation checks for older history now read only later spoken user and assistant text, excluding later tool results and assistant tool-call arguments. Active-mode hybrid profiles rebalance history, extra-tool, instruction and description caps, and re-preview settles idempotently across mode budgets.
- Deterministic combined-stack benchmark `bench/hybrid_stack.py`: on the updated synthetic 143,459-byte request with verbose instructions, nested tool-schema descriptions, older assistant history including cited and already-previewed turns, older tool results beyond the request-stage cap, a single-line cited result, an oversized cited fence, memory and a protected task, JSON-serialized bytes fell to 9,695 (93.242%) balanced, 9,639 (93.281%) aggressive and 8,952 (93.760%) beast while `o200k_base` tokens fell from 30,688 to 2,869 (90.651%) balanced, 2,869 (90.651%) aggressive and 2,720 (91.137%) beast, with schema-structure/user/fence/citation checks verified and 24/24 marker recoveries exact. Token counts can vary by a few tokens between environments because keyed host-retainer marker ids differ per SUTRA store (the fixture normalizes them to a fixed same-length placeholder for token counting; byte and recovery checks use real ids). Full-prompt aggregate measurement over eight recorded Hermes sessions with host system prompts and tool catalogs (deterministic `o200k_base`; not provider billing or live task-quality evidence): baseline content 393,028 / rich 418,184 tokens; content-only saved 68.74% balanced, 70.15% aggressive and 71.11% beast; rich saved 64.61% balanced, 65.93% aggressive and 66.83% beast; fresh preview restores exact 325/325 balanced, 331/331 aggressive and 336/336 beast with 0 mismatches and 0 missing; instruction restores 8/8 per mode; idempotent 8/8; user/keep_last/protocol/schema structure and order unchanged.
- Bounded live single-turn request-wide A/B check on `opencode-go/deepseek-v4.1-flash` (three small synthetic coding/context tasks, about 26 kB each, one request per mode, 12 primary calls plus 1 retry for a `max_tokens=300` truncation, 13 paid calls total): provider-reported prompt tokens `off` 22,042, `balanced` 5,377 (−75.6%), `aggressive` 3,422 (−84.5%), `beast` 4,131 (−81.3%); provider list cost $0.00345570 `off`, $0.00095835 `balanced` (−72.3%), $0.00077130 `aggressive` (−77.7%), $0.00083385 `beast` (−75.9%), total $0.00623677 including the retry. Correctness 12/12 task-mode cells after the retry; 7/7 recovery markers exact per active-mode cell; first calls reported 0 cached tokens and the retry 1,024. List prices from models.dev and OpenCode Go documentation retrieved 2026-12-17 (input $0.15/M, output $0.60/M, cache read $0.003/M); list cost is not subscription billing, one sample per synthetic task is not a statistical billing forecast, and multi-turn warm-cache behaviour was not measured by that single-turn check (see the four-turn pipeline check below).
- Realistic multi-turn pipeline live A/B check on `opencode-go/deepseek-v4.1-flash` (one deterministic four-turn coding conversation with large tool outputs, 16 calls = 4 turns × 4 modes, `max_tokens=900`, `reasoning_effort=low`, 2026-12-17 13:08–13:10 UTC off-peak): active arms compressed tool results through `core.process_text` with the encrypted v2 store then ran request-stage hybrid optimization with cache-ledger frozen-prefix replay; `off` sent raw tool results and uncompressed requests. Correctness 4/4 `off`, `balanced` and `beast`, 3/4 `aggressive` (one HTTP 200 empty-content response with `finish_reason=stop`, 389 completion/278 reasoning tokens; required facts and needles were visible in the outbound request). Provider prompt tokens 184,952 `off`, 61,139 `balanced` (−66.9%), 50,955 `aggressive` (−72.5%), 46,901 `beast` (−74.6%); provider list cost $0.01061235 `off`, $0.00404572 `balanced` (−61.9%), $0.00332347 `aggressive` (−68.7%), $0.00287754 `beast` (−72.9%). Previous outbound was an exact prefix of the next on every T1→T2/T2→T3/T3→T4 transition (100% preserved), T2→T3 cache hits 95.3% `aggressive` / 95.0% `beast`, 22/22 marker restores exact per active arm (7 encrypted v2 entries each, 0 plaintext needle hits), tool-stage bytes 208,061 → 75,334 `balanced` / 57,972 `aggressive` and `beast`, and `beast` kept both failure lines with the 2,048-byte adaptive cap. Off-peak list prices retrieved 2026-12-17 from DeepSeek V4.1 Flash and OpenCode Go docs (cached hit $0.003/M, cache miss $0.15/M, output $0.60/M; weekday peak ×2 01:00–04:00 and 06:00–10:00 UTC); provider `list_cost` matched computed rates every call, not subscription billing. Caveats: one synthetic four-turn conversation, one sample per turn, one model, one `aggressive` empty-content response, variable warm-cache/provider semantics, peak rates not exercised.
- Design specification `docs/architecture/hybrid-optimizer-design.md` and ADR 0003.

- An over-budget JSON document that is mostly indentation now comes back without it
  (`json-compact`): a 240-record document is 29,374 bytes pretty-printed and 23,132
  compact, so a document that was over the 24,576-byte cap fits it afterwards, with the
  same element count, keys and values, re-encoded with Python's default
  `(", ", ": ")` separators so a text search for `"id": 4` still finds it. Nothing is
  omitted, so no recovery id is quoted and the store is not touched. A rewrite that
  cannot honour the cap is never returned: a document whose strings alone exceed it
  (the 8,000-object array compacts to 206,890) keeps its original bytes and reports
  `json-kept`, and a document that cannot be re-encoded faithfully (`Infinity`,
  changed top-level type, not smaller) is left untouched the same way.

- The compression engine has a Rust core behind the same Python API. `rust/parsers-rs`
  scans a tool result for the 26 supported families in one pass (`parsers.find` 56.17 ms →
  2.26 ms on the 700-line regression payload), `rust/language-rs` runs the wording pass
  (`language.compress_text` 113.73 ms → 82.68 ms on 300 prose lines), `rust/engine-rs` answers
  `_looks_like_patch` (2.69 ms → 0.54 ms), `rust/core-rs` plans the middle-elision head and tail
  (`_elide_middle` 4.585 ms → 0.261 ms, `engine.compress` 16.04 ms → 10.19 ms on the same log),
  and the single-pass core renders one plan instead of compressing twice (`core.process_text`
  165.84 ms → 77.08 ms before the leaf ports, 37.44 ms after the scanner). Each port keeps a
  `SUTRA_RUST_*=0` switch and falls back to the Python implementation, the differential tests
  compare both paths byte for byte, and `docs/architecture/rust-engine.md` lists what runs where.

- `rust/sutra-node` exposes the same text core through N-API: `find`, `wordIn`, `parserOrder`,
  `looksLikePatch`, `compressText`, `compressToolDescription` and `compressLine` call the same
  Rust crates the Python extension uses, with no Python process in the path. `./scripts/build_node_binding.sh`
  builds it; `tests/test_node_binding.py` drives a real `node` process and compares every result
  with the Python API.

- `scripts/bench_rust_paths.py` measures the native and Python paths on five fixed workloads,
  each configuration in its own interpreter, and prints the ratio with its direction. Run it with
  `--runs 5`; the numbers above come from it.

- `docs/architecture/rust-engine.md` documents the crates, the switches, the measurement table and the one
  honest negative result (the `utf8` pilot is 1.2× slower through PyO3, so it stays unwired), and
  `docs/integrations/host-validation.md` states the three conditions a host-validation claim needs and what the
  suite already covers.

- `scripts/ab/mock_provider.py` serves an OpenAI-shaped stream that asks a host for one tool
  call and then answers, so a host's real session loop — tool execution, adapter hook, request
  assembly — can be exercised and recorded against the scripted provider. Every
  request is summarised to JSON Lines with each message's role, byte size and `[sutra:` flag;
  that record is what proves the adapter rewrote the result the host submitted. A scripted model
  makes no quality claim, and the guide says so beside the numbers.

- `sutra doctor --client dsh` now reports what the harness stage has actually done: it reads the
  seam's `stats.jsonl` and prints `stage=saved rewrites=N saved=… last=…`, or `stage=never` plus
  the problem `no tool result has been trimmed in this harness yet`. An attached bundle used to
  be indistinguishable from a working one — the preset defect behind #149 looked healthy.

- `sutra install --client dsh` wires DeepSeek Harness in one command: it writes the host bundle to `$DSH_HOME/sutra-host` (a `tools/post-execute` listener that trims an oversized tool result through `python -m sutra process-result`, plus an `mcpManager` registration of the recovery server) and attaches it with `dsh plugin --profile <profile> add`. `sutra doctor --client dsh` reports the copy and the profile entry.
- `sutra process-result` and `python -m sutra` give a host whose hook runs in
  another language one call to hand a whole content array to the same seam: JSON on
  stdin, JSON on stdout, non-text entries untouched, and a DeepSeek Harness plugin
  that uses it to replace only the blocks that changed.

- `SUTRA_PROMPT_MIN_SAVING_PERCENT` refuses a request rewrite that would remove less than the
  configured share of the request (default `0`, every trim allowed). A 2×2 `trace-deep` trial
  showed the treated arms removing 63 KB per session and still billing 50–52% more prompt
  tokens, because each extra restore turn re-sends the conversation and the rewritten prefix
  leaves the cache; the floor lets a host keep only the trims that pay for that move.

- A shortened request now leaves a durable, content-free record in
  `<stats>-request.jsonl` beside the savings log: the time, the mode, the host session, and the
  before, after and saved byte counts. `sutra stats` reports the aggregate and says when the log is
  empty, and the A/B runner attributes each record to the session that sent it — `request_rewrites`
  in a row's evidence now says the request stage actually ran, which the session transcript never
  could because it keeps the original tool result.

### Fixed
- Proxy request-stage previews retained for a request carrying a session header now
  carry that session's ownership, so session-scoped `sutra_restore` can restore
  them and a different session is denied; requests without a session header keep
  the previous unowned behavior. A payload reused by a second session records both
  owners without changing the content-keyed host id.
- The TypeScript `tsc` parser now requires a compiler-output shape (file-located or
  line-start diagnostics with compiler context) instead of matching any
  `error TS…` substring, so a TypeScript source file mentioning an error code in a
  comment or string keeps its source lines instead of collapsing to a diagnostic
  line. Real compiler output still uses `parser:tsc` and keeps its errors.
- The `go test` parser now collapses long passing output and keeps failing test
  names, values and nearby context instead of treating every `--- PASS` line as a
  summary; fallback mid-output salience also recognizes `--- FAIL:` lines.
- Mid-output log salience now recognizes common timestamp prefixes before
  `ERROR`/`CRITICAL`/`FATAL`/`PANIC`/`FAILED` levels (for example
  `2026-12-18T09:41:07Z CRITICAL …`) while keeping shape-rarity limits, so distinct
  timestamped failure lines survive in long deploy logs and restore exactly.
- The cache ledger drops expired rows from entry counts on trim, `stats()` and
  `len()` instead of leaving cleared rows counted until eviction.
- Documented that the cache ledger and frozen prefix are per-process in-memory
  state: restarting the host or proxy or using a fresh subprocess per turn loses
  frozen-prefix replay and cache-hit accounting and can cold-rewrite the prefix,
  while recovery stays exact.
- `beast` mode's adaptive result cap for test- and log-shaped text is now 2,048
  bytes, matching `aggressive`. At 1,024 bytes a long deploy log with two
  distinct failure lines could keep only the first; both now stay in the visible
  preview and restore byte-for-byte through the recovery marker.
- `sutra status` and `sutra doctor` now withhold credentials from what they print. A provider
  config value, a probe error or an MCP entry that carried a key, a token, a password, a
  bearer value, or a URL with a token in its userinfo or its query, reached the terminal
  verbatim — and that report is what a user pastes into a bug report. The diagnostic path now
  replaces the value with `[redacted]` at the printing boundary, keeping the prefix that names
  it (`sk-[redacted]`, `token=[redacted]`), so the report still says what kind of value was
  withheld. Paths, version strings, `host=127.0.0.1`, `reason=` sentences and booleans print
  unchanged, and `--json` output goes through the same redaction.

- The forwarding proxy now checks an upstream header name against the RFC 9110 token grammar
  and checks the reason phrase for control characters. It previously looked for control
  characters in the name and the value but accepted any other name, so an upstream answering
  with a name containing a space or a colon had those bytes relayed to the client, and a status
  line carrying a CR reached it as a second line. A field name outside the token grammar is now
  dropped like any other invalid field, and a phrase with a control character is replaced by the
  standard phrase for that status code (`http.client.responses`), so the client reads the same
  status without the injected text.

- OpenClaw: a plugin file written into the config tree was never loaded. OpenClaw only
  discovers a standalone file that the host config names in `plugins.load.paths` and allows in
  `plugins.allow`, the loader calls `require()`, and its plugin doctor refuses a tool registration
  without `contracts.tools`; `sutra install --client openclaw` now writes the config entries (and
  `sutra uninstall` removes them), the plugin is CommonJS, and the entry declares the contract.
  The plugin is discovered and enabled, but on OpenClaw 2026.11.6 its `after_tool_call` hook still
  does not fire on the host agent path, so the trim there remains unproven.


- A rewrite whose marker would cost at least the bytes it removed is now refused
  (`recovery-marker-cost-kept`): the marker is about 230 bytes, so a trim of 117 bytes
  left a slightly larger tool result carrying an id. The live harness log holds 19 such
  rewrites saving 2.2 KB in total, less than their markers cost.

- DeepSeek Harness: the host bundle read `decision.content` on an accepted `tools/post-execute` decision, which carries no content, so every model tool call passed through untrimmed; it now reads `result.content`. The entry is also composed inside the profile's agent preset, because the harness scopes tool events to the calling agent's scope chain — a profile-level copy loaded, reported `status=pass` and did nothing. Verified live: a 64,109-byte result reached the model as head + `[sutra: partial · 45,781 bytes elided (large output) · id=su_…]` + tail.

- The DeepSeek Harness bundle now declares `inject = ['tools']`. Cordis reads that map as
  service names, so the earlier `{ required: [...], optional: [...] }` asked for two services
  literally named "required" and "optional"; the plugin's fiber stayed `pending` and neither
  the tool stage nor the recovery server ever started. The recovery server is now read through
  the context store instead of being a hard dependency.

- The DeepSeek Harness bundle now records the directory it was installed from as its
  `PYTHONPATH`, so the seam runs the same code the installer came from. Left empty, the
  seam imported whatever `sutra` sat in site-packages — often an older release that
  answers "unknown command" for `process-result`, which the plugin can only read as
  "nothing to do": the tool stage installed, attached, reported healthy, and never trimmed.

### Changed

- README opening rebuilt as a skimmable overview: a saving headline, the one-sentence explanation of what SUTRA does, four proof tiles with the measurement basis beside each number, the four-turn before/after line, supported clients and install, and a method qualifier linking to Results. The earlier badges were replaced with plain links, the technical detail stays in `Why SUTRA` and `How it works`, `Install and quick start` is now `Install`, and `What SUTRA protects` is now `Does it break my agent?`. The evidence tables, numbers and contract details are unchanged.

- README, package metadata and mode/hybrid documentation now present the deterministic request-wide optimizer as the primary product surface, with hybrid profiles matching `HybridPolicy` in `mode_policy.py`, qualified fixture/aggregate and bounded live claims, and recoverable-preview and cache-guard behaviour.

- An elided middle now quotes the frame lines that occur nowhere else, up to 1,024
  bytes paid for out of the head's own budget. A 600-frame traceback keeps one
  `File "…", line N` that differs from its neighbours, so the frame naming the
  planted file reaches the model instead of being cut with the rest of the middle.
  Two `trace-deep` treatment runs with the quoted frame passed after three runs
  without it failed.

- The request preview keeps the lines a traceback makes interesting: numbers are
  blanked so repeated frames share one shape, and lines whose shape appears once
  are kept before the common ones. A 600-frame traceback now leads its preview
  with the one frame that names a different file instead of the first frames. On the
  40 × 12,000-byte fixture `balanced` removes 15.8%, `aggressive` 31.6% and `beast` 74.7%.

- A shortened result's notice now says that the middle of the body was removed and that
  `sutra_restore` with its id reads the original back, instead of only naming a marker. Two
  paired runs on `trace-deep` showed why: the identifying frame sat in the removed middle while
  the closing exception message stayed in the tail, and the agent answered from what it could
  still see. The preview's budget is unchanged.

- A shortened result's preview now keeps the lines that point at a failure — `Traceback`,
  `FAILED`, `ERROR`, a `…Error:` name, `File "…", line N`, `assert` — taken from the middle of the
  body up to 2,048 bytes and paid for out of the head's own budget, so the request does not grow
  while the preview says what broke.

- The proxy now shortens either request shape a host can send: a `POST` whose path ends in
  `/v1/messages` (Anthropic Messages) or `/chat/completions` (OpenAI Chat Completions). Because the
  match is on the suffix, a provider whose base URL carries a path — DeepSeek Harness sends
  `/provider/v1/chat/completions` — is rewritten too, which is what lets any host that accepts a
  base URL sit behind SUTRA. The answer's usage is mapped from either provider's bucket names
  (`prompt_tokens`/`completion_tokens`/`prompt_tokens_details.cached_tokens` as well as the
  Anthropic fields).

- Every mode now keeps a head and a tail beside a trimmed result's marker, and the size of that
  preview follows the mode: `1536`/`768` bytes in `balanced` and `aggressive`, `384`/`192` in
  `beast`. A marker-only `beast` trimmed 78.2% of the fixture but made a live session read the
  file twice; with the smaller preview the same task used 3 model calls and 86,999 whole-prompt
  tokens against 5 calls and 143,825 without SUTRA, and the fixture still removes 75.0%.

### Fixed

- A Claude Code `Read` result is trimmed in place. The result carries its text one level down, under `file.content`, and the seam only looked at the top-level keys of a dict, so the host's largest tool-result producer was never a candidate and the hook answered `{}` for every file read: a 26,001-byte traceback now leaves 10,401 bytes with a recovery id, the other `file` keys unchanged, and the caller's object untouched.
- `sutra install --client hermes` keeps the previous plugin in
  `<HERMES_HOME>/plugin-backups` instead of `sutra.bak-<stamp>` beside it. The backup was itself a
  plugin directory with the same manifest name, so the host could load the stale copy while
  `sutra doctor` compared the installed path and reported `copy=current`: the gateway then ran the
  previous build and every request-stage rewrite stayed invisible. A recorded live session now
  shows `request_rewrites: 1` and `request_saved_bytes: 3020` for the first time.
- The request-stage log keeps the whole session id, and the A/B runner matches a record whose id an
  older writer had shortened, so a rewrite is attributed to the session that sent it.

### Added

- The generated OpenCode plugin now shortens the tool results already inside a conversation before the provider call, through `experimental.chat.messages.transform` and `sutra shorten-results`; only a string whose original the store kept is replaced, and the hook fails open.
- `sutra proxy` now also counts what the provider charged: a `/v1/messages` answer's `usage` is read from JSON or from a stream's first event, its `cache_read_input_tokens` and `cache_creation_input_tokens` are mapped onto the counters' names, and an answer that reports no usage counts as not reported rather than as zero. The answer itself is relayed byte for byte — this is observation, not cache control.
- `sutra proxy` gives the request stage a boundary on hosts that expose only a base URL: Claude Code honours `ANTHROPIC_BASE_URL`, so the client can send `/v1/messages` through SUTRA, where older recoverable tool results are shortened before the request continues upstream. Credentials, the path, the query and the response are left alone, and any rewrite failure forwards the original body. Streaming answers, `HEAD`, `OPTIONS`, `PUT`, `PATCH` and `DELETE` are forwarded unchanged. The Messages-API shape is read as its own: a `tool_result` block inside a user message is shortened in place and a 121,474-byte body with two identical results came out at 3,559 bytes (97.1% removed) with `tool_use_id`, `is_error` and `cache_control` intact.
- `sutra doctor` compares the installed Hermes plugin with this package and reports `copy=stale` with the stages the installed copy does not declare, so a gateway running an older copy is no longer reported as healthy.
- The request stage is exercised through Hermes' own dispatch, not only through
  its admission check. `tests/test_hermes_dispatch.py` (opt-in:
  `SUTRA_TEST_HERMES_DISPATCH=1`, `SUTRA_HERMES_SRC=<checkout>`) starts a host
  plugin manager in a throwaway `HERMES_HOME`, lets it discover and load this
  repository's plugin, submits a request through `hermes_cli.middleware`, and
  asserts that 92,984 bytes go out as 3,297 with one marker whose stored copy is
  byte-identical, that a second submission comes back unchanged, and that the
  `post_api_request` hook records the usage it was handed.
- The request stage keeps a stable prefix and a bounded store under parallel
  sessions. A request already carrying the notice is returned unchanged, so a
  provider prefix cache is not invalidated by re-trimming, and two sessions
  retaining the same payload agree on one id. Retention now writes and enforces
  its budget as one critical section: six threads writing 3 KB payloads into a
  20,000-byte store stayed at or under both ceilings, where the unserialized
  version reached 27,171 bytes.
- `bench/replay_sessions.py` replays the host's own session store through the
  request stage, so the policy is measured on ordinary sessions and not only
  on saved or synthetic requests. It opens `state.db` read-only, rebuilds each
  conversation, and checks that every touched result restores byte for byte and
  every untouched message is unchanged. Two hundred sessions (9,086,662 bytes)
  lose 4.1% in balanced, 6.8% in aggressive and 13.3% in beast at a median of
  0.2 to 0.8 ms per conversation.
- `bench/replay_requests.py` replays request bodies a host saved before
  submission, so the stage is measured on recorded traffic as well as on a
  synthetic conversation. It reports bytes removed per mode and checks two
  safety properties on every file: each touched message still resolves to a
  byte-identical stored copy, and each untouched message is byte-identical to
  what was recorded. Twelve recorded Hermes request bodies (1,075,715 bytes, 197
  tool results) removed 1.1% / 4.3% / 12.8% in balanced / aggressive / beast at a
  median of 13–17 ms per call, with both checks passing; those results have a median
  size of 662 bytes, which is why the balanced 8 KiB threshold rarely fires on
  that corpus.
- The request stage now costs about a tenth of what it did: a 513,592-byte
  request with 40 recoverable results went from 207.6 ms to 21.7 ms median, with
  the same bytes removed. Dependency protection consults one suffix token set per
  request instead of scanning every candidate body per comparison, and the
  shared retention memo is guarded so concurrent sessions cannot corrupt it.
  `bench/request_stage.py` reproduces the measurement (bytes, median/p95 time,
  peak allocation, and a multi-thread run).


- `sutra stats` aggregates the durable savings log (`SUTRA_STATS_FILE` plus its
  rotated `.1` file) into rewrites, before/after bytes, saved bytes, partial and
  fail-open counts, and per-rule and per-tool breakdowns, with `--json` and
  `--file` for machine use and alternate logs. It says plainly that counters
  living in a host process (restores, request-stage rewrites, observed provider
  usage) are not visible to it, and a line that does not parse — or parses but
  carries a non-numeric value where a byte count belongs — is counted as
  unreadable instead of hiding the rest of the file or aborting the report
  (`tests/test_cli_stats.py`).
- Request-stage decisions are now counted per mode. `sutra.metrics_snapshot()`
  gained a `prompt` block with `requests`, `rewritten`, `unchanged`,
  `original_bytes`, `trimmed_bytes`, `saved_bytes` and a `by_mode` table, so the
  depth each mode reaches can be measured on real traffic rather than only on a
  fixture. A counter failure is swallowed: it never breaks the request.
- Request-stage trimming now protects what the conversation still depends on: a
  tool result that a later assistant or user message cites by its recovery id, or
  names through a distinctive token inside it (a path, a symbol, an id-like
  name), is treated as mandatory and left byte-identical in every mode. Ordinary
  words such as `error` do not qualify, so a noisy result merely mentioned in
  passing is still shortened. On one 48 KB request with two 20 KB results, naming
  the first in a later message leaves 26,893 bytes instead of 5,573 when neither
  is named (`tests/test_prompt.py`).
- Collapsing a repeated block payload keeps the payload's container: the pointer
  replaces the text, a block list stays a block list, and non-text blocks such as
  images stay where they were, so a request shape that expects blocks is never
  handed a bare string (`tests/test_prompt.py`).
- The request-stage caps now follow the mode: `balanced` trims 8 results per
  request above 8 KiB, `aggressive` 16 above 4 KiB, and `beast` 32 above 2 KiB
  with the preview dropped so a trimmed result becomes its marker alone. On one
  539 KB request those settings remove 15.8%, 31.7% and 78.2% of the bytes
  respectively (`tests/test_mode_policy.py`), and an explicit `SUTRA_PROMPT_*`
  variable still overrides the default of the mode in force.
- The Hermes `llm_request` stage can now shorten tool results SUTRA never produced.
  A host-produced result is written to the recovery store first and then
  trimmed against the id that write returned, so every removed byte stays
  restorable through `sutra_restore`; when the store declines, the result is
  sent byte-identical. `SUTRA_PROMPT_STORE_HOST=0` keeps the earlier
  behaviour of touching only results that already carry a marker.
- A tool result repeated in the older part of a request keeps its first copy and
  every later copy becomes a pointer quoting that copy's recovery id, so the
  redundant bytes leave without a second store write. Shortened and collapsed
  messages share the per-request `SUTRA_PROMPT_MAX_MESSAGES` budget.
- The request stage reads both payload shapes a host can send: `messages` for
  chat and Anthropic modes, `input` for Responses and Codex modes, where a tool
  result is a `function_call_output` item. A top-level system prompt (`system`,
  `instructions`) is never trimmed. On a 68 KB Responses request holding one
  large result and one repeat of it, the copy sent to the provider was 2.8 KB.
- The Hermes `post_api_request` hook is now observed: provider usage summaries
  are counted under `provider` in the stats snapshot, including cache-read and
  cache-write tokens when the provider reports them, and summaries that did not
  arrive are counted as unreported rather than as zero. This is measurement
  only — SUTRA sets no cache flag and asks for no cache behaviour it cannot
  control.
- Four optimization modes behind one switch: `SUTRA_MODE=off|balanced|aggressive|beast`.
  A mode selects the deterministic plans, bounded passes, combination depth and
  repeated-call reuse policy; `sutra mode` shows or persists the choice in
  `~/.sutra/mode`. `off` remains the default and keeps the existing head/tail
  compression and recovery path. The legacy `SUTRA_SEARCH` values still map to
  their previous policies.
- A single orchestrator now owns mode policy, plan ordering, candidate
  evaluation, SACE selection and the recorded decision. JSON documents and
  patches never enter the optimization layer.
- Wording gained adjacent repeated-word and exact repeated-sentence removal and
  a tool-description entry point. Everything still passes the exact
  protected-span check.
- The live-model A/B experiment now has explicit protocol versions. `v1` keeps
  the original frozen eight tasks and is the default for a live run; `v2` is
  the expanded 30-task corpus and is opt-in. Result rows and filenames carry the
  protocol, and `scripts/ab/report.py` prints it and refuses mixed or unlabelled
  evidence instead of silently aggregating different task sets. The prompt-contract
  was called.

### Changed

- `balanced` is now the default `SUTRA_MODE`. A normal installation obtains
  optimization by installing and optionally selecting a mode; no search,
  language, plan, reuse or budget variable is required. Existing installations
  keep the legacy `SUTRA_SEARCH`/`SUTRA_LANGUAGE` paths, and `SUTRA_MODE=off`
  preserves the previous no-optimization path.

- A rewrite is now returned only when the original is stored and the marker
  quotes its id. A disabled store, an over-quota entry, a failed write or a
  failed marker pass returns the original with a `recovery-*-kept` rule instead
  of an unrecoverable smaller result.
- Release verification now polls TestPyPI and PyPI for up to 20 minutes,
  logging each JSON-API and simple-index attempt and backing off from 10 to 60
  seconds. Index propagation no longer requires a manual rerun, while the
  checks still require the exact version and both built distribution files.
- The normal CI product-suite jobs install the `telemetry` extra and run
  CLI-level tests for dead, malformed, and hanging OTLP endpoints. Those tests
  prove compression still exits 0, emits one parseable JSON object, and writes
  no exporter noise.

### Fixed

- The A/B runner reads the session id from either stream and can run a single
  task. `hermes chat -q` prints `session_id:` on stderr while the interactive
  form prints `Session:` on stdout, so a runner that read only stdout recorded
  every live result as `session_id=None` and `usage=unreported` — the row the
  experiment exists to read was silently missing. `--task NAME` (repeatable)
  runs one task of the selected protocol; `docs/development/ab-benchmark.md` states both
  and the balanced-mode admission limit that keeps small conversations
  unrewritten.


- The A/B report states the whole prompt instead of its uncached remainder: `in tok (uncached)`, `cache read`, `cache write` and their sum are now separate columns, provider-reported token and cost columns read the row the runner actually writes, and a paired run whose uncached tokens fell 38.6% while its total prompt rose 1.2% is documented as the case the old table would have misread as a saving.

## 0.6.3 - 2026-11-14

### Fixed

- Optional OpenTelemetry telemetry can no longer break compression when the
  SDK or an exporter fails to initialize. `get_telemetry()` now falls back to
  a no-op, partial SDK initialization is shut down, and exporter threads are
  not left running.
- A dead, unreachable, malformed, or hanging OTLP collector no longer adds
  OpenTelemetry's default 30-second shutdown wait or writes exporter failures
  to an unconfigured CLI's stderr. Export and shutdown now use a bounded
  2-second budget per exporter. The CLI still exits 0 and emits one JSON
  object when compression finishes.
- `SUTRA_TELEMETRY_SAMPLE_RATE` now controls trace sampling through
  OpenTelemetry's `TraceIdRatioBased` sampler. The previous implementation
  only used the value as an on/off gate, so `0.5` still emitted every metric
  and trace. `0.0` disables spans and metric recording; `1.0` samples every
  span. Metrics remain exact counters and histograms and are not
  probabilistically downsampled; this is now stated in the docs.
- Enabled telemetry re-reads its endpoint and sample settings and rebuilds the
  exporter when they change, instead of keeping the first configuration for
  the lifetime of the process.
- A source checkout reports the package `__version__` instead of a hardcoded
  telemetry version.

### Changed

- `SECURITY.md`, `docs/reference/contract.md`, `CONTRIBUTING.md`,
  `docs/architecture/semantic-retrieval.md`, and `docs/reference/telemetry.md` now describe the
  opt-in OTLP exporter accurately instead of claiming that SUTRA has no
  telemetry or network code at all.
- Telemetry documentation now covers the 2-second export budget, clean CLI
  output on exporter failure, trace-only sampling, and why metric volume is
  not reduced by `SUTRA_TELEMETRY_SAMPLE_RATE`.

### Verification

- Telemetry tests: 22 passed. Full test suite: 728 passed, 16 skipped.
  `ruff check .` passed.
- Real OpenTelemetry 1.45.2 runs against the built wheel covered disabled
  telemetry, dead and unresolvable endpoints, invalid URLs, malformed HTTP
  responses, HTTP 500, and hanging responses. Every compression run exited 0
  with one parseable JSON object on stdout and no stderr output; explicit
  shutdown left no exporter threads behind.
- Published `sutra-agent 0.6.2` reproduces the old 12.44-second dead-endpoint
  delay and stderr noise. These fixes are source-only for the previously
  published release; 0.6.3 is the first release containing them.

## 0.6.2 - 2026-11-14

### Fixed

- Windows installs no longer crash when console or command output is not UTF-8
  (for example cp932) or a command returns no output to split into lines.
- CLI failures now print an actionable message instead of an internal traceback,
  and the summary accounting matches what was actually installed or skipped.
- The release workflow can promote the exact TestPyPI artifact when production
  is dispatched from `main`; the previous branch check rejected that valid path.

## 0.5.0 - 2026-11-06

### Added

- **Agent cost policy.** A bounded, clearly labelled guidance section is
  injected through Hermes' documented `register_system_prompt_section` plugin
  API. `SUTRA_POLICY=off|balanced|aggressive` selects the text; `off` is the
  default because the replay measures a per-turn prompt cost and no live run
  has yet shown a behavioural gain. `balanced` is recommended when enabled.
  The section states that host instructions, the user's task and repository
  rules take precedence, and names the work that must never be skipped. It is re-resolved per new session, so `off` adds no prompt bytes
  without editing host configuration. A Hermes build without the API still
  gets compression and recovery.
- **Exact-duplicate reuse.** A result that exactly matches an earlier
  compressed plain-text result in the same session is replaced by a marker
  quoting the earlier id. The store entry is verified for existence, size,
  hash and TTL first; diffs, JSON and tracebacks are never replaced. The index
  is bounded to 64 sessions × 128 digests and is never durable.
- **Scripted cost replay.** `eval/replay.py` runs eight deterministic Hermes
  workloads through the real core, store and recovery seam and reports
  tool-result context tokens, reuse, latency, policy prompt cost and clue
  retention. It runs deterministically and makes no provider-cost claim.
- **`sutra status` reports optimization state.** One quiet line shows
  compression, policy mode, reuse, recovery availability and the size cap.

### Changed

- README positions SUTRA as agent cost-optimization middleware rather than
  only a tool-output compressor. No new performance claim is made: the replay
  numbers are tool-result estimates and the policy's behavioural effect is
  explicitly not measured.
- Version 0.5.0.

### Verification

- Public pytest, ruff, the scripted replay and the isolated Hermes plugin
  validation are recorded in the release pull request. The live-model A/B has
  still not been run.

## 0.4.2 (2026-11-01)

Published to PyPI on 2026-11-01. The immutable `v0.4.2` tag was cut before
publication, so its copy of this heading still says `(unreleased)`; this
post-release update is on `main` and does not move the tag.

### Fixed

- **Diagnosis no longer invokes host CLIs that mutate configuration.** Claude
  Code `status` and `doctor` read the user-scope MCP entry from `.claude.json`
  instead of running `claude mcp get` (which creates that file). Codex `status`
  and `doctor` read `config.toml` instead of running `codex mcp list`. Claude's
  doctor now starts the configured MCP server and restores the probe id through
  it, proving the recovery path rather than merely reading a label.
- **One broken adapter no longer hides the others.** `sutra install` and
  `sutra doctor` catch per-client exceptions, report that client as failed and
  continue with the remaining hosts. A non-zero result is preserved.
- **`sutra status` counts installed hooks and plugins as configured.** A Codex
  hook or Hermes/OpenCode plugin previously returned a failure status when MCP
  was not separately registered.
- **Codex dry-run no longer invokes the Codex CLI.** It reads `config.toml` for
  the existing MCP entry and prints the intended action.
- **Doctor states are honest about missing hosts.** Claude Code fails when its
  executable is gone; Hermes reports a stale plugin without an executable as a
  failure; OpenCode reports a missing host as `partial` instead of a green
  pass.

### Added

- `sutra install` prints a concise per-client summary with `configured`,
  `active`, `requires /hooks trust`, `hook-only`, `skipped` or `failed`, plus
  the next verification command. `--dry-run` prints the same summary without
  claiming a change.
- Regression tests for read-only diagnosis, Codex dry-run, per-adapter failure
  isolation, status classification and the OpenCode missing-host state.

## 0.4.1 (2026-11-01)

### Fixed

- `sutra install --dry-run --client claude` invoked `claude mcp get` before
  printing its preview; the Claude CLI creates `~/.claude.json` even for that
  read, so a dry run left a file behind. Dry runs for install and uninstall now
  never invoke the Claude CLI and state the intended MCP action instead. The
  regression test fails on any CLI call and checks that no `.claude.json` is
  created.

## 0.4.0 (2026-11-01)

### Added

- **Codex CLI automatic integration**: `sutra install --client codex` now
  writes a user-level `PostToolUse` hook to `$CODEX_HOME/hooks.json` in addition
  to the official MCP recovery entry. The hook returns `continue: false` with
  the compressed result; Codex 0.166.0 replaces the model-visible tool output
  with that text and marks the hook run `Stopped` (no error). Other hooks and
  settings are preserved, every edit is backed up, installation is idempotent,
  malformed JSON is refused, and uninstall removes only SUTRA-owned entries.
  Codex requires a one-time trust review (`/hooks`); `sutra doctor` reports
  `limited` until Codex records that trust and `ok` afterwards.
- Codex hook limits: because Codex truncates large tool output before the hook
  sees it, the adapter caps eligibility at 8,192 bytes with 3,072/1,536-byte
  head and tail budgets. It compresses only that host-supplied text; output
  Codex already discarded is not recoverable. Hook-level tests cover
  replacement, recovery through MCP, evidence-tool bypass, protected shapes,
  malformed JSON and fail-open behavior.
- Codex live evidence (2026-11-01): Codex CLI 0.166.0 with a scripted Responses
  provider executed a real Bash tool call; the hook reduced the model-visible
  result from 10,110 to 4,837 bytes (52%) with a marker and stored original,
  Codex logged `hook: PostToolUse Stopped`, and `sutra restore` returned an
  omitted middle line with `status: ok`. The run used the scripted provider.
- `sutra detect` reports Codex as `automatic` only when the SUTRA hook is
  installed, and `mcp-only` otherwise. `sutra status` and `sutra doctor` report
  the hook path and Codex's recorded trust state.

### Fixed

- A production dispatch after a separate TestPyPI rehearsal rebuilt the same
  tag; archive timestamps differ across runner toolchains, so the new wheel no
  longer matched the bytes TestPyPI served and `verify-testpypi` blocked the
  release. The workflow now accepts `artifact_run_id`, verifies that run was
  dispatched for the release tag and built its commit, downloads that immutable
  `dist` artifact and re-checks `SHA256SUMS` instead of rebuilding. Production
  remains a promotion of exactly the rehearsed bytes.

## 0.3.0 (2026-10-31)

0.3.0 was published to PyPI on 2026-10-31. Entries describe the changes in that
release.

### Added

- **Hermes automatic installer**: `sutra install --client hermes` copies the
  native plugin from the installed package into `$HERMES_HOME/plugins/sutra`,
  validates it with `hermes plugins validate`, and enables it with `hermes
  plugins enable sutra`. Existing SUTRA plugins are backed up; foreign plugins
  and symlinks are refused. `sutra uninstall --client hermes` disables and
  removes only the generated directory. The real-gateway E2E harness remains
  `scripts/e2e/run.sh`.
- **Codex CLI MCP integration**: `sutra install --client codex` uses the
  official `codex mcp add` command, verifies the entry through `codex mcp list
  --json`, refuses a different existing entry, and removes it with `codex mcp
  remove`. This is explicitly **MCP-only**: Codex 0.166.0 parses but rejects
  `updatedMCPToolOutput` and has no supported post-tool output replacement, so
  no automatic-compression claim is made.
- **All-client `sutra doctor`**: reports Claude Code, OpenCode, Hermes, and
  Codex, including `not-installed` rows and Codex's `status=limited`,
  `automatic=no` host limit. A real Codex MCP round trip is covered against an
  isolated `CODEX_HOME`; Hermes' real-gateway proof remains separate.
- **OpenCode automatic adapter**: `sutra install --client opencode` generates
  `~/.config/opencode/plugins/sutra.js` with the installing interpreter and a
  dedicated `~/.sutra` store home baked in. The plugin replaces oversized
  string results through `tool.execute.after` using a short-lived Python
  subprocess (no daemon, port, or token), registers `sutra_restore`, and fails
  open. Generated files are mode 0600, reinstall is idempotent, updates keep a
  timestamped backup, and a foreign file is refused. Verified on OpenCode
  1.19.5 with a real Bash tool and scripted provider: 48,436 B → 18,649 B in
  the model-facing request, marker present, clue recovered through the host's
  tool dispatch. Adapter tests run the generated plugin under Node against the
  real Python CLI; OpenCode itself is not run in CI.
- **Read-only `sutra detect`**: discovers Hermes, Claude Code, OpenCode,
  Cursor, Codex CLI, and Windsurf/Cascade from an executable (with a bounded
  `--version` probe) or a known config file. Reports the concrete evidence,
  selected mechanism, and an honest `automatic` / `mcp-only` / `not installed`
  tier. It never writes, backs up, or installs anything; empty familiar
  directories are not treated as evidence. Supports `--json` and `--client`.
- **OpenCode `sutra doctor` probe**: verifies the generated plugin, the
  embedded interpreter, a real CLI compression/restore round-trip through the
  shared core, and a protected diff that stays byte-identical. When Node is
  available it also exercises the generated `tool.execute.after` contract and
  the plugin's `sutra_restore`. Checks report pass/fail/skip; skipped optional
  checks are `partial` with exit 0, while real failures exit non-zero.
- **Host-agnostic adapter seam** (`core.py`): `Outcome`, `process_text`,
  `process_result`, `restore`, `outcome_json`, and the evidence-tool bypass
  list. The Hermes middleware, CLI, MCP server and Claude Code hook translate
  their native result into the seam and write the returned value back;
  compression, eligibility, size, safety, retention, metrics and recovery stay
  in the engine/store/recovery modules. The CLI and MCP server serialize the
  same `Outcome` instead of re-parsing the marker text to reconstruct the id.
- **Claude Code `PostToolUse` hook** (`scripts/sutra-claude-code-hook.py`):
  replaces a tool result before the model sees it via
  `hookSpecificOutput.updatedToolOutput`; recovery stays on the existing MCP
  `sutra_restore` path. Non-text results pass through; parse, import and
  internal errors fail open; evidence tools are skipped so a second pass is a
  no-op. Hook-level tests invoke the real hook process with a `PostToolUse`
  JSON payload; no live Claude Code session was run (the installed CLI is
  unauthenticated).
- **`sutra-hook` console command** (`hook.py`): the Claude Code `PostToolUse`
  adapter now has an installed command that runs the same bundled
  `scripts/sutra-claude-code-hook.py`. Previously the only documented hook
  command was an absolute path into a checkout, which a pip install does not
  have. CI also runs the product suite on macOS; Windows is not covered yet.
- `docs/integrations/integrations.md`: an explicit automatic-vs-manual matrix. MCP tool
  registration is documented as manual, not interception.
- Generic adapters over the shared deterministic core — no compression or
  recovery logic duplicated anywhere:
  - **MCP stdio server** (`scripts/sutra-mcp-server.py`, JSON-RPC 2.0,
    protocol `2024-11-05`, standard library only): exposes `sutra_compress`
    and `sutra_restore` to any MCP client. Verified end to end with two real
    clients — OpenCode 1.19.0 and the official
    `@modelcontextprotocol/inspector` reference client — plus protocol tests
    over real pipes in CI. Claude Code 2.1.268 reports the server as
    `✔ Connected` in `claude mcp list` (a health check needs no signed-in
    session); model-backed tool invocation is untested because the installed CLI
    is not authenticated (`authMethod: none`).
  - **CLI** (`scripts/sutra-cli.py`): compress / restore / config as JSON on
    stdout; exit codes 0/1/2; every failure carries a machine-readable error.
- Cross-adapter equivalence tests: the engine, the CLI, and the MCP server
    produce identical compression on the same fixture, and each restores the
    exact original (`sha256_verified`).
- **Installable package** (`pyproject.toml`, distribution `sutra-agent`;
  PyPI's `sutra` is an unrelated package): `pip install <checkout>` provides
  the `sutra` and `sutra-mcp` commands, the `sutra` import package, and the
  bundled CLI/MCP scripts, with no dependency outside the standard library.
  A clean-venv install was verified end to end: `sutra_compress` took a
  78,134-byte output to 18,639 bytes, `sutra_restore --mode search` recovered
  the buried clue, and the bounded full restore refused `too_large` as
  designed.
- `sutra install` / `sutra uninstall` (`installer.py`): registers the MCP
  server in OpenCode's config by editing its text — JSONC comments and every
  other server survive, a timestamped backup is written first, `--dry-run`
  writes nothing, a second install is a no-op, and uninstall restores the
  file byte for byte (verified against a copy of a real commented config).
- `docs/integrations/integrations.md`: the shared tool contract, per-adapter install and
  usage, and a compatibility matrix that states each client's actual
  verification level.
- CI: a `hyphen-checkout` job that runs the suite from a `sutra-main`
    directory (the GitHub tarball name).
- Correctness regression tests: the exact 24,576-byte threshold boundary,
  byte-identical determinism across calls, chained-traceback handling, and
  multi-error logs (last error visible, earlier errors recoverable by id).

### Fixed

- The production release job could start without a TestPyPI rehearsal:
  `publish-pypi` needed only `build` and `smoke`. It now needs
  `verify-testpypi`, downloads the single checksummed build artifact,
  re-verifies `SHA256SUMS`, and publishes those exact files without a checkout
  or a rebuild. `docs/development/release.md` describes the promotion path and
  `tests/test_release_workflow.py` enforces it.
- The test suite failed entirely (collection errors) in checkouts whose
  directory name is not a valid Python module name — the default for GitHub
  tarballs and zip archives. The repository root is the plugin package, and
  pytest ≥ 9 imports ancestor package `__init__.py` files at test setup.
- Bench scripts registered the plugin under the test conftest's module name;
  the double registration poisoned `sys.modules` (a second instance whose
  `store` attribute was never re-bound). Bench loaders now use a unique name.
- Malformed MCP `tools/call` params (truthy non-dict `params` or
  `arguments`) terminated the server process; they now answer `-32602`, and
  a last-resort guard ensures no single message can kill the request loop.
- The A/B dry run probed the operator's host before doing any mechanics
  (`hermes plugins list`, measured 26.6 s on a loaded machine), so a dry-run
  test with a 120 s budget could spend it waiting instead of exercising the
  run. A dry run is now hermetic and records an unknown state; the live probe
  is bounded at 120 s by default (over 2× the slowest 44.5 s observed here;
  set it with `--probe-timeout`) and reports "could not read the live plugin
  state" instead of a misleading plugin-mismatch abort.
- The bundled scripts share one package loader, and the `sutra` / `sutra-mcp`
  handover makes it importable: those commands run a script through `runpy`,
  which — unlike a direct execution — does not put `scripts/` on `sys.path`.
  Without the fix the installed commands failed with `No module named
  '_sutra'`; a test now runs the real handover from a directory where only the
  package root is importable.

- The benchmark published best-of-three **minima** and one unlabelled "peak
  allocation" number with no environment, load or raw trials, so a 44.5 ms
  figure and a 567.70 ms observation on the same host could not be reconciled.
  Timing is now split per phase (compress, store write, full rewrite, restore),
  reported as a median with min/max and every trial kept, gated by a load
  policy that defers on a busy machine, and memory is reported as Python heap
  peak and process RSS delta separately.
- A head or tail cut that landed inside a multi-byte UTF-8 character was
decoded with `errors="ignore"`, so up to two bytes vanished from the visible
copy without being counted as omitted, and the marker's `start` or `end`
could point inside a character. Cuts now move to the nearest character
boundary: the visible head is exactly the bytes before `start`, and the
visible tail is exactly the bytes from `end` on.
- The store's `0700` was only applied when it created the directory: a
  pre-existing world-traversable store kept its mode and exposed every entry
  name. An existing directory is now tightened, and one owned by another user,
  a symlink, or a non-directory is refused. A failed metadata write also now
  removes the data file it wrote, instead of leaving an unreadable orphan
  occupying quota until the next sweep.
- Metadata was read with a plain `open` while data reads used `O_NOFOLLOW`, so
  a symlink at an entry's `.json` path redirected the lookup. Both are now
  opened `O_NOFOLLOW`; the stats log got the same treatment, where a planted
  symlink made SUTRA append its JSON records to an unrelated file.

### Documentation

- `docs/development/benchmark.md` now labels each claim by measurement class: deterministic
  bytes, deterministic recovery, wall-clock phases, tokenizer counts. Timing
  figures are medians of five trials with the raw spread and the run's
  platform, CPU count, RAM, load and git SHA recorded; a loaded run is marked
  deferred instead of published as representative. The historical
  2026-10-25 artifacts are preserved under `bench/reference/` with hashes.
- README restructured as an entry point (positioning up front, installation
  verification, guarantees stated once, benchmark details moved to
  `docs/development/benchmark.md`; full troubleshooting in `docs/guides/troubleshooting.md`).
- `docs/reference/contract.md`: the correctness contract, guarantee by guarantee, with
  the test that enforces each.

## v0.2.0

Recovery store, `sutra_restore`, markers with ids and offsets, 0.2.0
hardening. See the
[v0.2.0 release notes](https://github.com/g0GobliN/sutra/releases/tag/v0.2.0).

## 0.6.0 - 2026-11-11

### Added
- **Documentation completion.** All architecture, migration, configuration,
  recovery, benchmark and store operations guides completed with verified metrics.
- **CLI `--max-tokens` acceptance criterion removed.** The implementation
  only has environment variable `SUTRA_MAX_TOKENS`; the CLI flag was never implemented.

### Fixed
- Foreign text removed from architecture documentation (Cyrillic line 133, Korean line 146).
- Non-existent test file reference corrected (test_hermes_plugin.py → test_hermes_adapter.py).
- README install example updated to match released version (sutra 0.6.0).
- CHANGELOG updated to include 0.6.0 release.
