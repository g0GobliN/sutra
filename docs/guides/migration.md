# Migration guide

How to upgrade an existing SUTRA installation without losing retained originals,
configuration or host wiring. The package version is declared in `__init__.py`
and mirrored in `plugin.yaml`; see [release.md](../development/release.md) for the release
process and [configuration.md](../reference/configuration.md) for every setting.

## Upgrading in place

1. **Back up host configuration.** `sutra install` writes a backup beside every
   file it edits, but keep the previous host config if you have custom entries.
2. **Upgrade the package.** `python3 -m pip install --upgrade sutra-agent`.
3. **Preview and reinstall the host adapters.**
   ```bash
   sutra detect
   sutra install --client <client> --dry-run
   sutra install --client <client>
   sutra doctor
   ```
   Supported client names are `hermes`, `claude`, `opencode`, `codex`,
   `openclaw` and `dsh`. Run `sutra install` with no `--client` to auto-detect
   installed hosts, or use `sutra setup` for the guided detect-install-verify
   flow. Restart the host after install or uninstall.
4. **Verify behaviour.** Run `sutra doctor`, then compress and restore one real
   tool result with `sutra restore --id <id>`. See
   [host-validation.md](../integrations/host-validation.md) for the host contract.

Existing store entries stay readable and keep their permissions; a pre-existing
store directory is tightened to `0700` on use. Legacy v1 plaintext entries are
migrated lazily on read/first write or with `Store.migrate_legacy()`: each is
re-encrypted with a fresh nonce under the store keyring, preserving id,
created_at, sha256, original_bytes, tool, session_id, callers and ownership.
Migration runs data first and metadata last; a crash between the two is
completed on the next access. Key rewrap follows the same data-then-metadata
order; a crash window is repaired on next access after full authentication
under the record's header key and metadata bindings. If the key or crypto
support is unavailable, legacy plaintext remains readable read-only while
migration waits, but no new plaintext is written.

The keyring lives at `sutra-store.key` beside the store directory by default
(or `SUTRA_STORE_KEY_FILE`). Back it up separately if you want to keep old
entries; a store copy without its key cannot be decrypted. Losing the key makes
encrypted entries unreadable (delete the store entries and let the cache refill);
a downgrade to an older SUTRA version loses encrypted v2 cache entries because
old readers treat the size mismatch as corrupt/missing. Roll back by stopping
processes and removing `su_*.txt` and `su_*.json` (optionally the key file) if
you need a clean old-version cache; there is no down-migration to plaintext.
Old plaintext copies in backups, snapshots or free blocks are not securely
erased. Rollback of an adapter is `sutra uninstall --client <client>`; uninstall
removes only SUTRA-owned entries and leaves the store and savings log
untouched.

## Mode migration (`SUTRA_SEARCH` → `SUTRA_MODE`)

The four modes `off`, `balanced` (default), `aggressive` and `beast` replace
the old `SUTRA_SEARCH` effort switch. `SUTRA_MODE`, then the mode file
(`~/.sutra/mode`, written by `sutra mode <name>`), then legacy `SUTRA_SEARCH`,
then `balanced` are consulted in that order. `SUTRA_MODE=off` or a persisted
off mode is a full disable identical to `SUTRA_ENABLED=0`; only the legacy
`SUTRA_SEARCH=off` value means "no search" while keeping base compression.

- Adopt a mode explicitly with `sutra mode balanced` (or `SUTRA_MODE=...`).
- `SUTRA_SEARCH` and `SUTRA_LANGUAGE` remain honored when `SUTRA_MODE` is unset;
  remove `SUTRA_SEARCH` when you want the mode alone to describe the policy.
- Legacy `SUTRA_SEARCH` paths keep their historical compression policies, their
  opt-in request stage with a zero savings floor and the hybrid optimizer
  disabled. Active modes enable the default request trimming, savings floors
  and enhanced parsers.
- `SUTRA_JSON_ITEMS` is retired: it is ignored with a warning and can be
  removed.

The full mapping and per-mode caps are in
[modes.md](../reference/modes.md#migration-from-sutra_search).

## Request-wide hybrid optimizer

Active modes also enable the request-wide hybrid controller wherever the host
exposes the full outbound request: Hermes `llm_request`, the HTTP proxy,
`sutra optimize-request` and OpenCode's opt-in `spoken_texts` extension
(`SUTRA_OPENCODE_SPOKEN_TEXT=1`). No separate switch is required; `off` and
legacy `SUTRA_SEARCH` installations keep it disabled.

The controller composes recoverable tool-result trimming with recoverable
instruction previews or preserve-gated instruction/tool-description/memory
prose compaction, recoverable assistant/tool history previews (including
re-preview, citation-window excerpts and closed-fence excerpts) and conditional
policy guidance. It uses relative weighted token costs, not provider prices, and
cache-guards prefix-changing rewrites. Tune it through the mode profiles and the
advanced `SUTRA_COST_WEIGHT_*` / `SUTRA_PROMPT_*` overrides described in
[configuration.md](../reference/configuration.md); see
[hybrid-optimizer-design.md](../architecture/hybrid-optimizer-design.md) for the layers and
guarantees and [contract.md](../reference/contract.md) for what is recoverable.

## Host-specific notes

- **Hermes Agent**: `sutra install --client hermes` refreshes the plugin copy
  and validates the manifest. Restart the gateway so `tool_execution`,
  `llm_request` and `sutra_restore` reload.
- **Claude Code**: `sutra install --client claude` updates the `PostToolUse`
  hook and MCP entry. Review the hook in `/hooks` if Claude Code asks you to
  trust it again.
- **Codex CLI**: `sutra install --client codex` updates the hook and MCP entry;
  a one-time `/hooks` trust review is required before the hook runs.
- **OpenCode**: `sutra install --client opencode` writes the generated plugin
  and, when a config exists, the MCP recovery entry. Restart OpenCode.
- **OpenClaw**: `sutra install --client openclaw` writes the generated plugin
  and the host config entries; restart OpenClaw.
- **DeepSeek Harness**: `sutra install --client dsh` writes the bundle to
  `$DSH_HOME/sutra-host` and attaches it to the profile; restart the harness and
  check `sutra doctor --client dsh`.

Per-client mechanisms, evidence and limits are in
[integrations.md](../integrations/integrations.md) and
[automatic-install.md](automatic-install.md).

## Verification after upgrading

```bash
python3 -m pytest tests -q
python3 scripts/check_markdown_links.py
python3 scripts/ab/run.py --selfcheck
python3 bench/benchmark.py --check   # verifies existing bench/ artifacts
```

`bench/benchmark.py --check` verifies the generated artifacts in `bench/`; on a
fresh checkout run `python3 bench/benchmark.py` once first if the files are
absent. `python3 bench/hybrid_stack.py` reproduces the deterministic request-wide
combined-stack numbers. `python3 scripts/ab/run.py --selfcheck` validates all
A/B protocol scorers without model calls.

## Emergency disable

- Disable SUTRA completely without uninstalling: `SUTRA_ENABLED=0` or
  `SUTRA_MODE=off` (both stop compression, markers, store writes, stats and
  request edits; `sutra restore`, `sutra stats`, `sutra doctor`, `sutra mode`
  and setup keep working, and previously stored entries still restore). An
  explicit legacy `SUTRA_SEARCH=off` only disables the search layer and keeps
  base compression and recovery.
- Disable only request trimming in an active mode: `SUTRA_PROMPT=0`.
- Disable exact-duplicate reuse: `SUTRA_REUSE=0`.
- Turn the mode off: `sutra mode off` (or `sutra mode off --clear` to remove the
  mode file).
