# Upgrade and uninstall

How to update the `sutra-agent` package, refresh host wiring, and remove SUTRA
without losing unrelated client configuration. For compatibility guarantees and
mode migration see [migration.md](migration.md); for every setting see
[configuration.md](../reference/configuration.md).

## Upgrade the package

### Check for an update

```bash
sutra update
```

`sutra update` reports the installed version and the newest version available
to this Python environment. It asks pip's resolver first (so a private index,
`PIP_FIND_LINKS` or a constraints file is respected) and falls back to PyPI when
pip cannot resolve. It changes nothing. A missing `sutra-agent` install in the
current interpreter exits 2.

### Apply the update

```bash
sutra update --apply
```

This upgrades the running interpreter's environment with
`pip install --upgrade sutra-agent`, then reports the installed version and
reminds you to restart any agent that loads it. If pip exits non-zero, the
installed version is reported unchanged and the command exits 1. When
`sutra update` cannot check the index and `--apply` is set, the CLI prints the
check failure and asks pip directly.

**Windows in-place update:** when a Windows console launcher is the running
process, pip cannot replace the locked `.exe`. `sutra update --apply` then
stages the release into a temporary directory and swaps the package and
metadata into place without touching the launcher. Because that path uses
`--no-deps`, a release that declares new required dependencies is refused:
the command prints the exact manual command
`<python> -m pip install --upgrade sutra-agent` and leaves the installed
version unchanged. Run that command (with the Python that installed SUTRA) to
complete the upgrade.

### Manual install

```bash
python -m pip install --upgrade sutra-agent
```

Use the same Python interpreter or virtual environment that owns the installed
`sutra` command (`python -m pip` avoids picking up a different `pip`). If you
used the one-line installer, the virtual environment is `~/.sutra-venv` unless
`SUTRA_VENV` was set.

### One-line installer

Re-running the bootstrap installer reuses an existing environment, upgrades the
package and runs `sutra install` again:

```bash
curl -fsSL https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.sh | bash
# Windows PowerShell
irm https://raw.githubusercontent.com/g0GobliN/sutra/main/scripts/install.ps1 | iex
```

Pass `--no-integrations` (`-NoIntegrations` on Windows, or
`SUTRA_NO_INTEGRATIONS=1`) to upgrade the package without touching host
configuration. `--dry-run` (`-DryRun`) prints the actions without writing.

### Source checkout (editable or directory install)

`sutra update` detects a source checkout and prints:

```
this is a source checkout (editable install); update it with `git pull`
```

Update the checkout with `git pull`; `sutra update --apply` exits 1 in this
case and does not run pip. Refresh editable or directory installs with
`python -m pip install -e .` if needed, then re-run `sutra install` so
generated host plugins pick up the current interpreter and package path.

### Refresh host wiring after upgrading

Adapters embed the configuring interpreter (and for some plugins a store home),
so re-run the installer after an upgrade even though the package is already
updated:

```bash
sutra detect
sutra install --client <client> --dry-run   # or run without --client to detect hosts
sutra install
sutra doctor
```

Restart the agent after reinstalling. Existing store entries stay readable and
keep their permissions; legacy v1 plaintext entries migrate lazily on read or
first write. The keyring lives at `sutra-store.key` beside the store directory
(override `SUTRA_STORE_KEY_FILE`); back it up separately if you want to keep old
entries. Losing the key makes encrypted entries unreadable, and downgrading to
an older SUTRA version loses encrypted v2 cache entries because old readers
treat the size mismatch as corrupt or missing. There is no down-migration to
plaintext. See [migration.md](migration.md) for rollback details and
[automatic-install.md](automatic-install.md) for per-client install behaviour.

## Uninstall

### Remove host integrations

`sutra uninstall` removes the integrations SUTRA added, without needing a
running host. Where an adapter uses the host CLI for a config entry, the table
states that command and what remains if the binary is absent.

```bash
sutra uninstall                              # auto-detect supported clients
sutra uninstall --client claude              # one client
sutra uninstall --all                        # every supported client
sutra uninstall --client opencode --dry-run  # preview; write nothing
sutra uninstall --json                       # machine-readable result
```

Supported client names are `hermes`, `claude`, `opencode`, `openchamber`,
`openclaw`, `codex` and `dsh`. `cursor` and `windsurf` are accepted by
`--client` as MCP-only
clients and print that SUTRA never installs into them (remove any hand-written
`sutra` MCP entry yourself).

What each adapter removes, and what it leaves:

| Client | Removes | Keeps / notes |
|---|---|---|
| Hermes Agent | Disables the `sutra` plugin via `hermes plugins disable sutra` and removes the generated plugin directory `$HERMES_HOME/plugins/sutra` (default `~/.hermes/plugins/sutra`) | Refuses a directory it did not generate; leaves store and stats. If `hermes` is absent the directory is still removed; remove any remaining `sutra` entry from the host configuration by hand |
| Claude Code | Removes the SUTRA `PostToolUse` and `SessionStart` hooks from `$CLAUDE_CONFIG_DIR/settings.json` (default `~/.claude/settings.json`) and removes the `sutra` user-scope MCP entry via `claude mcp remove` when `claude` is on `PATH`, or directly from `.claude.json` when `claude` is absent or `claude mcp remove` fails | Preserves other hooks, settings and MCP servers; timestamped `.bak-*` backups remain; store and stats are untouched |
| Codex CLI | Removes only the SUTRA `PostToolUse` and `SessionStart` handlers from `$CODEX_HOME/hooks.json` and the `sutra` MCP entry (including directly editing `config.toml` when `codex` is absent) | Preserves unrelated hooks, comments and settings; backups remain; store and stats are untouched |
| OpenCode / OpenChamber | Removes the generated plugin `$XDG_CONFIG_HOME/opencode/plugins/sutra.js` (default `~/.config/opencode/plugins/sutra.js`), a copied identical native binding, and the SUTRA MCP entry from the shared OpenCode config when present | Refuses a foreign plugin file; preserves other config including comments and existing `plugins` entries; backups remain; store and stats are untouched |
| OpenClaw | Removes the generated plugin `<config>/plugins/sutra.js`, its SUTRA-owned `openclaw.plugin.json` manifest (including the `conversationAccess` contract) and its load path from `openclaw.json` | Refuses a foreign plugin or manifest; leaves `plugins.allow` alone (it is a permission, not a loader); config backups (`openclaw.json.<digest>.sutra-bak`) remain; store and stats are untouched |
| DeepSeek Harness | Runs `dsh plugin --profile <profile> remove dsh-sutra-host` when `dsh` is present, removes `$DSH_HOME/sutra-host`, the profile dependency and the profile preset entry directly when it is absent | Preserves other dependencies and preset plugins; backups remain in the profile and bundle directory; store and stats are untouched |
| Cursor / Windsurf | Nothing — SUTRA never installed into them | Remove the hand-written `sutra` MCP entry from the client config yourself |

If uninstall cannot read a config or a foreign file conflicts with the
generated one, it refuses or reports the manual cleanup path rather than
overwriting unrelated content. See
[automatic-install.md](automatic-install.md) for the exact file paths and
backup rules.

### Remove the package

Uninstalling integrations does not uninstall the Python distribution:

```bash
python -m pip uninstall sutra-agent
```

If you installed with the one-line script, also remove its virtual environment
if you no longer need it (`~/.sutra-venv` by default, or the path in
`SUTRA_VENV`). If you installed from a checkout, remove the checkout and your
editable install (`python -m pip uninstall sutra-agent`) as usual.

### Remove retained data and on-disk state (optional)

Uninstall leaves retained originals, the encryption key, the savings log, the
saved mode and installer backups in place so you can decide what to keep.
Delete them explicitly if you want a clean machine:

```bash
# Default store and key (HERMES_HOME defaults to ~/.hermes)
rm -rf "${HERMES_HOME:-$HOME/.hermes}/cache/sutra-store" \
       "${HERMES_HOME:-$HOME/.hermes}/cache/sutra-store.key"
rm -f "${HERMES_HOME:-$HOME/.hermes}/cache/sutra-stats.jsonl" \
      "${HERMES_HOME:-$HOME/.hermes}/cache/sutra-stats.jsonl.1"

# OpenCode and OpenClaw dedicated store homes (default ~/.sutra)
rm -rf "${SUTRA_OPENCODE_HOME:-$HOME/.sutra}" "${SUTRA_OPENCLAW_HOME:-$HOME/.sutra}"

# Saved mode file
rm -f "${SUTRA_MODE_FILE:-$HOME/.sutra/mode}"
```

Adjust paths if you set `SUTRA_STORE_DIR`, `SUTRA_STORE_KEY_FILE` or
`SUTRA_STATS_FILE`; `sutra explain paths` / `sutra config --json` show the
resolved paths with home directories redacted. Deleting the store permanently
deletes every retained original — back up anything you need first. Set
`SUTRA_STORE=0` before a session if you do not want originals retained at all;
content-eliding rewrites are then refused, while lossless formatting and
wording passes still run. Never delete host backup files you still need: they
are the rollback copies made beside edited configs. See
[store.md](../reference/store.md), [configuration.md](../reference/configuration.md) and
[troubleshooting.md](troubleshooting.md#removing-it).
