# CLI theme and terminal UI

SUTRA's human-facing CLI output and the `sutra-tui` terminal dashboard share
one visual theme: an indigo field, parchment ink, a brass accent and a muted
shadow, drawn with the same box-drawing family. The theme is owned by a single
module so the dashboard and command output cannot drift apart.

## Palette

The palette matches the SUTRA mark and is identical in the CLI and the TUI.

| Role | True colour | 256-colour fallback | Used for |
|---|---|---|---|
| Field | `48;2;25;25;47` | `48;5;17` | Background behind command output and panels |
| Ink | `38;2;236;229;205` | `38;5;230` | Body text and labels |
| Brass | `38;2;214;178;94` | `38;5;179` | Titles, the `● SUTRA` seal, accents, selected markers, status icons |
| Muted | `38;2;128;123;152` | `38;5;103` | Panel frames, separators and secondary hints |

True colour is selected when `COLORTERM=truecolor` or `COLORTERM=24bit`, or
when `TERM` names a truecolor terminal. Otherwise the 256-colour values are
used. Panels use the `┌ ─ ┐ │ └ ┘ ├ ┤` box-drawing family; content inside a
panel is parchment ink on the indigo field, the frame is muted and titles are
brass.

## What is themed

On a colour-capable terminal, `sutra` wraps human-facing commands in a theme
session: `install`, `uninstall`, `setup`, `status`, `detect`, `doctor`,
`stats`, `config`, `mode`, `explain`, `cost`, `cache`, `map`, `logs`,
`benchmark`, `integrations`, `redundancy`, `context`, `update`, `impact`,
`proxy` and `eval`, including help and usage output. The session paints the
indigo field and parchment ink at the start and resets the terminal on normal
return, exceptions, `KeyboardInterrupt` and `SystemExit`.

Summary reports (`sutra install`, `sutra uninstall`, `sutra status`,
`sutra detect`, `sutra doctor`) are drawn as box panels with the brass
`● SUTRA` seal and report title, muted frame, parchment rows and brass
next-step markers. Progress steps, progress bars, success/warning/info/error
messages and friendly errors use the same palette roles. Errors written to
stderr by `print_error` use the same roles.

## Plain fallback and machine output

The theme never changes machine-readable or data output:

- **Pipes and non-TTY streams** (`stdout` is not a terminal) receive plain
  text with no ANSI escape sequences and no background colour.
- **`NO_COLOR` and `TERM=dumb`** disable the theme (on POSIX; a Windows
  console with virtual-terminal processing still supports colour).
- **JSON mode** — a command that accepts `--json` emits one machine-readable
  JSON document with no ANSI escapes. `SUTRA_JSON=1` suppresses themed and
  human progress output and makes `install`, `uninstall` and `setup` print
  their JSON result object without `--json`.
- **Data channels** — `sutra tui` (managed by the dashboard itself),
  `sutra compress`, `sutra restore`, `sutra shorten-results`,
  `sutra process-result`, `sutra pre-execute` and `sutra optimize-request` —
  are never wrapped by the CLI theme session, so restored bytes and JSON on
  stdout stay exact.

Non-TTY output also degrades glyphs to ASCII on legacy console code pages
(such as cp932 or cp1252) so a summary panel never raises an encoding error.
