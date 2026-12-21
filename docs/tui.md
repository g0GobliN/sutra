# Terminal dashboard

`sutra-tui` is a full-screen terminal dashboard over SUTRA's local state. It
shows the resolved configuration, host integrations, durable savings logs,
recovery store, mode policy table, settings summary and the live Doctor report
in one frame, and lets you select and apply the optimization mode interactively.

```bash
sutra-tui              # interactive dashboard
sutra-tui --plain      # print every panel and exit (pipes, logs, CI)
sutra tui --plain      # the same command through the sutra CLI
sutra-tui --json       # machine-readable, redacted state
sutra-tui --no-color   # no colour escape sequences
sutra-tui --dry-run    # mode picker explains but never writes
```

The console scripts `sutra-tui` and `sutra tui` are equivalent. `--plain` and
`--json` never write anything. When stdout or stdin is not a terminal, the
dashboard prints the plain panels and exits 0 instead of waiting for keys.

## Panels

Use `1`-`8`, `Tab` or the left/right arrows to change panel. `1`-`7` select the
visible panels and `8` or `?` opens Help.

| Panel | Shows |
|---|---|
| **Dashboard** | A "Savings at a glance" hero first: measured saved bytes, percent smaller, block bar, before-to-after scale, rewrite counts, request-stage savings and a labelled rough token estimate; then a dynamic "Next steps" guidance block, followed by enabled state, resolved mode and source, policy level, request-stage state and floor, optimizer passes and plans, reuse, adaptive cap, enhanced parsers, store state, host count and savings/log/path totals |
| **Hosts** | One line per supported host from the integration status rows: binary, hook, plugin, MCP, automatic processing and trust state, plus manual MCP-only clients when detected |
| **Savings** | The combined measured story ("You saved X (Y%) across N rewrites"), block bars for before/after/smaller, top rule and top tool, by-rule and by-tool rows with proportional bars and share percentages, a request-stage headline with before/after bars and per-mode bars, and a get-started empty state; rotated-log, unreadable, partial, fail-open, latency and span details stay at the bottom |
| **Store** | Recovery store enabled state, entry count and bytes, quota and TTL bounds, redacted path, and the newest entry metadata (never original contents) |
| **Modes** | Current mode and source, environment-override notice, and the full mode table with plans, passes, reuse, request-stage caps and savings floor, adaptive cap, policy level and enhanced parsers; `off`, `balanced`, `aggressive` and `beast` are selectable rows |
| **Settings** | The resolved configuration fields with environment-variable hints and home-redacted paths; the telemetry endpoint value is never shown, only that it is configured; rows are selectable and Mode can be changed through the picker |
| **Doctor** | The live `sutra doctor` output, run on demand; plain mode prints the command to run instead |
| **Help** | Every key, the Dashboard/Savings display summary and the data source and limits behind each panel |

## Savings at a glance and Next steps

The Dashboard opens with a Savings at a glance hero built only from the
durable local logs. It shows the measured bytes saved, the percent smaller
with a block bar, the before-to-after totals, tool-result and request-stage
rewrite counts, request-stage bytes removed, and a rough token estimate that is
explicitly labelled as a 4 B/token heuristic (not billing). The source line
states that the numbers are local measured log bytes, not provider billing.
The Savings panel tells the same story in more detail, with proportional bars
and share percentages for each rule, tool and mode, plus the top rule and top
tool by saved bytes.

The "Next steps" block is derived from the observed state, never invented. In
priority order it reports:

- the savings log could not be read, with the `sutra stats` check;
- `SUTRA_ENABLED=0` disables optimization, and how to re-enable it;
- no host is configured, suggesting `sutra setup` or `sutra install --all`;
- hosts exist but no records yet, pointing at a configured agent and `sutra logs`;
- unreadable log lines or partial/fail-open record notes to check;
- the recovery store is unavailable, disabled with `SUTRA_STORE=0`, or near its
  entry/byte quota, with the limit or TTL setting to inspect;
- balanced mode is below 50% combined measured savings, suggesting `m` to try
  aggressive or beast (deeper, slower);
- otherwise "All good — your next rewrite will show here."

A final line always shows the quick keys: `r` refresh, `m` modes, `d` doctor.
When the Savings logs are empty, the Savings panel explains that before/after
sizes and rule/tool/mode breakdowns will appear after rewrites and lists the
steps: `sutra setup`, use a configured agent, and `sutra logs`.

## Keys

| Key | Action |
|---|---|
| `1`-`8`, `Tab`, `←` `→` | Change panel |
| `↑` `↓`, `j` `k` | Move the highlighted row on Modes, Hosts and Settings, scrolling the panel at the first or last row; scroll other panels when their content exceeds the viewport |
| `PgUp` `PgDn` | Scroll by one screen, clamped to the panel content |
| `Home` / `End`, `g` / `G` | First or last visible position, clamped to the panel content |
| `r` | Read everything again (clears the per-refresh cache) |
| `d` | Run the live Doctor report |
| `m` | Open the modal mode picker from any panel |
| `Enter` | On Modes: apply the selected mode; on Settings: open the mode picker on the Mode row; on Hosts: show that host's `sutra doctor` command; in a picker: select |
| Typing in a picker | Filter items case-insensitively |
| `Esc` | Cancel a picker or quit |
| `?` | Open Help |
| `q`, `Ctrl-C` | Quit |

Scrolling is viewport-aware: panels move only when their content is taller
than the visible body rows, and the offset is clamped to the last full page of
content, so pressing `↓` on a panel that fits never shifts the frame or leaves
blank rows. Resizing the terminal recomputes the visible rows and clamps the
offset.

On the Modes panel, `↑`/`↓` or `j`/`k` move the `▸` selection across `off`,
`balanced`, `aggressive` and `beast`, and the view scrolls to keep the selected
mode visible. At the first or last mode, the same keys scroll the rest of the
panel content instead. The current mode is marked `— current`. Pressing `Enter` saves
the selected mode through `config.write_mode` to `~/.sutra/mode` (or
`SUTRA_MODE_FILE`) and refreshes the mode marker and cached configuration.
`m` opens the same modes as a modal filtered picker from any panel, including
the picker keys `↑`/`↓`, `j`/`k`, `PgUp`/`PgDn`, `Home`/`End`, typing to filter,
and `Enter` to choose.

If `SUTRA_MODE` is set explicitly in the environment it still takes precedence
over the mode file; the dashboard says so after saving. `--dry-run` explains
the write without writing, and `--plain` and `--json` never write the mode
file.

On the Settings panel the selected row is highlighted with `▸`; `Enter` on the
Mode row opens the mode picker, while other rows show a message naming the
environment variable to set. On the Hosts panel `Enter` shows the selected
host's `sutra doctor --client <name>` command; the dashboard never runs
installs or uninstalls itself.

## Theme and platform support

The screen and the human-facing `sutra` CLI share one theme: the same palette,
roles, border family and fallback rules. See [ui.md](ui.md) for the full
description of themed commands, `NO_COLOR` and JSON/non-TTY fallbacks.

The screen uses the same palette and layout family as the SUTRA terminal mark:
an indigo field, parchment ink, brass accent and muted shadow, in box-drawn
panels with the ` ● SUTRA ` seal and ` sutra alive ` header.

- **True colour** (`COLORTERM=truecolor` or `24bit`, or a truecolor `TERM`):
  background `48;2;25;25;47`, ink `38;2;236;229;205`, brass `38;2;214;178;94`,
  muted `38;2;128;123;152`.
- **256-colour fallback**: background `48;5;17`, ink `38;5;230`, brass
  `38;5;179`, muted `38;5;103`.
- **No colour**: `NO_COLOR`, `--no-color`, or `TERM=dumb` outside a Windows
  console draws the same frame without colour escapes.

The dashboard uses plain ANSI sequences and reads keys with `msvcrt` on
Windows and `termios` elsewhere; it does not import or require `curses`. On
Windows it enables virtual-terminal processing and switches the console code
page to UTF-8 only when needed, restoring the previous code page on exit. The
alternate screen and cursor are restored on the way out. The minimum frame is
40×12 columns and every line is exactly the terminal width. Below 52 columns
the panel list is hidden so the content pane keeps the width; from 52 to 95
columns the list is 14 columns wide, and 20 columns at 96 and above. Section
headings (`◆`) and block bars use the brass accent when colour is enabled.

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
  instead of failing the panel.
- **Savings** — `metrics.read_savings_log` and `metrics.read_request_log` over
  the configured JSONL logs (including the `.1` rotated companion). A missing
  log shows a no-records message; malformed lines are counted as unreadable.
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
- **Store** — `store.store_from_env().usage()` for entry count and bytes, and
  a bounded read of entry metadata files only. Original data files and their
  contents are never read or displayed. Store failures are shown as
  unavailable rather than raised.
- **Modes** — `mode_policy.MODE_POLICIES` plus the resolved mode and source.
- **Doctor** — the in-process `sutra doctor` report, captured and redacted
  with `redact.redact_secrets` and home-path redaction. It runs only when the
  Doctor panel is opened or `d` is pressed, not at startup, and never runs in
  `--plain` or `--json` output.

Data is cached per refresh; press `r` to read everything again. The dashboard
uses the core package and its one runtime dependency (PyCA `cryptography` for
store encryption); it spawns no network client.

The Settings panel shows the store key file path; the Store panel reads the
sibling `sutra-store.key` presence only through store metadata and never displays
key bytes or original payloads.

## Limitations

- Durable logs record bytes, rule, tool and mode; they do not record provider
  billing, token prices or session costs. The token estimate is a labelled
  4 B/token heuristic and must not be read as measured provider tokens.
- Process-local counters in a host process (restores, observed provider usage)
  are not on disk and are not shown; the Savings panel covers the durable logs.
- Original tool output is deliberately never shown. Use `sutra restore` for a
  recovery id printed by `sutra logs`.
- The screen is line-oriented: long paths and rows are clipped to the content
  pane rather than wrapped. Use a wider terminal or `--plain`/`--json` to read
  full values.
- Settings fields cannot be edited in place; press `Enter` on a row to see the
  environment variable to change, or use the Modes panel or mode picker to
  change the mode file.
- Mode selection changes future resolutions; running hosts pick the new mode
  up on their next tool result.
