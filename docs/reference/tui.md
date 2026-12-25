# Terminal dashboard

Running `sutra` with no subcommand opens a full-screen terminal dashboard over
SUTRA's on-disk state. It shows the resolved configuration, host integrations,
durable savings logs, recovery store, mode policy table, settings summary and
the live Doctor report in one frame, and lets you select and apply the
optimization mode interactively. There is no separate dashboard command; `sutra`
is the entry point.

```bash
sutra                  # interactive dashboard
sutra --plain          # print every data panel and exit (pipes, logs, CI)
sutra --json           # one redacted machine-readable JSON document
sutra --accessible     # flat labelled linear report, no box art or colour
sutra --ascii          # ASCII glyphs only
sutra --no-color       # no colour escape sequences (NO_COLOR also works)
sutra --theme dark|light|auto|ansi|mono
sutra --dry-run        # mode picker explains but never writes
```

`--plain`, `--json` and `--accessible` never write anything. When stdout or
stdin is not a terminal, bare `sutra` prints the plain panels and exits 0
instead of waiting for keys. `sutra --help` prints the CLI usage and
`sutra --version` prints the version.

## Panels

Use `1`-`8`, `Tab` or the left/right arrows to change panel. `1`-`7` select the
seven data panels and `8` or `?` opens Help. Below 52 columns the panel list is
hidden and the content title shows the current position (`1/8 Dashboard`).

| Panel | Shows |
|---|---|
| **Dashboard** | A distinct state hero first — "Welcome to SUTRA" on a fresh install (three setup steps), "Waiting for your first rewrite" when hosts are configured but no records exist, "Savings at a glance" with one dominant saved figure, percent smaller, block bar, a top-host summary (top host saved bytes and share plus other hosts' shares when more than one host has records; one compact line for a single host, none with no records), before-to-after totals, rewrite counts, request-stage savings, a labelled 4 B/token heuristic and the source line "measured log bytes, not provider billing", or a log-unreadable error with the `sutra stats` check — followed by up to three dynamic Next steps, then configuration, request/optimizer details, store state, host count and savings/log paths |
| **Hosts** | One line per integration status row: binary, hook, plugin, MCP, automatic processing and trust state, plus manual MCP-only clients when detected, each followed by that host's saved bytes, share and rewrite count from the savings log or `no savings recorded yet`. Hosts seen only in the savings log (MCP, proxy, CLI, SDK, or hosts with no integration row) are listed in a separate section, as are older records as `unattributed (older records)`. OpenChamber is only counted as configured when OpenChamber itself is detected; a shared OpenCode plugin is labelled "OpenCode plugin also used by openchamber (not detected)". Lists the supported host scope (7 clients) |
| **Savings** | The combined measured story ("You saved X (Y%) across N rewrites"), block bars for before/after/smaller, top rule and top tool, by-rule, by-tool and by-host rows with proportional bars and share percentages (older records without a host appear as `unattributed (older records)`), a request-stage headline with before/after bars, per-mode bars and by-host shares of removed bytes, and a get-started empty state; an unreadable log shows an error with `sutra stats`, and rotated-log, unreadable, partial, fail-open, latency and span details stay at the bottom |
| **Store** | Recovery store enabled state, entry count and bytes, quota and TTL bounds, redacted path, and the newest entry metadata (never original contents). A path that exists but is not a directory (or has a non-directory/unwritable parent) reports unavailable with the reason instead of "not created yet"; near-quota shows an explicit warning and the limit/TTL controls; disabled store marks existing entries as historical |
| **Modes** | Current mode and source, environment-override notice, and the full mode table with plans, passes, reuse, request-stage caps and savings floor, adaptive cap, policy level and enhanced parsers; `off`, `balanced`, `aggressive` and `beast` are selectable rows with the current mode marked `— current` |
| **Settings** | The resolved configuration fields with environment-variable hints and home-redacted paths. Paths are placed near the top after General and the panel states that it is read-only: only Mode is an action (Enter opens the mode picker); other rows name the environment variable to change. Telemetry shows the default localhost endpoint unless `SUTRA_TELEMETRY_ENDPOINT` is set, in which case only "configured (value not shown)" appears |
| **Doctor** | The live `sutra doctor` checks, run on demand in the background; opening Doctor or pressing `d` shows an immediate static "Running Doctor…" state with `Esc` cancel and stays responsive. Reports use TUI-native rows with per-client verdicts (working, needs attention, not detected, not installed, failed), wrapped detail text (no raw ASCII report borders), and an overall verdict that never claims healthy beside a partial row |
| **Help** | Every key, panel summary, savings and data-source limits, and all display/non-interactive options |

## Per-host savings

New savings records carry the host that wrote them (`SUTRA_HOST`). The
Dashboard hero summarises the leading host (its saved bytes and share) and
lists other hosts' shares; the Savings panel shows a `By host` section for
tool results and for request-stage rewrites, ordered by saved bytes with
proportional bars; the Hosts panel shows each integration's saved bytes and
rewrite count beside its status, plus a `Seen in the savings log` section for
hosts without an integration row. Records written before host attribution
have no host field and are grouped under `unknown`, displayed as
`unattributed (older records)`. `--plain`, `--json` (`savings.by_host`,
`savings.tool_results.by_host` and `savings.request_stage.by_host`) and
`--accessible` include the same breakdown.

## Savings at a glance and Next steps

The Dashboard opens with a state-specific hero built only from the durable
logs and resolved state. The normal state shows the measured saved bytes as one
dominant human-readable figure with its percent, a block bar, the exact kept
bytes, before-to-after totals, rewrite counts, request-stage savings, and a
rough token estimate explicitly labelled as a 4 B/token heuristic (not
billing). The source line states that the numbers are measured log bytes, not
provider billing. Fresh-install, waiting-for-first-rewrite, log-unreadable and
low-balanced-savings states are visually distinct; an `off` state adds a
historical-totals notice instead of presenting old numbers as live.

The "Next steps" block is derived from the observed state, never invented, and
shows at most three items. In priority order it reports:

- the savings log could not be read (unreadable file list or corrupt lines
  with no valid records), with the `sutra stats` check, then press `r`;
- why SUTRA is off, matched to the actual source: the mode file says `off`
  (`m` or `sutra mode balanced`), `SUTRA_MODE=off` in the environment (unset it
  or use another mode), or genuinely `SUTRA_ENABLED=0` (unset it or set it to
  1);
- no host is configured, suggesting `sutra setup` or `sutra install --all`;
- hosts exist but no records yet, pointing at a configured agent and
  `sutra logs`;
- unreadable skipped log lines or partial/fail-open record notes to check;
- the recovery store is unavailable (with the reason and `SUTRA_STORE_DIR`),
  disabled with `SUTRA_STORE=0`, or near its entry/byte quota (with
  `SUTRA_STORE_MAX_ENTRIES` and `SUTRA_STORE_TTL_HOURS`);
- balanced mode is below 50% combined measured savings, suggesting `m` to try
  aggressive or beast (deeper, slower);
- otherwise "All good — your next rewrite will show here."

The old duplicated Quick keys line is gone; key hints live only in the footer.

## Keys

| Key | Action |
|---|---|
| `1`-`8`, `Tab`, `←` `→` | Change panel |
| `↑` `↓`, `j` `k` | Move the highlighted row on Modes, Hosts and Settings, scrolling the panel at the first or last row; scroll other panels when their content exceeds the viewport |
| `PgUp` `PgDn` | Scroll by one screen, clamped to the panel content |
| `Home` / `End`, `g` / `G` | First or last visible position, clamped to the panel content |
| `r` | Read everything again (clears the per-refresh cache) |
| `d` | Run the live Doctor report in the background (Esc cancels) |
| `m` | Open the modal mode picker from any panel |
| `Enter` | On Modes: apply the selected mode; on Settings: open the mode picker on the Mode row; on Hosts: show that host's `sutra doctor` command; in a picker: select |
| Typing in a picker | Filter items case-insensitively |
| `Esc` | Cancel a picker or prompt; in Help return to the previous panel. Outside a picker or Help it does not quit the dashboard |
| `?` | Open Help |
| `q`, `Ctrl-C` | Quit |

The POSIX key decoder reads full CSI and SS3 sequences, including
`\x1b[5~`/`\x1b[6~` (PgUp/PgDn), `\x1b[1~`/`\x1b[7~`/`\x1b[OH`/
`\x1b[H` (Home), `\x1b[4~`/`\x1b[8~`/`\x1b[OF`/`\x1b[F` (End) and modifier
variants. Unrecognised escape sequences are ignored instead of being treated
as Escape/quit; only a lone ESC is Escape. Windows reads the same keys through
`msvcrt`.

Scrolling is viewport-aware: prose wraps at word boundaries with a hanging
indent, offsets are clamped in display rows, and the title row shows an
overflow cue (`↓ N more`, `↑ N above` or `↑↓ start-end/total`) whenever content
extends beyond the viewport. Resizing the terminal redraws and clears the
screen immediately without waiting for a key press. The panel body updates to
the new geometry and the offset is re-clamped.

On the Modes panel, `↑`/`↓` or `j`/`k` move the `▸` selection across `off`,
`balanced`, `aggressive` and `beast`, and the view scrolls to keep the selected
mode visible. At the first or last mode, the same keys scroll the rest of the
panel content instead. The current mode is marked `— current`. Pressing `Enter`
saves the selected mode through `config.write_mode` to `~/.sutra/mode` (or
`SUTRA_MODE_FILE`) and refreshes the mode marker and cached configuration.
`m` opens the modal mode picker from any panel: its title names the mode file
it writes (or says dry run: nothing will be written), the current mode is
marked `— current`, descriptions wrap, an explicit `SUTRA_MODE` override is
noted, Enter on a filter with no matches keeps the picker open with a
"No matches — Esc cancel" footer, and `--dry-run` never writes.

If `SUTRA_MODE` is set explicitly in the environment it still takes precedence
over the mode file; the dashboard says so after saving. `--dry-run` also shows
a persistent `DRY RUN` badge in the status strip.

On the Settings panel the selected row is highlighted with `▸`; only the Mode
row is an action, while other rows show a read-only message naming the
environment variable to set. On the Hosts panel `Enter` shows the selected
host's `sutra doctor --client <name>` command; the dashboard never runs
installs or uninstalls itself.

## Layout, branding and accessibility

The frame identity is the compact notched-block tile mark derived from the
SUTRA logo (`▙▝ SUTRA`, or `#+ SUTRA` under `--ascii`) with `sutra alive` on the
right of the brand row. The brand promise "Cut your coding agent's token costs
by 60–90% on measured workloads" is shown only when it fits whole; below that
width it is hidden rather than clipped. A single live status strip follows,
separate from footer actions: it includes `DRY RUN` when applicable, enabled
state, savings summary (or unreadable warning), mode and source, host count
and rewrite count, picked in whole-token tiers that never cut a token in half.
Below 17 rows the promise row and inner rule are omitted so the content pane
keeps at least five rows at the 40×12 minimum.

The footer is tiered programmatically: `? keys` and `q quit` are always
visible at 40 columns and above; `Tab panel` and `r refresh` join at 60
columns; the mode picker hint and panel-specific selection/apply hints join at
80-100 columns; wider terminals get the full contextual row. At terminal sizes
below 40×12 the dashboard shows a "Terminal too small (need 40×12). Resize, or
run `sutra --plain`." fallback sized to the real terminal instead of clamping
and wrapping. On wide terminals the content measure is capped (112 columns,
centred in the pane) while the frame keeps the terminal width.

Section headings (`◆`), selection markers (`▸`), status words (`on`/`off`,
`saved`, `unreadable`, `needs attention`) and glyph cues (`✓`, `!`, `✗`) carry
meaning without colour. Colours come from the shared theme (see
[ui.md](ui.md)) with semantic success/warning/error/info tokens; `--theme`
selects dark, light, auto, ansi or mono. `auto` uses `SUTRA_TUI_THEME`,
`COLORFGBG` or `SUTRA_TUI_BACKGROUND` and falls back to the dark brand.
`NO_COLOR` and `--no-color` disable all colour regardless of theme. `--ascii`
keeps every glyph in 7-bit ASCII, and `--accessible` prints a flat labelled
linear report (no box drawing, no colour, no key loop) suitable for screen
readers and pipes. The dashboard uses plain ANSI sequences and reads keys with
`msvcrt` on Windows and `termios` elsewhere; it does not import or require
`curses`. On Windows it enables virtual-terminal processing and switches the
console code page to UTF-8 only when needed, restoring the previous code page
on exit. The alternate screen and cursor are restored on the way out.

## Data sources and limits

The dashboard is a reader with one exception: choosing or applying a mode
writes the mode file. It never prunes or modifies the recovery store, never
edits the savings logs and never changes configuration files. Settings rows
other than Mode are read-only; their environment-variable hint names the
setting to change outside the dashboard. Hosts rows are read-only and only
show the doctor command to run.

- **Configuration** — `sutra.config.resolve()`: the same resolved settings as
  `sutra config show`, with home directories shown as `~` and the telemetry
  endpoint value omitted from the Settings panel and `--json` config object.
- **Hosts** — `sutra.cli._rows()` plus read-only discovery for manual
  MCP-only clients. Missing or broken adapters are reported on their row
  instead of failing the panel. OpenChamber is only counted as configured when
  OpenChamber evidence or its executable exists; a shared OpenCode plugin row
  is labelled not detected.
- **Savings** — `metrics.read_savings_log` and `metrics.read_request_log` over
  the configured JSONL logs (including the `.1` rotated companion). A missing
  log shows a no-records message; unreadable files are listed from
  `unreadable_files` and malformed lines are counted as unreadable, with a log
  error and the `sutra stats` check instead of a "no savings" claim.
  Records hold sizes, rule, tool and recovery id, never tool output. The
  combined Dashboard/Savings figures add the two durable logs: saved bytes are
  tool-result `saved_bytes` plus request-stage `saved`, and the combined
  percent is that sum over the combined measured before bytes, so it is a
  weighted mix of the two stages rather than a provider bill. The request
  stage's before bytes cover the whole request. By-rule/by-tool/by-mode
  percentages are each row's share of that section's saved bytes. The rough
  token estimate is `round(saved_bytes / 4)` and is labelled as a heuristic,
  not measured provider tokens or billing; no prices or session costs are
  invented.
- **Store** — `store.store_from_env().usage()` for entry count and bytes,
  path validation (existing non-directory path, non-directory or unwritable
  parent), and a bounded read of entry metadata files only. Original data
  files and their contents are never read or displayed. Store failures are
  shown as unavailable with the reason rather than raised.
- **Modes** — `mode_policy.MODE_POLICIES` plus the resolved mode and source.
- **Doctor** — the structured `sutra doctor` reports collected by
  `cli._doctor_reports()` and formatted by the dashboard, redacted with
  `redact.redact_secrets` and home-path redaction. It runs only when the
  Doctor panel is opened or `d` is pressed, in a background thread with a
  static "Running Doctor…" state and `Esc` cancel; it never runs in `--plain`,
  `--accessible` or `--json` output (those print the command instead).

Data is cached per refresh; press `r` to read everything again. The dashboard
uses the core package and its one runtime dependency (PyCA `cryptography` for
store encryption); it reads only on-disk state.

`--plain` prints the seven data panels with `== Panel ==` headings and no
interactive key hints; `--json` adds `next_steps` and a `doctor` not-run object
to the redacted state and includes `unreadable_files` under savings. The
Settings panel shows the store key file path; the Store panel reads the
sibling `sutra-store.key` presence only through store metadata and never
displays key bytes or original payloads.

## Limitations

- Durable logs record bytes, rule, tool and mode; they do not record provider
  billing, token prices or session costs. The token estimate is a labelled
  4 B/token heuristic and must not be read as measured provider tokens.
- In-process counters in a host process (restores, observed provider usage)
  are not on disk and are not shown; the Savings panel covers the durable logs.
- Original tool output is deliberately never shown. Use `sutra restore` for a
  recovery id printed by `sutra logs`.
- Prose wraps and the grid stays exact, but a single token wider than the pane
  (for example a very long path) is char-broken at the pane edge rather than
  overflowing; use a wider terminal or `--plain`/`--json` for the full value.
- Settings fields cannot be edited in place; press `Enter` on a row to see the
  environment variable to change, or use the Modes panel or mode picker to
  change the mode file.
- Mode selection changes future resolutions; running hosts pick the new mode
  up on their next tool result.
- `--accessible` is a flat linear report and does not run an interactive key
  loop; mode changes use the interactive `sutra` dashboard.
