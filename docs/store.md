# SUTRA Store Operations Guide

## Overview

This document provides comprehensive guidance for operating and managing SUTRA's local storage system. It covers storage configuration, monitoring, maintenance, and troubleshooting procedures to ensure reliable and efficient operation of the SUTRA store.

### Purpose and Threat Model

The SUTRA store is a bounded, permission-restricted storage system designed to retain original tool output for recoverability. Every rewrite that promises recoverability has already paid for the bytes: the payload is in memory. Keeping a copy on local disk is what turns "45,231 bytes elided" into "45,231 bytes you can still read".

#### Threat Model and Limits:

- **Directory Security**: On POSIX the directory is ``0700`` when created, and an existing loose directory owned by the current user is tightened to ``0700`` where chmod is supported (an owned directory on a filesystem without chmod stays usable). A directory owned by another user, a symlink, or a non-directory is refused. Every file is created ``0600``; data and metadata are opened ``O_NOFOLLOW`` where the platform supports it. Windows has no POSIX owner/mode checks and relies on the user-profile ACLs for the store path.
- **Identifier Validation**: Recovery ids use ``su_`` plus 32 lowercase hex digits. Engine ids are content-addressed from the payload SHA-256; host-retainer ids are keyed with a per-store local secret (``.sutra-host-key``) and remain stable on that install without exposing a raw content fingerprint. None are secrets or capability tokens. Every id is validated against ``^su_[0-9a-f]{32}$`` before it touches the filesystem, so a request cannot name a path. Treat ids and markers as untrusted claims; integrity is verified at the store/recovery boundary, and recovery authorizes the caller against the entry's recorded session owners before reading bytes.
- **Atomic Writes**: Writes are atomic: a temp file in the same directory is renamed into place, so an interrupted write can never be read as a complete entry. There is no fsync — this is a cache, and a lost entry is reported missing rather than served wrong. A failed new-entry metadata write removes the data file it belongs to; a failed rewrap metadata write leaves a crash window that the next access authenticates and repairs under the store lock.
- **Bounded Storage**: Storage is bounded by a per-entry cap, a total quota, an entry count and a time-to-live. Writes keep an in-process usage total and sweep oldest-first only when a budget is exceeded or a sweep is due, so a write costs the same whether the store holds ten entries or the full two thousand.
- **Content Security**: Contents are never logged. Only sizes, hashes, timestamps, tool name and a truncated session id are recorded in metadata.
- **Encryption at rest**: Payloads are AES-256-GCM ciphertext under a random 32-byte key from a local keyring file, `sutra-store.key` beside the store directory (`0600` on POSIX, override `SUTRA_STORE_KEY_FILE`). A copied store without the key cannot be read; same-user processes, a copy including the key, and the plaintext metadata (sizes, SHA-256, tool/session labels) remain exposed. New writes never fall back to plaintext; legacy v1 plaintext entries are readable and migrate lazily. No secure-erase, compliance or FIPS claim is made. Python key and plaintext bytes are immutable and not zeroized; the Rust native store zeroizes key arrays on drop and temporary keyring buffers, while copies held by crypto libraries, the allocator, core dumps or swap remain outside SUTRA's control.

### Bounded Storage Model

The SUTRA store implements a strict bounded storage model with the following limits:

- **Per-entry cap**: Maximum size for any individual stored entry
- **Total quota**: Maximum combined size of all stored entries
- **Entry count**: Maximum number of entries allowed
- **Time-to-live (TTL)**: Maximum age for entries before automatic expiration

This model ensures predictable resource usage while maintaining recoverability guarantees for tool outputs.

## Store Architecture

### Directory Structure

The SUTRA store uses a flat directory structure with no indexing files:

```
$HERMES_HOME/cache/sutra-store/
├── .sutra-host-key                              # 32-byte local key for host-retainer ids (0600, no-follow)
├── su_1234567890abcdef1234567890abcdef.txt      # AES-256-GCM record (0600)
├── su_1234567890abcdef1234567890abcdef.json     # v2 metadata (0600)
├── su_abcdef1234567890...txt                   # AES-256-GCM record
└── su_abcdef1234567890...json                  # v2 metadata
$HERMES_HOME/cache/sutra-store.key               # sibling keyring (0600; never inside the store by default)
```

The `.sutra-host-key` file is not an entry: it holds only the local key used to derive keyed opaque host-retainer ids and is created atomically on first use by `Store.host_entry_id`. The encryption keyring is a separate purpose key and never reuses `.sutra-host-key`. Each entry consists of exactly two files:
- **Data file** (`.txt`): opaque binary record — 32-byte header (`SUTRAENC`, format 1, AES-256-GCM, flags 0, 8-byte key id, 12-byte random nonce), then ciphertext (plaintext length) and 16-byte GCM tag; total stored bytes = plaintext + 48
- **Metadata file** (`.json`): JSON with entry metadata (id, created_at, original_bytes, stored_bytes, sha256 of plaintext, tool, session_id, version 2, encryption {format, algorithm, key_id}, optional callers trail)

Legacy v1 metadata has no `stored_bytes`/`encryption` and its `.txt` is plaintext; it is migrated lazily to v2.
- **Storage directory**: Flat structure with individual `.txt` and `.json` files, no subdirectories or index files

### Per-Profile Isolation

SUTRA respects host profile isolation:

```bash
# Default store location per Hermes profile
$HERMES_HOME/cache/sutra-store/

# Custom store location (env var)
$SUTRA_STORE_DIR/
```

#### Cross-Host Isolation

- **Hermes profiles**: Each Hermes profile has its own store
- **Claude Code**: Uses same store as its configured Hermes profile
- **OpenCode**: Uses dedicated store path
- **Codex**: Uses MCP server store isolation

## Store Configuration

### StoreConfig Fields

The `StoreConfig` dataclass defines all storage parameters:

```python
@dataclass(frozen=True)
class StoreConfig:
    directory: str                    # Storage directory path
    enabled: bool = True              # Whether store operations are enabled
    ttl_hours: int = DEFAULT_TTL_HOURS  # Time-to-live in hours (default: 7 days)
    max_bytes: int = DEFAULT_MAX_BYTES      # Maximum total stored bytes (includes 48 B/entry)
    max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES  # Maximum plaintext entry size
    max_entries: int = DEFAULT_MAX_ENTRIES     # Maximum number of entries
    key_file: str | None = None       # Keyring path override (default: sibling <directory>.key)
```

`Config.store_key_file` resolves `SUTRA_STORE_KEY_FILE` (expanduser/absolute) or the sibling default and is exposed by `sutra config --json` and the TUI paths panel. Key bytes are never exposed.

### Configuration Resolution

Configuration is resolved on each call through `config.resolve()`:

1. **Environment variables**: `SUTRA_STORE_DIR`, `SUTRA_STORE`, `SUTRA_STORE_TTL_HOURS`, `SUTRA_STORE_MAX_BYTES`, `SUTRA_STORE_MAX_ENTRY_BYTES`, `SUTRA_STORE_MAX_ENTRIES` and `SUTRA_STORE_KEY_FILE`.
2. **Defaults**: hardcoded values when a variable is unset. There is no application configuration file that overrides the environment; a value that fails validation logs one warning per process and falls back to the default.

The unified mode has its own precedence: `SUTRA_MODE`, then the persisted mode file, then legacy `SUTRA_SEARCH`, then `balanced`. Set `SUTRA_MODE=off` or `SUTRA_ENABLED=0` to disable SUTRA completely: no compression, markers, new store entries, stats or request edits, while `sutra restore` keeps reading existing entries.

### Default Values

- **TTL**: 7 days (168 hours)
- **Maximum storage**: 128 MiB (134,217,728 bytes)
- **Maximum entry size**: 32 MiB (33,554,432 bytes)
- **Maximum entries**: 2,000 entries

## Entry & Lookup

### Entry Dataclass

The `Entry` dataclass represents a stored entry with the following fields:

```python
@dataclass(frozen=True)
class Entry:
    id: str                     # Unique entry identifier (format: su_[0-9a-f]{32})
    original_bytes: int         # Size of original content in bytes
    sha256: str                 # SHA256 hash of original content
    created_at: float           # Unix timestamp when entry was created
    data_path: str              # Full path to data file (.txt)
    meta_path: str              # Full path to metadata file (.json)
    tool: str = ""              # Tool name that created the entry (max 64 chars)
    session_id: str = ""        # Truncated session identifier (max 64 chars)
    owners: tuple[str, ...] = ()  # Derived by get(): writer + callers' session ids
```

`owners` is derived from metadata at lookup, never stored as a new metadata
key: the non-empty `session_id` plus every non-empty `session_id` in
`callers[]`, deduplicated in discovery order. The writer's entry is never
erased by reuse. Recovery uses this tuple to allow a matching caller session
and deny cross-session requests; an empty tuple means the payload is unowned.

### Lookup Status Values

The `Lookup` dataclass represents the result of entry lookup with the following status values:

- **"ok"**: Entry found and valid
- **"missing"**: Entry data file is missing or unreadable
- **"expired"**: Entry has exceeded TTL and was automatically deleted
- **"invalid"**: Entry ID format is invalid
- **"unavailable"**: Store is disabled or inaccessible

```python
@dataclass(frozen=True)
class Lookup:
    entry: Entry | None     # The found entry or None if not found
    status: str             # Lookup status: ok | missing | expired | invalid | unavailable
```

## Write Operations

### put() Method

The `put()` method retains text byte-for-byte and returns an `Entry` or `None`:

```python
def put(self, text: str, *, tool_name: str = "", session_id: str = "",
        now: float | None = None) -> Entry | None:
```

#### Write Process:

1. **Validation**: Check if store is enabled and text can be encoded as UTF-8
2. **Size check**: Reject text larger than `max_entry_bytes`
3. **ID generation**: Use the caller-supplied explicit id (content-addressed `su_` + first 32 hex chars of the payload SHA-256 for engine rewrites, or the keyed `Store.host_entry_id` for host-retainer writes) or generate a random `su_` id when none is supplied
4. **Encryption**: Load or lazily create the keyring (only when the key file is absent and no v2 entries exist), generate a fresh 12-byte random nonce, and seal the plaintext with AES-256-GCM using AAD bound to header, entry id, plaintext length and plaintext SHA-256. Reject early if `original_bytes + 48 > max_bytes`. Missing/invalid key or crypto support fails closed (`None`); no new plaintext is ever written.
5. **Metadata creation**: Build v2 metadata with id, created_at, original_bytes, stored_bytes, sha256, tool, session_id, version 2, encryption {format: 1, algorithm: "aes-256-gcm", key_id}
6. **Atomic writes**: Write encrypted data file first, then metadata file (meta last: data file without meta is invisible)
7. **Budget enforcement**: After writing, check if quota exceeded and trigger prune if needed; usage/quota count stored bytes including overhead
8. **Failure cleanup**: If any step fails, remove both data and metadata files to avoid half entries

#### Key Features:

- **Atomic writes**: Temp file + rename ensures no partial reads
- **Failure recovery**: A failed new-entry write removes both data and metadata files
- **Metadata-first visibility**: Data files without metadata are invisible to readers
- **No exceptions for expected failures**: Returns `None` for disabled store, encoding errors, oversized content

### Entry ID Generation

Engine entry IDs are deterministic, content-addressed 128-bit truncations of the payload SHA-256:

```python
import hashlib

entry_id = "su_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
```

Host-retainer IDs (used for request-stage previews, including hybrid instruction/history previews) come from `Store.host_entry_id` instead: a 32-byte per-store local secret is created or read from `.sutra-host-key` (`0600`, `O_NOFOLLOW`, atomic write, refusing symlinks/hardlinks/wrong-size files) and the id is `su_` plus the first 32 hex characters of `HMAC-SHA256(key, payload)`. The same payload therefore maps to the same opaque id on this install across requests and processes, but the id cannot be derived offline from the payload alone. If the key is missing or invalid in an unexpected way, retention is refused and the caller leaves the message unchanged. A direct `Store.put()` without an explicit id uses random `secrets.token_hex(16)`.

None of these ids are capability tokens. All IDs are validated against the regex pattern `^su_[0-9a-f]{32}$` before any filesystem use. Treat ids and markers as untrusted claims; integrity is verified at the store/recovery boundary, and restore checks recorded session ownership before reading bytes.

### Keyring and rotation

The keyring file is strict JSON `{version: 1, active_key_id, keys: {id: 64-hex}}` (16 lowercase hex key ids, 32-byte keys, at most 16 keys and 64 KiB). On POSIX it must be a single-link regular file owned by the current user with mode exactly `0600`; symlinks, hardlinks, loose modes and malformed content are refused and never overwritten. Windows relies on `lstat` regular-file checks and user-profile ACLs. Creation is atomic and never replaces an existing file; every failure after creating the temp file (write, fsync, link or rename) removes the temp file, and the no-hard-link fallback removes a partially written final file. Python key bytes are immutable and not zeroized; the Rust store zeroizes key arrays on drop and temporary keyring buffers.

- `Store.rotate_key()` adds a new random active key while retaining old keys.
- `Store.rewrap()` re-encrypts every v2 entry under the active key with fresh nonces, preserving id, created_at, sha256, original_bytes, tool, session_id, callers and ownership. If the process stops after writing new encrypted data but before rewriting metadata, the next `get()`/`read_bytes()` authenticates the record under its header key id (header, AAD, tag and plaintext SHA-256 must all match) and repairs metadata under the store lock; unknown keys and tampered records are rejected without repair.
- `Store.migrate_legacy()` encrypts legacy v1 entries and returns counts (`migrated`, `deferred`, `corrupt`, `failed`).

Key loss makes encrypted entries unreadable (the cache is lost; tools can rerun). Recording old keys is required to read old encrypted backups; delete old entries instead if a key is compromised because rewrapping does not protect already-stolen ciphertext and key copies.

## Read Operations

### get() Method

The `get()` method looks up a retained original while enforcing TTL:

```python
def get(self, entry_id: str, now: float | None = None) -> Lookup:
```

#### Read Process:

1. **ID validation**: Check if entry_id matches `ID_RE` pattern
2. **Store availability**: Return unavailable if store is disabled
3. **Metadata reading**: Read metadata file (with O_NOFOLLOW for security)
4. **TTL enforcement**: Delete expired entries and return expired status
5. **Key availability**: For v2 metadata require an existing keyring and key id; missing/invalid key or crypto support returns `unavailable` (reason key/crypto) and no content
6. **Integrity verification**: Check data file size matches metadata `stored_bytes`; `read_bytes` reads once, decrypts and checks AAD/tag/hash before returning any bytes; tampered/truncated entries return an error or missing/cleanup, never content
7. **Legacy migration**: v1 plaintext entries are verified and migrated lazily under the store lock (fresh nonce, data then metadata); if the key/crypto is unavailable they remain readable with migration deferred
8. **Orphan cleanup**: Delete data if metadata exists without corresponding data file

#### Status Values:

- **"ok"**: Entry found and valid
- **"missing"**: Entry data file is missing or unreadable
- **"expired"**: Entry has exceeded TTL and was automatically deleted
- **"invalid"**: Entry ID format is invalid
- **"unavailable"**: Store is disabled or inaccessible

### read_bytes() Method

The `read_bytes()` method reads a slice of the stored original content:

```python
def read_bytes(self, entry: Entry, start: int = 0, length: int | None = None) -> bytes:
```

#### Features:

- **Slice reading**: Supports reading specific byte ranges
- **O_NOFOLLOW security**: Prevents symlink attacks
- **Boundary handling**: Properly handles start/length boundaries
- **OSError on failures**: Raises for missing or unreadable files

## Verification

### verify() Method

The `verify()` method confirms that an entry's bytes still hash to the recorded value:

```python
def verify(self, entry: Entry, data: bytes | None = None) -> bool:
```

#### Verification Options:

1. **Pre-read data**: When caller already has the data, compute hash directly
2. **File reading**: When data is not provided, authenticate/read the whole entry once and compute its hash
3. **Security**: Opens data with `O_NOFOLLOW` on POSIX and decrypts/authenticates encrypted records
4. **Error handling**: Returns `False` for any verification failures

#### Key Features:

- **Dual verification modes**: With or without pre-read data
- **Bounded read**: Reads the entry once, capped at 32 MiB plus record overhead
- **O_NOFOLLOW protection**: Prevents symlink attacks during verification where supported (POSIX)
- **Graceful failure**: Returns `False` instead of raising exceptions

## Housekeeping

### prune() Method

The `prune()` method performs comprehensive cleanup and quota enforcement:

```python
def prune(self, now: float | None = None) -> dict[str, int]:
```

#### Cleanup Operations:

1. **Expired entries**: Delete entries that have exceeded TTL
2. **Orphan metadata**: Remove metadata files without corresponding data files
3. **Temp files**: Remove temporary files older than 1 hour
4. **Quota enforcement**: Delete oldest entries when budget is exceeded

#### Return Report:

```python
{
    "expired": 0,      # Number of expired entries deleted
    "orphans": 0,      # Number of orphan files deleted
    "temp": 0,         # Number of temp files deleted
    "quota": 0,        # Number of entries deleted due to quota
    "bytes": 0         # Total bytes freed
}
```

### usage() Method

The `usage()` method returns current storage statistics:

```python
def usage(self) -> tuple[int, int]:
```

#### Returns:

- **entries**: Number of valid entries on disk
- **total_bytes**: Total bytes used by all entries

#### Features:

- **Unlocked disk snapshot**: Scans disk for reporting; does not modify the quota cache
- **Ignores temp files and key files**: Only counts `.txt` entry files
- **Reporting only**: A snapshot can be stale under concurrent writes; quota enforcement uses the store lock and in-process accounting

### delete() Operation

The `delete()` method removes a stored entry and cleans up its files:

```python
def delete(self, entry_id: str) -> None:
```

#### Signature and Parameters:

- **entry_id**: Unique entry identifier (format: `su_[0-9a-f]{32}`)

#### Behavior:

1. **ID Validation**: Validates entry ID against regex `^su_[0-9a-f]{32}$`
2. **File Removal**: Removes both `.txt` (data) and `.json` (metadata) files from disk
3. **Accounting Update**: Updates in-process accounting via `_note_removed()`
4. **Silent Failures**:
   - Missing files: Silently ignores and continues (does not raise)
   - Invalid ID format: Returns immediately without operation

#### Failure Mode:

Never raises exceptions for expected failures. Silent on missing files and invalid ID format. Only raises for unexpected system errors (permissions, filesystem issues).

### Thread-Safe Accounting

The store implements per-directory, cross-process accounting using thread-safe patterns:

#### Accounting Data Structures:

- **`_ACCOUNTING_LOCK`**: Threading lock protecting shared `_ACCOUNTING` dictionary
- **`_ACCOUNTING`**: Per-directory dictionary keyed by directory path, storing `_Accounting` objects
- **`_Accounting` dataclass**: Fields include:
  - `entries`: Number of entries tracked
  - `bytes`: Total bytes tracked
  - `writes`: Number of writes tracked
  - `swept_at`: Timestamp of last sweep

#### Accounting Coordination:

- **`_ensure_accounting(now)`**: On-demand seeding of counters from disk. Called automatically on first operation per directory. Performs a full disk scan and housekeeping (pruning) during initialization.

- **`_note_write(size, now)`**: Updates accounting under lock when entries are written. Increments `entries`, `bytes`, and `writes` counters. Returns `True` when sweep is due (quota exceeded or interval threshold reached).

- **`_note_removed(size)`**: Updates accounting under lock when entries are deleted. Decrements `entries` and `bytes` counters.

- **`usage()`**: Unlocked reporting snapshot (`(entries, total_bytes)` on disk, ignoring temp/key files); it does not refresh or publish accounting totals.

#### Cross-Instance Coordination:

Within one process, concurrent `Store` instances sharing a directory share `_ACCOUNTING_LOCK`, the `_ACCOUNTING` dictionary and the per-instance re-entrant write lock. Across processes, mutations coordinate through the `.sutra.lock` file and its `SUTRA01:` cookie: a changed cookie invalidates the process-local cache, and the store lock serialises admission, publication, cleanup and sweeps. Quota is enforced against the reconciled totals on writes and sweeps.

#### Concurrency Guarantee:

The lock protects both read and write accounting operations, ensuring that:

- Counter updates are atomic
- Quota checks are consistent
- Sweep triggering is reliable
- Cross-process coordination is maintained

## Security

### Directory Security

#### Ownership Verification

1. **POSIX systems**: Store directory must be owned by current user and loose mode bits are tightened to `0700` where chmod is supported
2. **Windows**: Permission bits and owner checks are not available; user-profile ACLs govern access and Windows relies on `lstat` regular-file checks
3. **Symlink prevention**: Store path cannot be a symlink
4. **Directory validation**: Store path must be a directory, not a file

#### Permission Enforcement

- **Directory**: On POSIX, 0700 permissions (owner read/write/execute only); existing loose directories are chmod 0700 on access where supported
- **Files**: 0600 permissions on POSIX; created with `O_EXCL`
- **O_NOFOLLOW**: Data, metadata, key file and lock opens use `O_NOFOLLOW` on POSIX; Windows uses `lstat` regular-file checks and ACLs
- **Key file**: single-link regular file owned by the current user with mode `0600` on POSIX

### ID Validation

All entry IDs are validated against the regex pattern:

```python
ID_RE = re.compile(r"^su_[0-9a-f]{32}$")
```

This prevents path traversal attacks and ensures ID format consistency.

### Atomic Write Pattern

All writes follow a strict atomic pattern:

1. **Temp file creation**: Unique temp filename with PID and random component
2. **Exclusive creation**: Uses O_CREAT | O_EXCL flags
3. **Content write**: Write all data to temp file
4. **Atomic rename**: Replace target file with temp file
5. **Failure cleanup**: Remove temp file if any step fails

### Access Control

- **No content logging**: Original content is never logged to any system
- **Limited metadata**: Only sizes, hashes, timestamps, tool name, truncated session ID
- **Permission enforcement**: File system permissions provide access control
- **O_NOFOLLOW**: Prevents symlink-based attacks on POSIX file operations (`lstat` checks on Windows)

## Sweep Policy

### Sweep Triggers

The sweep operation (oldest-first deletion) runs under these conditions:

1. **Quota exceeded**: When entries or bytes exceed configured limits
2. **Write threshold**: Every 128 writes to the store
3. **Time interval**: Every 10 minutes (600 seconds)

### Temp File Cleanup

Temporary files are cleaned up when:

- **Age threshold**: Older than 1 hour (3,600 seconds)
- **Sweep opportunity**: During regular sweep operations

### Sweep Process

1. **Expired entry deletion**: Remove entries past TTL
2. **Orphan cleanup**: Remove metadata without data files
3. **Temp file removal**: Clean up old temporary files
4. **Quota enforcement**: Delete oldest entries to meet limits

## Error Handling

### StoreUnavailable Exception

```python
class StoreUnavailable(RuntimeError):
    """The store cannot be used safely (bad path, symlink, permissions)."""
```

This exception is raised when:

- Store directory is owned by another user
- Store path is a symlink
- Store directory has incorrect permissions
- Any other safety-critical issue is detected

### put() Error Handling

- **Expected failures**: Return `None` (store disabled, encoding errors, oversized content)
- **Unexpected failures**: Raise exceptions
- **Failure cleanup**: Always remove half-completed entries

### get() Error Handling

- **Invalid IDs**: Return "invalid" status
- **Missing metadata**: Return "missing" status
- **Corrupted data**: Delete entry and return "missing" status
- **Expired entries**: Delete entry and return "expired" status

### Housekeeping Error Handling

- **No exceptions**: `prune()` never raises
- **Graceful degradation**: Failed metrics don't affect operation
- **Logging**: Warning logs for non-critical failures

### General Principles

- **Fail-safe**: Store prefers unavailability over unsafe operation
- **Atomicity**: All operations are atomic at the filesystem level
- **Consistency**: Accounting is maintained across process boundaries
- **Recovery**: Failed operations don't leave inconsistent state
- **Monitoring**: Metrics are collected for operational visibility