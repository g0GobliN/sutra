# CLI theme and terminal UI

SUTRA's human-facing CLI output and the `sutra` terminal dashboard share one
visual theme: an indigo field, parchment ink, a brass accent, a muted shadow
and semantic state roles, drawn with the same box-drawing family. The theme is
owned by a single module so the dashboard and command output cannot drift
apart.

## Palette

The palette matches the SUTRA mark and is identical in the CLI and the TUI;
the dashboard adds light, ANSI and mono variants.

| Role | True colour | 256-colour fallback | Used for |
|---|---|---|---|
| Field | `48;2;25;25;47` | `48;5;17` | Background behind command output and panels |
| Ink | `38;2;236;229;205` | `38;5;230` | Body text and labels |
| Brass | `38;2;214;178;94` | `38;5;179` | Titles, accents, selected markers, headings |
| Muted | `38;2;142;137;166` | `38;5;103` | Panel frames, separators and secondary hints |
| Success | `38;2;123;216;143` | `38;5;114` | Healthy/available state words and `✓` |
| Warning | `38;2;242;193;78` | `38;5;221` | Near-quota, off/dry-run and `!` notices |
| Error | `38;2;255;123;114` | `38;5;203` | Unreadable logs, failures and `✗` |
| Info | `38;2;139;213;232` | `38;5;117` | Informational cues |

Muted was lifted from `#807B98` (4.26:1 on the indigo field) to `#8E89A6`
(5.14:1) so secondary text meets WCAG AA 4.5:1; every text and semantic role
in the dark, light, true-colour and 256-colour palettes is tested at 4.5:1 or
more against its own field. Colour is never the only state cue: words, glyphs
and selection markers (`▸`, `— current`, `on`/`off`, `✓`/`!`/`✗`) remain in
`NO_COLOR`, `--no-color`, `--theme mono` and `--accessible` output.

True colour is selected when `COLORTERM=truecolor` or `COLORTERM=24bit`, or
when `TERM` names a truecolor terminal. Otherwise the 256-colour values are
used. The dashboard's `--theme` option (or `SUTRA_TUI_THEME`) selects:

- `dark` — the indigo field palette above; the default fallback.
- `light` — a parchment field `#F4EFE3` with dark ink `#1E1C2A`, dark brass
  `#7A5B12`, muted `#5D5A70` and matching semantic roles (with a 256-colour
  fallback).
- `auto` — reads `COLORFGBG` (background 7 or 15 means light), then
  `SUTRA_TUI_BACKGROUND=light|dark`, otherwise falls back to dark.
- `ansi` — standard 16-colour foreground codes with the terminal's default
  background (`39`/`49`), so the user's terminal palette owns contrast.
- `mono` — default foreground/background with bold/dim attributes only.

`NO_COLOR`, `--no-color` and `TERM=dumb` (outside a Windows console) disable
colour regardless of the theme. The dashboard never paints the indigo field in
mono or ANSI mode.

Panels use the `┌ ─ ┐ │ └ ┘ ├ ┤` box-drawing family; content inside a panel is
parchment ink on the indigo field, the frame is muted, titles and section
headings are brass. `--ascii` maps every glyph and border to 7-bit ASCII with
the same cell widths.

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

Bare `sutra` runs the dashboard, which owns its own full-screen palette and is
not wrapped by the CLI theme session.

## Plain fallback and machine output

The theme never changes machine-readable or data output:

- **Pipes and non-TTY streams** (`stdout` is not a terminal) receive plain
  text with no ANSI escape sequences and no background colour. Bare `sutra`
  in a pipe prints the plain dashboard panels and exits.
- **`NO_COLOR` and `TERM=dumb`** disable the theme (on POSIX; a Windows
  console with virtual-terminal processing still supports colour).
- **JSON mode** — a command that accepts `--json` emits one machine-readable
  JSON document with no ANSI escapes. `SUTRA_JSON=1` suppresses themed and
  human progress output and makes `install`, `uninstall` and `setup` print
  their JSON result object without `--json`.
- **Data channels** — `sutra` (bare dashboard, managed by the dashboard
  itself), `sutra compress`, `sutra restore`, `sutra shorten-results`,
  `sutra process-result`, `sutra pre-execute` and `sutra optimize-request` —
  are never wrapped by the CLI theme session, so restored bytes and JSON on
  stdout stay exact.
- **Dashboard display flags** — `--plain`, `--json`, `--accessible`, `--ascii`,
  `--no-color`, `--theme`, `--dry-run` are parsed by the dashboard itself.

Non-TTY output also degrades glyphs to ASCII on legacy console code pages
(such as cp932 or cp1252) so a summary panel never raises an encoding error.
