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
| **Dashboard** | Enabled state, resolved mode and source, policy level, request-stage state and floor, optimizer passes and plans, reuse, adaptive cap, enhanced parsers, store state, savings totals, host count and a next-step hint |
| **Hosts** | One line per supported host from the integration status rows: binary, hook, plugin, MCP, automatic processing and trust state, plus manual MCP-only clients when detected |
| **Savings** | Durable tool-result savings: rewrites, bytes before/after, saved percentage, latency p50/p95, first/last timestamps, by-rule and by-tool rows; request-stage rewrites and by-mode rows; rotated log and unreadable-line reporting |
| **Store** | Recovery store enabled state, entry count and bytes, quota and TTL bounds, redacted path, and the newest entry metadata (never original contents) |
| **Modes** | Current mode and source, environment-override notice, and the full mode table with plans, passes, reuse, request-stage caps and savings floor, adaptive cap, policy level and enhanced parsers; `off`, `balanced`, `aggressive` and `beast` are selectable rows |
| **Settings** | The resolved configuration fields with environment-variable hints and home-redacted paths; the telemetry endpoint value is never shown, only that it is configured; rows are selectable and Mode can be changed through the picker |
| **Doctor** | The live `sutra doctor` output, run on demand; plain mode prints the command to run instead |
| **Help** | Every key and the data source behind each panel |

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
40×12 columns and every line is exactly the terminal width.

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
  Records hold sizes, rule, tool and recovery id, never tool output.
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
