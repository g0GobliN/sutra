# Troubleshooting

Every failure mode SUTRA can produce, with its cause and remedy. For the
recovery protocol itself see [recovery.md](../reference/recovery.md); for the security
model see [../SECURITY.md](../../SECURITY.md).

## Platforms without a `cryptography` wheel

SUTRA's only runtime dependency is `cryptography>=46`, used for AES-256-GCM
store encryption; the import is lazy and a missing install fails closed rather
than writing plaintext. As of `cryptography 51.0.1` (checked 2026-12-18), PyPI
publishes wheels for macOS 11+ arm64, Linux (manylinux and musllinux) and
Windows amd64/arm64, but none for Intel macOS (`macosx x86_64`) or 32-bit
Windows (`win32`). On those platforms `pip install sutra-agent` tries to build
`cryptography` from source, which needs a Rust toolchain and OpenSSL headers, or
fails.

Build `cryptography` from source on that host before installing SUTRA, or
install on a platform with a published wheel. To run without the encrypted
recovery store, install the package without its dependency
(`pip install --no-deps sutra-agent`) and set `SUTRA_STORE=0`; content-eliding
rewrites are then refused and returned unchanged, while lossless formatting and
wording passes still run.

## Restore statuses and markers

| Symptom | Likely cause | What to do |
|---|---|---|
| `status: expired` | TTL or quota cleanup removed the original | re-run the tool narrowly; raise `SUTRA_STORE_TTL_HOURS` before the fact |
| `status: too_large` | `mode="full"` scope is above `max_bytes` (default 8 KiB; hard cap 65,536) | narrow it with `mode="bytes"` or `mode="lines"` and a range, or a literal `search`; or raise `max_bytes` up to 65,536 |
| `status: unavailable` | `SUTRA_STORE=0`, or the store path is not a plain directory | re-enable the store; use a normal directory for `SUTRA_STORE_DIR` |
| `status: not_found` | wrong, expired or pruned id, or a corrupt entry deleted on lookup | re-run the tool; do not invent ids |
| `status: error` | malformed field pointer, range, or query | read `error`; fix the argument |
| content-eliding rewrite was refused | store off, over quota, entry too large, write failed, or marker pass failed; the original was returned unchanged | check `SUTRA_STORE*`; a lossless formatting/wording pass may still apply |

## The tool is not visible to the model

| Symptom | Likely cause | What to do |
|---|---|---|
| `sutra_restore` unknown / no tool | toolset `sutra` is disabled for the platform — or Hermes' Tool Search deferred it with the other plugin tools | enable the toolset in Hermes; with Tool Search active the model must `tool_search` for the tool first (the marker's advice stays actionable through the bridge), or pin `sutra_restore` eager via `tools.tool_search` |

With `plugins.isolation: host`, the middleware runs in Hermes's plugin host
process. Measured on a cold gateway restart, the plugin registers within the
first seconds of boot; the periodic "Plugin discovery complete" log lines are
later re-discovery cycles, not an availability gate. If a session reports
`sutra_restore` unknown while the toolset is enabled, the cause is Tool Search
deferral, not timing.

## Doctor and status

| Symptom | Likely cause | What to do |
|---|---|---|
| `claude` shows `mcp=not configured` after an old install | the MCP entry was written by a different profile, or `.claude.json` was removed | run `sutra install --client claude`; doctor reads `.claude.json` without invoking the Claude CLI |
| `codex` shows `status=limited` | the hook is installed but Codex has not recorded `/hooks` trust | run `/hooks`, trust the SUTRA `PostToolUse` and `SessionStart` entries, then `sutra doctor --client codex` |
| `opencode` shows `host=skip` / `status=partial` | the generated plugin is present, but `opencode` is not on `PATH` | install OpenCode or put its binary on `PATH`; the plugin's Python/Node contract can still pass |
| OpenCode logs `configured plugin path must be a directory` for `plugins/sutra.js` | a legacy `"plugin": ["file://.../plugins/sutra.js"]` entry remains in the config; current OpenCode accepts only plugin directories or package names in that array and loads `plugins/sutra.js` by auto-discovery | run `sutra install --client opencode` to remove the legacy entry; `sutra doctor` reports `config=fail` until repaired |
| one host reports an error while the rest pass | that host's config or runtime is broken | fix that host; `doctor` continues checking the others |

`doctor` and `status` do not edit host configuration or create backups. Their
probes use temporary stores; no user recovery entries are read or written.

## Plugin state

| Symptom | Likely cause | What to do |
|---|---|---|
| plugin not loaded, or old code runs | disabled, not installed, or a stale copy shadows the checkout | `hermes plugins list`, `hermes plugins show sutra`, `hermes plugins validate .`; remove the stale `plugins/sutra` copy |
| store keeps growing | TTL/quota are larger than expected | inspect `sutra.metrics_snapshot()`; lower `SUTRA_STORE_TTL_HOURS`, `SUTRA_STORE_MAX_BYTES`, `SUTRA_STORE_MAX_ENTRIES` |

A stale installed copy can win over a checkout you are editing — that is the
first thing to check when a change does not appear.

## Removing it

If Hermes installed it:

```bash
hermes plugins disable sutra
hermes plugins remove sutra
```

`remove` takes the plugin directory name shown by `hermes plugins list`. If
the plugin was copied or symlinked into place instead, delete that directory —
`$HERMES_HOME/plugins/sutra` (usually `~/.hermes/plugins/sutra`), or
`./.hermes/plugins/sutra` for a project install — and restart Hermes.

Removal does not delete retained output or its log. To remove those as well:

```bash
rm -rf "${HERMES_HOME:-$HOME/.hermes}/cache/sutra-store" "${HERMES_HOME:-$HOME/.hermes}"/cache/sutra-stats.jsonl*
```

This permanently deletes every retained original; back up anything you need
first.
