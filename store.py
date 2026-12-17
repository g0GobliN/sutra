"""Bounded, permission-restricted store for original tool output.

Every rewrite that promises recoverability has already paid for the bytes: the
payload is in memory. Keeping a copy on local disk is what turns "45,231 bytes
elided" into "45,231 bytes you can still read".

Threat model and limits:

- The directory is ``0700``: created that way, and an existing directory is
  tightened to it. A directory owned by another user, a symlink, or a mode
  that cannot be restricted makes the store refuse to operate. Every file is
  ``0600`` and opened ``O_NOFOLLOW`` (data and metadata alike).
- Recovery ids use ``su_`` plus 32 lowercase hex digits: engine ids may be
  content-addressed from the payload SHA-256, while host-retainer ids are
  keyed with a per-store local secret so the id is stable on this install but
  cannot be derived offline from the payload. They are identifiers, not
  capability tokens. Every id is validated against ``^su_[0-9a-f]{32}$``
  before it touches the filesystem, so a request cannot name a path. Treat ids
  and markers as untrusted claims; integrity is verified at the store/recovery
  boundary.
- Writes are atomic: a temp file in the same directory is renamed into place,
  so an interrupted write can never be read as a complete entry. There is no
  fsync — this is a cache, and a lost entry is reported missing rather than
  served wrong. A failed metadata write removes the data file it belongs to.
- Storage is bounded by a per-entry cap, a total quota, an entry count and a
  time-to-live. Writes keep an in-process usage total and sweep oldest-first
  only when a budget is exceeded or a sweep is due, so a write costs the same
  whether the store holds ten entries or the full two thousand.
- Contents are never logged. Only sizes, hashes, timestamps, tool name and a
  truncated session id are recorded in metadata.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from . import config
from . import metrics
from . import store_crypto as _crypto
from .telemetry import get_telemetry

logger = logging.getLogger(__name__)

ID_RE = re.compile(r"^su_[0-9a-f]{32}$")
_HOST_KEY_FILENAME = ".sutra-host-key"
_HOST_KEY_BYTES = 32
_RECORD_MAGIC = _crypto.RECORD_MAGIC
_RECORD_OVERHEAD = _crypto.RECORD_OVERHEAD
_MAX_DECRYPT_BYTES = 32 * 1024 * 1024 + _RECORD_OVERHEAD

# Keep the caller trail bounded; the entry is a payload, not an audit log.
_CALLERS_MAX = 8
DATA_SUFFIX = ".txt"
META_SUFFIX = ".json"
TMP_PREFIX = ".tmp-"
TMP_MAX_AGE_SECONDS = 3_600
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

DEFAULT_TTL_HOURS = config.DEFAULT_STORE_TTL_HOURS  # 7 days
DEFAULT_MAX_BYTES = config.DEFAULT_STORE_MAX_BYTES
DEFAULT_MAX_ENTRY_BYTES = config.DEFAULT_STORE_MAX_ENTRY_BYTES
DEFAULT_MAX_ENTRIES = config.DEFAULT_STORE_MAX_ENTRIES

# A full sweep is O(store), so the write path only amortises it: quota and entry
# count are checked on every write from in-process accounting, and the sweep runs
# when a budget is exceeded, every 128 writes, or every ten minutes.
_SWEEP_EVERY_WRITES = 128
_SWEEP_INTERVAL_SECONDS = 600.0


@dataclass
class _Accounting:
    cookie: bytes = b""
    entries: int = 0
    bytes: int = 0
    writes: int = 0
    swept_at: float = 0.0
    # id -> (created_at, size_bytes, metadata mtime) for entries this process
    # wrote. Sweeps age and size entries from memory instead of re-reading and
    # re-parsing every metadata file on disk; metadata is re-verified only when
    # its mtime changed (or the entry was never indexed by this process).
    index: dict[str, tuple[float, int, float]] = field(default_factory=dict)


_ACCOUNTING_LOCK = threading.Lock()
_ACCOUNTING: dict[str, _Accounting] = {}


class StoreUnavailable(RuntimeError):
    """The store cannot be used safely (bad path, symlink, permissions)."""


@dataclass(frozen=True)
class StoreConfig:
    directory: str
    enabled: bool = True
    ttl_hours: int = DEFAULT_TTL_HOURS
    max_bytes: int = DEFAULT_MAX_BYTES
    max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES
    max_entries: int = DEFAULT_MAX_ENTRIES
    key_file: str | None = None

    @classmethod
    def from_config(cls, cfg: config.Config) -> "StoreConfig":
        """The store's view of the one resolved configuration."""
        return cls(
            directory=cfg.store_dir,
            enabled=cfg.store_enabled,
            ttl_hours=cfg.store_ttl_hours,
            max_bytes=cfg.store_max_bytes,
            max_entry_bytes=cfg.store_max_entry_bytes,
            max_entries=cfg.store_max_entries,
            key_file=cfg.store_key_file or None,
        )

    @classmethod
    def from_env(cls) -> "StoreConfig":
        return cls.from_config(config.resolve())


@dataclass(frozen=True)
class Entry:
    id: str
    original_bytes: int
    sha256: str
    created_at: float
    data_path: str
    meta_path: str
    tool: str = ""
    session_id: str = ""
    # Every non-empty session id on record for this payload: the writer's
    # metadata session and each caller a content-addressed reuse appended.
    # Recovery checks this set before serving bytes.
    owners: tuple[str, ...] = ()
    version: int = 1
    stored_bytes: int = 0
    key_id: str = ""


@dataclass(frozen=True)
class Lookup:
    entry: Entry | None
    status: str  # ok | missing | expired | invalid | unavailable
    reason: str = ""  # key | crypto for an unavailable encrypted entry


def store_from_env() -> "Store":
    """The store configured by the environment; safe to construct per call."""
    cfg = config.resolve()
    return Store(StoreConfig.from_env(), cfg)


def _lock_file(fd: int) -> None:
    """Match fs2's flock on Unix and overlapping byte lock on Windows."""
    deadline = time.monotonic() + 2
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN) or time.monotonic() >= deadline:
                raise
            time.sleep(0.005)


class Store:
    """A directory of originals, with hard limits and no trust in callers."""

    def __init__(self, config: StoreConfig, telemetry_config: config.Config | None = None):
        self.config = config
        self.dir = config.directory
        self._telemetry = get_telemetry(telemetry_config)
        # Retention is one write plus a budget sweep; without a lock two
        # sessions can both write, both find the budget satisfied, and leave
        # the store above its ceiling. The lock is per instance and re-entrant
        # because ``put`` enforces the budget by calling ``prune``.
        self._write_lock = threading.RLock()
        self._locked_pid: int | None = None

    # -- paths --------------------------------------------------------------

    def data_path(self, entry_id: str) -> str:
        return os.path.join(self.dir, entry_id + DATA_SUFFIX)

    def meta_path(self, entry_id: str) -> str:
        return os.path.join(self.dir, entry_id + META_SUFFIX)

    def key_path(self) -> str:
        return _crypto.resolve_key_path(self.dir, self.config.key_file)

    def _keyring_status(self) -> tuple[str, _crypto.Keyring | None, str]:
        return _crypto.read_keyring(self.key_path())

    def _require_keyring(self) -> _crypto.Keyring:
        """Load an existing keyring for reading or verifying; never creates."""
        if not _crypto.crypto_available():
            raise _crypto.CryptoUnavailable("store encryption is unavailable")
        status, keyring, reason = self._keyring_status()
        if status == "missing":
            raise _crypto.KeyUnavailable("store key file is missing")
        if status == "invalid":
            raise _crypto.KeyUnavailable(f"store key file is invalid: {reason}")
        if keyring is None:
            raise _crypto.KeyUnavailable("store key file is unreadable")
        return keyring

    def _has_encrypted_entries(self) -> bool:
        """True when any v2 entry (metadata or encrypted data) exists."""
        try:
            names = os.listdir(self.dir)
        except OSError:
            return False
        for name in names:
            if not name.endswith(META_SUFFIX) or name.startswith(TMP_PREFIX):
                continue
            stem = name[:-len(META_SUFFIX)]
            if not ID_RE.match(stem):
                continue
            meta = self._read_meta(stem)
            if isinstance(meta, dict) and (
                    meta.get("version") == 2 or "encryption" in meta):
                return True
        # A crash between writing encrypted data and its v2 metadata can leave
        # a v2 record under legacy metadata. Refuse to generate a fresh key
        # over it too.
        for name in names:
            if not name.endswith(DATA_SUFFIX) or name.startswith(TMP_PREFIX):
                continue
            stem = name[:-len(DATA_SUFFIX)]
            if not ID_RE.match(stem):
                continue
            path = os.path.join(self.dir, name)
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode):
                    continue
                meta = self._read_meta(stem)
                fields = self._parse_meta_fields(stem, meta) if meta else None
                if fields is not None and fields["version"] == 1 \
                        and info.st_size != fields["original_bytes"] + _RECORD_OVERHEAD:
                    continue
                fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | getattr(os, "O_BINARY", 0))
            except OSError as exc:
                logger.debug("sutra: skipped a data file while checking encrypted state (%s)",
                             exc.__class__.__name__)
                continue
            try:
                head = os.read(fd, len(_RECORD_MAGIC))
            except OSError as exc:
                logger.debug("sutra: could not read a data file header (%s)",
                             exc.__class__.__name__)
                head = b""
            finally:
                try:
                    os.close(fd)
                except OSError as exc:
                    logger.debug("sutra: data file descriptor close failed (%s)",
                                 exc.__class__.__name__)
            if head == _RECORD_MAGIC:
                return True
        return False

    def _ensure_keyring(self, create: bool) -> _crypto.Keyring:
        """Load the keyring, lazily creating one only on a fresh/legacy store."""
        if not _crypto.crypto_available():
            raise _crypto.CryptoUnavailable("store encryption is unavailable")
        status, keyring, reason = self._keyring_status()
        if status == "ok":
            if keyring is None:
                raise _crypto.KeyUnavailable("store key file is unreadable")
            return keyring
        if status == "invalid":
            raise _crypto.KeyUnavailable(f"store key file is invalid: {reason}")
        if not create:
            raise _crypto.KeyUnavailable("store key file is missing")
        if self._has_encrypted_entries():
            raise _crypto.KeyUnavailable(
                "store key file is missing for existing encrypted entries")
        fresh = _crypto.new_keyring()
        path = self.key_path()
        try:
            _crypto.create_keyring_file(path, fresh)
            return fresh
        except FileExistsError:
            # Another process published first; use its keyring if valid.
            status, keyring, reason = self._keyring_status()
            if status == "ok" and keyring is not None:
                return keyring
            raise _crypto.KeyUnavailable(
                "store key file appeared with invalid contents") from None
        except OSError as exc:
            if isinstance(exc, _crypto.CryptoError):
                raise
            raise _crypto.KeyUnavailable(
                f"store key file could not be created ({exc.__class__.__name__})") from None

    @staticmethod
    def _parse_meta_fields(entry_id: str,
                           meta: dict[str, Any]) -> dict[str, Any] | None:
        """Validate metadata fields; v1 is tolerant, v2 is strict."""
        if not isinstance(meta, dict):
            return None
        encrypted = "encryption" in meta or meta.get("version") == 2
        if encrypted:
            if type(meta.get("version")) is not int or meta.get("version") != 2:
                return None
            if meta.get("id") != entry_id or not ID_RE.match(entry_id):
                return None
            created_raw = meta.get("created_at")
            if isinstance(created_raw, bool) or not isinstance(created_raw, (int, float)):
                return None
            original = meta.get("original_bytes")
            if isinstance(original, bool) or not isinstance(original, int) or original < 0:
                return None
            stored = meta.get("stored_bytes")
            if isinstance(stored, bool) or not isinstance(stored, int) or stored != original + _RECORD_OVERHEAD:
                return None
            sha = meta.get("sha256")
            if not isinstance(sha, str) or not _crypto.SHA256_HEX_RE.match(sha):
                return None
            enc = meta.get("encryption")
            if not isinstance(enc, dict):
                return None
            fmt = enc.get("format")
            algorithm = enc.get("algorithm")
            key_id = enc.get("key_id")
            if (type(fmt) is not int or fmt != _crypto.RECORD_FORMAT
                    or algorithm != _crypto.RECORD_ALGORITHM_NAME
                    or not isinstance(key_id, str)
                    or not _crypto.KEY_ID_RE.match(key_id)):
                return None
            return {
                "version": 2,
                "created": float(created_raw),
                "original_bytes": original,
                "stored_bytes": stored,
                "sha256": sha,
                "key_id": key_id,
            }
        version_raw = meta.get("version", 1)
        if version_raw not in (None, 1):
            return None
        try:
            created = float(meta.get("created_at") or 0)
            original = int(meta.get("original_bytes") or 0)
        except (TypeError, ValueError):
            return None
        if original < 0:
            return None
        return {
            "version": 1,
            "created": created,
            "original_bytes": original,
            "stored_bytes": original,
            "sha256": str(meta.get("sha256") or ""),
            "key_id": "",
        }

    def _load_host_key(self) -> bytes | None:
        """Read the local host-retainer key without following symlinks."""
        path = os.path.join(self.dir, _HOST_KEY_FILENAME)
        try:
            fd = os.open(path, os.O_RDONLY | O_NOFOLLOW
                         | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("sutra: host retainer key could not be opened (%s)", exc)
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                logger.warning(
                    "sutra: host retainer key is not a private regular file")
                return None
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                data = fh.read(_HOST_KEY_BYTES + 1)
        except OSError as exc:
            logger.warning("sutra: host retainer key could not be read (%s)", exc)
            return None
        finally:
            if fd != -1:
                try:
                    os.close(fd)
                except OSError as exc:
                    logger.warning(
                        "sutra: host retainer key descriptor close failed (%s)",
                        exc)
        if len(data) != _HOST_KEY_BYTES:
            logger.warning(
                "sutra: host retainer key has an invalid length (%d)",
                len(data))
            return None
        return data

    def host_entry_id(self, text: str) -> str | None:
        """Stable opaque entry id keyed by this store directory's local key."""
        if not self.config.enabled or not isinstance(text, str):
            return None
        try:
            payload = text.encode("utf-8", "surrogatepass")
        except UnicodeEncodeError as exc:
            logger.warning("sutra: host retainer text could not be encoded (%s)", exc)
            return None
        try:
            with self._mutation():
                path = os.path.join(self.dir, _HOST_KEY_FILENAME)
                key = self._load_host_key()
                if key is None:
                    if os.path.lexists(path):
                        return None
                    key = secrets.token_bytes(_HOST_KEY_BYTES)
                    self._write_atomic(path, key)
                digest = hmac.new(key, payload, hashlib.sha256).hexdigest()
                return "su_" + digest[:32]
        except (OSError, StoreUnavailable) as exc:
            logger.warning(
                "sutra: could not derive a host retainer id (%s: %s)",
                type(exc).__name__, exc)
            return None

    def _ensure_dir(self) -> None:
        parent = os.path.dirname(os.path.abspath(self.dir))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        try:
            os.lstat(self.dir)
        except FileNotFoundError:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
        else:
            if os.path.islink(self.dir) or not os.path.isdir(self.dir):
                raise StoreUnavailable(
                    f"store path is not a plain directory: {self.dir}")
        self._require_private_dir()

    def _require_private_dir(self) -> None:
        """Enforce 0700 on an existing directory, not only at creation.

        A directory made by an older version, or pre-created by another local
        user in a shared parent such as ``/tmp``, must not be trusted: a
        world-traversable store leaks the entry names, and an attacker-owned
        one can swap files under us. If ownership cannot be verified, the
        store refuses to operate rather than writing payloads there.

        Some filesystems (single-user mounts, certain FUSE or network
        filesystems) do not support permission changes at all; on them the mode
        bits reported by stat are advisory rather than real access control, and
        there is no other local user to leak entry names to. Since ownership is
        verified above, an unsupported chmod is not a reason to refuse to
        operate: the store retains originals there instead of being silently
        unavailable.
        """
        if os.name != "posix":  # mode bits are not the access control on Windows
            return
        info = os.stat(self.dir)
        if info.st_uid != os.geteuid():
            raise StoreUnavailable(
                f"store directory is owned by another user (uid {info.st_uid}): "
                f"{self.dir}")
        if stat.S_IMODE(info.st_mode) & 0o077:
            try:
                os.chmod(self.dir, 0o700)
            except OSError:
                # Permission changes are not supported on this filesystem; the
                # directory is owned by us (checked above), so there is no
                # enforceable access control to bypass. Do not refuse to operate
                # merely because chmod is unavailable.
                return

    def available(self) -> bool:
        try:
            self._ensure_dir()
            return True
        except (OSError, StoreUnavailable) as exc:
            logger.warning("sutra: store unavailable (%s); originals will not be retained", exc)
            return False

    # -- accounting ---------------------------------------------------------

    def _accounting_key(self) -> str:
        return os.path.abspath(self.dir)

    @contextmanager
    def _mutation(self):
        """Keep admission, publication and cleanup under the same OS lock.

        The lock file is shared with sutra-store. Closing the descriptor
        releases the lock even on a crash. Never remove the file while live.
        """
        with self._write_lock:
            pid = os.getpid()
            if self._locked_pid == pid:
                yield  # put -> prune -> delete
                return
            self._ensure_dir()
            path = os.path.join(self.dir, ".sutra.lock")
            if os.path.islink(path):
                raise StoreUnavailable("invalid store lock")
            flags = os.O_RDWR | os.O_CREAT | O_NOFOLLOW | getattr(os, "O_BINARY", 0)
            fd = os.open(path, flags, 0o600)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (os.name == "posix" and info.st_uid != os.geteuid())):
                    raise StoreUnavailable("invalid store lock")
                _lock_file(fd)
                key = self._accounting_key()
                previous = os.read(fd, 25)
                if previous and (len(previous) != 24 or not previous.startswith(b"SUTRA01:")):
                    raise StoreUnavailable("unrecognized store lock")
                with _ACCOUNTING_LOCK:
                    usage = _ACCOUNTING.get(key)
                    if not previous or usage is None or usage.cookie != previous:
                        _ACCOUNTING.pop(key, None)
                # A fresh cookie on each transaction also distinguishes a
                # forked writer that inherited a copy of the counters.
                cookie = b"SUTRA01:" + secrets.token_bytes(16)
                os.lseek(fd, 0, os.SEEK_SET)
                if os.write(fd, cookie) != len(cookie):
                    raise StoreUnavailable("incomplete store lock")
                self._locked_pid = pid
                yield
                with _ACCOUNTING_LOCK:
                    if key in _ACCOUNTING:
                        _ACCOUNTING[key].cookie = cookie
            finally:
                self._locked_pid = None
                os.close(fd)

    def _ensure_accounting(self, now: float) -> None:
        """Seed the counters from disk once per process for this directory.

        The seeding sweep also expires entries and drops orphans, so the one
        O(store) scan a process pays per directory does the housekeeping too.
        """
        key = self._accounting_key()
        with _ACCOUNTING_LOCK:
            if key in _ACCOUNTING:
                return
        self.prune(now=now)
        # First write in a process also sweeps legacy plaintext entries into
        # the encrypted format; migration failures leave them readable and are
        # deferred rather than written as new plaintext.
        try:
            self._migrate_legacy_scan(now=now)
        except (OSError, StoreUnavailable):
            logger.debug("sutra: deferred legacy store migration")

    def _note_write(self, size: int, now: float) -> bool:
        """Count a new entry; True when a full sweep is due."""
        key = self._accounting_key()
        with _ACCOUNTING_LOCK:
            usage = _ACCOUNTING.setdefault(key, _Accounting())
            usage.entries += 1
            usage.bytes += size
            usage.writes += 1
            over = (usage.entries > self.config.max_entries
                    or usage.bytes > self.config.max_bytes)
            due = (usage.writes >= _SWEEP_EVERY_WRITES
                   or now - usage.swept_at >= _SWEEP_INTERVAL_SECONDS)
            return over or due

    def _note_removed(self, size: int) -> None:
        key = self._accounting_key()
        with _ACCOUNTING_LOCK:
            usage = _ACCOUNTING.get(key)
            if usage is not None:
                usage.entries = max(0, usage.entries - 1)
                usage.bytes = max(0, usage.bytes - max(0, size))

    # -- writes -------------------------------------------------------------

    def put(self, text: str, *, tool_name: str = "", session_id: str = "",
            now: float | None = None,
            entry_id: str | None = None) -> Entry | None:
        """Retain ``text`` and keep the store inside its budget, atomically.

        ``entry_id`` is public on purpose: a caller that derives the id from
        the payload (content addressing) can name it in a marker before the
        write is committed, and a repeat of the same payload resolves to the
        entry the earlier call wrote instead of
        a second copy. An existing, readable entry under that id is reused
        as-is; its data file is never rewritten.
        """
        if not self.config.enabled:
            return None
        try:
            data = text.encode("utf-8")
        except UnicodeEncodeError:
            return None
        if len(data) > self.config.max_entry_bytes:
            return None
        if entry_id is not None and not ID_RE.match(str(entry_id)):
            logger.warning("sutra: refusing an invalid explicit store id")
            return None
        stored_len = len(data) + _RECORD_OVERHEAD
        if entry_id is None and stored_len > self.config.max_bytes:
            return None
        created = time.time() if now is None else now
        digest = hashlib.sha256(data).hexdigest()
        try:
            with self._mutation():
                return self._put(data, digest, created, entry_id, tool_name, session_id)
        except (OSError, StoreUnavailable):
            logger.warning("sutra: could not retain an original (recovery store unavailable)")
            return None

    def _put(self, data: bytes, digest: str, created: float, entry_id: str | None,
             tool_name: str, session_id: str) -> Entry | None:
        stored_len = len(data) + _RECORD_OVERHEAD
        if entry_id is not None:
            existing, readable = self._existing(entry_id, len(data), digest,
                                                now=created)
            if existing is not None:
                # The id is derived from the bytes, so a second tool reaching
                # the same payload reuses this entry. Its ``tool``/``session_id``
                # stay the writer's provenance; the caller is appended to
                # ``callers`` instead of replacing it, and the data file is not
                # rewritten.
                if existing.version == 1:
                    current = self._read_meta(entry_id)
                    if current is not None:
                        outcome = self._migrate_v1_entry(entry_id, current, now=created)
                        if outcome in ("migrated", "changed"):
                            fresh_meta = self._read_meta(entry_id)
                            fields = (self._parse_meta_fields(entry_id, fresh_meta)
                                      if fresh_meta is not None else None)
                            if fields is not None and fields["version"] == 2:
                                existing = replace(
                                    existing,
                                    version=2,
                                    stored_bytes=fields["stored_bytes"],
                                    key_id=fields["key_id"],
                                    owners=_owners(fresh_meta),
                                )
                self._record_caller(entry_id, tool_name, session_id)
                updated = self._read_meta(entry_id)
                if updated is not None:
                    return replace(existing, owners=_owners(updated))
                return existing
            if readable:
                # A readable entry under this id holds different bytes. It was
                # written under an id another marker may already quote, so it
                # is never overwritten; the caller keeps the original instead.
                logger.warning(
                    "sutra: explicit store id already holds other bytes; not overwriting")
                return None
            data_path = self.data_path(entry_id)
            meta_path = self.meta_path(entry_id)
        else:  # direct Store.put() with no content-addressed id from the caller
            entry_id = "su_" + secrets.token_hex(16)
            data_path = self.data_path(entry_id)
            meta_path = self.meta_path(entry_id)
        if stored_len > self.config.max_bytes:
            return None
        try:
            # No new plaintext is ever written: fail closed if the keyring or
            # the crypto primitive is unavailable.
            self._ensure_accounting(created)
            keyring = self._ensure_keyring(create=True)
            blob = _crypto.seal(data, entry_id, len(data), digest, keyring)
            if len(blob) != stored_len:
                raise _crypto.RecordCorrupt("unexpected encrypted record length")
            meta = {
                "id": entry_id,
                "created_at": created,
                "original_bytes": len(data),
                "stored_bytes": stored_len,
                "sha256": digest,
                "tool": str(tool_name or "")[:64],
                "session_id": str(session_id or "")[:64],
                "version": 2,
                "encryption": {
                    "format": _crypto.RECORD_FORMAT,
                    "algorithm": _crypto.RECORD_ALGORITHM_NAME,
                    "key_id": keyring.active_key_id,
                },
            }
            # Meta last: a data file without meta is invisible to readers.
            self._write_atomic(data_path, blob)
            self._write_atomic(meta_path,
                               json.dumps(meta, sort_keys=True).encode("utf-8"))
            # Remember what we retained so sweeps can age and size this entry
            # from memory instead of re-reading its metadata file every time.
            try:
                meta_mtime = os.stat(meta_path).st_mtime
            except OSError:
                meta_mtime = created
            key = self._accounting_key()
            with _ACCOUNTING_LOCK:
                usage = _ACCOUNTING.setdefault(key, _Accounting())
                usage.index[entry_id] = (created, stored_len, meta_mtime)
            # Enforce the budget *after* writing, so the store is never over the
            # limit while a marker claims the original is available. Most writes
            # are under budget and skip the sweep entirely.
            if self._note_write(stored_len, created):
                self.prune(now=created)
            if not os.path.exists(data_path):
                return None
        except (OSError, StoreUnavailable) as exc:
            # Never leave half an entry behind: the data file is useless without
            # its metadata and would occupy quota until the next sweep.
            self._unlink(data_path)
            self._unlink(meta_path)
            logger.warning("sutra: could not retain an original (%s)", exc)
            return None
        except BaseException:
            self._unlink(data_path)
            self._unlink(meta_path)
            raise
        return Entry(
            id=entry_id,
            original_bytes=len(data),
            sha256=meta["sha256"],
            created_at=created,
            data_path=self.data_path(entry_id),
            meta_path=self.meta_path(entry_id),
            tool=meta["tool"],
            session_id=meta["session_id"],
            owners=_owners(meta),
            version=2,
            stored_bytes=stored_len,
            key_id=keyring.active_key_id,
        )

    def _record_caller(self, entry_id: str, tool_name: str,
                       session_id: str) -> None:
        """Append the caller to a reused, content-addressed entry's metadata.

        The id is derived from the payload, so the same bytes reached from a
        different tool or session resolve to the same entry. The writer that
        created it ("tool"/"session_id") is provenance and never rewritten;
        each later reference is appended to ``callers`` so an operator can see
        every consumer instead of only the last one. The data file is never
        rewritten, and a metadata failure cannot fail the write.
        """
        meta = self._read_meta(entry_id)
        if meta is None:
            return
        tool = str(tool_name or "")[:64]
        session = str(session_id or "")[:64]
        callers = meta.get("callers")
        if not isinstance(callers, list):
            callers = []
            writer = {
                "tool": str(meta.get("tool") or "")[:64],
                "session_id": str(meta.get("session_id") or "")[:64],
            }
            if writer["tool"] or writer["session_id"]:
                callers.append(writer)
        if callers and callers[-1].get("tool") == tool \
                and callers[-1].get("session_id") == session:
            return
        callers.append({"tool": tool, "session_id": session,
                        "at": round(time.time(), 3)})
        updated = dict(meta)
        updated["callers"] = callers[-_CALLERS_MAX:]
        try:
            self._write_atomic(self.meta_path(entry_id),
                               json.dumps(updated, sort_keys=True)
                               .encode("utf-8"))
        except OSError:  # pragma: no cover - best effort observability
            logger.warning("sutra: could not record store entry caller")

    def _existing(self, entry_id: str, size: int, digest: str,
                  now: float) -> tuple[Entry | None, bool]:
        """The entry already stored under ``entry_id`` and whether it is readable.

        ``(entry, True)`` is a reuse hit; ``(None, True)`` means a readable
        entry holds different or unverified bytes and cannot be overwritten;
        ``(None, False)`` means there is nothing usable to reuse and the id is
        free (an expired or truncated entry is removed first, exactly as a
        lookup would).
        """
        meta = self._read_meta(entry_id)
        if meta is None:
            return None, False
        fields = self._parse_meta_fields(entry_id, meta)
        if fields is None:
            if "encryption" in meta or meta.get("version") == 2:
                self.delete(entry_id)
                return None, False
            try:
                created = float(meta.get("created_at") or 0)
                stored = int(meta.get("original_bytes") or 0)
            except (TypeError, ValueError):
                self.delete(entry_id)
                return None, False
            fields = {"version": 1, "created": created, "original_bytes": stored,
                      "stored_bytes": stored, "sha256": str(meta.get("sha256") or ""),
                      "key_id": ""}
        created = fields["created"]
        stored = fields["original_bytes"]
        if fields["version"] == 1:
            try:
                info = os.lstat(self.data_path(entry_id))
                if (stat.S_ISREG(info.st_mode)
                        and info.st_size == stored + _RECORD_OVERHEAD
                        and os.path.getsize(self.data_path(entry_id)) != stored):
                    outcome = self._recover_crash_window(entry_id, meta)
                    if outcome == "ok":
                        meta = self._read_meta(entry_id)
                        fields = (self._parse_meta_fields(entry_id, meta)
                                  if meta is not None else None)
                        if fields is None:
                            return None, True
                    else:
                        # Never overwrite an entry whose crash window could not
                        # be resolved here (key unavailable, concurrent change).
                        return None, True
            except OSError as exc:
                logger.debug("sutra: crash-window inspection failed (%s)",
                             exc.__class__.__name__)
        if stored != size:
            # The id came from the caller, so a live entry under it may
            # already be quoted by a marker; replace it with neither the old
            # bytes nor the new ones.
            return None, True
        if self.config.ttl_hours > 0 and now - created > self.config.ttl_hours * 3_600:
            self.delete(entry_id)
            return None, False
        if fields["version"] == 2:
            try:
                keyring = self._require_keyring()
            except (_crypto.KeyUnavailable, _crypto.CryptoUnavailable) as exc:
                logger.warning("sutra: encrypted store entry cannot be verified (%s)", exc)
                return None, True
            if fields["key_id"] not in keyring.keys:
                return None, True
            try:
                info = os.lstat(self.data_path(entry_id))
                if not stat.S_ISREG(info.st_mode):
                    return None, True
                if info.st_size != fields["stored_bytes"]:
                    # Interrupted or truncated write: never reuse a partial entry.
                    self.delete(entry_id)
                    return None, False
            except OSError:
                self.delete(entry_id)  # orphaned meta: no data file behind it
                return None, False
            if fields["key_id"] != keyring.active_key_id:
                try:
                    header = self._read_record_header(
                        entry_id, fields["stored_bytes"])
                except (OSError, _crypto.CryptoError):
                    return None, True
                if header.key_id != fields["key_id"]:
                    outcome, _ = self._recover_v2_crash_window(entry_id, meta)
                    if outcome != "ok":
                        return None, True
                    meta = self._read_meta(entry_id)
                    fields = (self._parse_meta_fields(entry_id, meta)
                              if meta is not None else None)
                    if fields is None or fields["version"] != 2:
                        return None, True
                    created = fields["created"]
                    size = fields["original_bytes"]
            if fields["sha256"] != digest:
                return None, True
            entry = Entry(
                id=entry_id,
                original_bytes=size,
                sha256=digest,
                created_at=created,
                data_path=self.data_path(entry_id),
                meta_path=self.meta_path(entry_id),
                tool=str(meta.get("tool") or ""),
                session_id=str(meta.get("session_id") or ""),
                owners=_owners(meta),
                version=2,
                stored_bytes=fields["stored_bytes"],
                key_id=fields["key_id"],
            )
            if not self.verify(entry):
                return None, True
            return entry, True
        try:
            info = os.lstat(self.data_path(entry_id))
            if not stat.S_ISREG(info.st_mode):
                return None, True
            if info.st_size != size:
                # Interrupted or truncated write: never reuse a partial entry.
                self.delete(entry_id)
                return None, False
        except OSError:
            self.delete(entry_id)  # orphaned meta: no data file behind it
            return None, False
        if fields["sha256"] != digest:
            return None, True
        entry = Entry(
            id=entry_id,
            original_bytes=size,
            sha256=digest,
            created_at=created,
            data_path=self.data_path(entry_id),
            meta_path=self.meta_path(entry_id),
            tool=str(meta.get("tool") or ""),
            session_id=str(meta.get("session_id") or ""),
            owners=_owners(meta),
        )
        # The metadata alone cannot prove a previous write still matches.
        # Keep the full output if we cannot verify the on-disk original.
        if not self.verify(entry):
            return None, True
        return entry, True

    @staticmethod
    def _v2_meta_from(meta: dict[str, Any], entry_id: str, stored_bytes: int,
                      key_id: str) -> dict[str, Any]:
        updated = dict(meta)
        updated["id"] = entry_id
        updated["version"] = 2
        updated["stored_bytes"] = stored_bytes
        updated["encryption"] = {
            "format": _crypto.RECORD_FORMAT,
            "algorithm": _crypto.RECORD_ALGORITHM_NAME,
            "key_id": key_id,
        }
        return updated

    def _update_accounting_size(self, entry_id: str, created: float,
                                size: int) -> None:
        key = self._accounting_key()
        try:
            meta_mtime = os.stat(self.meta_path(entry_id)).st_mtime
        except OSError:
            meta_mtime = created
        with _ACCOUNTING_LOCK:
            usage = _ACCOUNTING.get(key)
            if usage is not None:
                previous = usage.index.get(entry_id)
                if previous is not None:
                    usage.bytes = max(0, usage.bytes - previous[1] + size)
                usage.index[entry_id] = (created, size, meta_mtime)

    def _migrate_v1_entry(self, entry_id: str, meta: dict[str, Any],
                          now: float | None = None) -> str:
        """Encrypt one legacy v1 plaintext entry in place.

        Returns ``migrated``, ``deferred`` (key/crypto unavailable, plaintext
        still readable), ``changed`` (metadata moved; retry), ``corrupt`` or
        ``missing``.
        """
        try:
            with self._mutation():
                current = self._read_meta(entry_id)
                if current is None:
                    return "missing"
                if current != meta:
                    return "changed"
                fields = self._parse_meta_fields(entry_id, current)
                if fields is None or fields["version"] != 1:
                    return "changed" if fields is not None else "corrupt"
                original = fields["original_bytes"]
                digest = fields["sha256"]
                try:
                    fd = os.open(self.data_path(entry_id),
                                 os.O_RDONLY | O_NOFOLLOW
                                 | getattr(os, "O_BINARY", 0))
                    with os.fdopen(fd, "rb") as fh:
                        info = os.fstat(fh.fileno())
                        if not stat.S_ISREG(info.st_mode):
                            return "corrupt"
                        plaintext = fh.read(original + 1)
                except OSError:
                    return "missing"
                if len(plaintext) != original:
                    return "corrupt"
                if not _crypto.SHA256_HEX_RE.match(digest) \
                        or hashlib.sha256(plaintext).hexdigest() != digest:
                    return "corrupt"
                try:
                    keyring = self._ensure_keyring(create=True)
                except (_crypto.CryptoUnavailable, _crypto.KeyUnavailable) as exc:
                    logger.warning(
                        "sutra: legacy plaintext entry cannot be encrypted yet (%s)",
                        exc)
                    return "deferred"
                blob = _crypto.seal(plaintext, entry_id, original, digest, keyring)
                updated = self._v2_meta_from(current, entry_id, len(blob),
                                             keyring.active_key_id)
                updated["original_bytes"] = original
                updated["sha256"] = digest
                try:
                    self._write_atomic(self.data_path(entry_id), blob)
                except OSError:
                    logger.warning("sutra: legacy store entry encryption failed")
                    return "deferred"
                try:
                    self._write_atomic(
                        self.meta_path(entry_id),
                        json.dumps(updated, sort_keys=True).encode("utf-8"))
                except OSError:
                    # Data is encrypted but metadata is still v1: the crash
                    # window recovery completes it on the next access.
                    logger.warning("sutra: legacy store entry metadata update failed")
                    return "changed"
                self._update_accounting_size(entry_id, fields["created"], len(blob))
                return "migrated"
        except (OSError, StoreUnavailable):
            logger.warning("sutra: legacy store entry migration failed")
            return "deferred"

    def _recover_crash_window(self, entry_id: str, meta: dict[str, Any]) -> str:
        """Complete v2 metadata when data was encrypted but v1 meta remained."""
        try:
            with self._mutation():
                current = self._read_meta(entry_id)
                if current is None:
                    return "missing"
                if current != meta:
                    return "changed"
                fields = self._parse_meta_fields(entry_id, current)
                if fields is None:
                    return "corrupt"
                original = fields["original_bytes"]
                digest = fields["sha256"]
                if not ID_RE.match(entry_id) or not _crypto.SHA256_HEX_RE.match(digest):
                    return "corrupt"
                try:
                    keyring = self._require_keyring()
                except (_crypto.CryptoUnavailable, _crypto.KeyUnavailable) as exc:
                    logger.warning("sutra: encrypted store entry unavailable (%s)", exc)
                    return "unavailable"
                expected = original + _RECORD_OVERHEAD
                if expected > _MAX_DECRYPT_BYTES:
                    return "corrupt"
                try:
                    fd = os.open(self.data_path(entry_id),
                                 os.O_RDONLY | O_NOFOLLOW
                                 | getattr(os, "O_BINARY", 0))
                    with os.fdopen(fd, "rb") as fh:
                        info = os.fstat(fh.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_size != expected:
                            return "corrupt"
                        blob = fh.read(expected + 1)
                except OSError:
                    return "missing"
                if len(blob) != expected:
                    return "corrupt"
                try:
                    header = _crypto.parse_header(blob)
                    plaintext = _crypto.open_record(
                        blob, entry_id, original, digest, keyring,
                        expected_key_id=header.key_id)
                except (_crypto.CryptoError, OSError):
                    return "corrupt"
                if hashlib.sha256(plaintext).hexdigest() != digest:
                    return "corrupt"
                updated = self._v2_meta_from(current, entry_id, len(blob),
                                             header.key_id)
                updated["original_bytes"] = original
                updated["sha256"] = digest
                try:
                    self._write_atomic(
                        self.meta_path(entry_id),
                        json.dumps(updated, sort_keys=True).encode("utf-8"))
                except OSError:
                    return "changed"
                self._update_accounting_size(entry_id, fields["created"], len(blob))
                return "ok"
        except (OSError, StoreUnavailable):
            logger.warning("sutra: store crash-window recovery failed")
            return "deferred"

    def _recover_v2_crash_window(
            self, entry_id: str,
            meta: dict[str, Any]) -> tuple[str, bytes | None]:
        """Repair v2 metadata when rewrap wrote data under another valid key.

        The record must parse, both the metadata and header key ids must be in
        the keyring, and the record must authenticate under the header key id
        with the full AAD, tag and plaintext SHA-256 checks before metadata is
        rewritten under the store lock. Every other metadata field is kept.
        """
        try:
            with self._mutation():
                current = self._read_meta(entry_id)
                if current is None:
                    return "missing", None
                if current != meta:
                    return "changed", None
                fields = self._parse_meta_fields(entry_id, current)
                if fields is None or fields["version"] != 2:
                    return "corrupt", None
                original = fields["original_bytes"]
                digest = fields["sha256"]
                if not ID_RE.match(entry_id) or not _crypto.SHA256_HEX_RE.match(digest):
                    return "corrupt", None
                try:
                    keyring = self._require_keyring()
                except (_crypto.CryptoUnavailable, _crypto.KeyUnavailable) as exc:
                    logger.warning("sutra: encrypted store entry unavailable (%s)", exc)
                    return "unavailable", None
                if fields["key_id"] not in keyring.keys:
                    return "unavailable", None
                expected = original + _RECORD_OVERHEAD
                if expected > _MAX_DECRYPT_BYTES:
                    return "corrupt", None
                try:
                    fd = os.open(self.data_path(entry_id),
                                 os.O_RDONLY | O_NOFOLLOW
                                 | getattr(os, "O_BINARY", 0))
                    with os.fdopen(fd, "rb") as fh:
                        info = os.fstat(fh.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_size != expected:
                            return "corrupt", None
                        blob = fh.read(expected + 1)
                except OSError:
                    return "missing", None
                if len(blob) != expected:
                    return "corrupt", None
                try:
                    header = _crypto.parse_header(blob)
                except _crypto.CryptoError:
                    return "corrupt", None
                if header.key_id == fields["key_id"]:
                    return "changed", None
                if header.key_id not in keyring.keys:
                    return "unavailable", None
                try:
                    plaintext = _crypto.open_record(
                        blob, entry_id, original, digest, keyring,
                        expected_key_id=header.key_id)
                except _crypto.KeyUnavailable:
                    return "unavailable", None
                except (_crypto.CryptoError, OSError):
                    return "corrupt", None
                if hashlib.sha256(plaintext).hexdigest() != digest:
                    return "corrupt", None
                updated = self._v2_meta_from(current, entry_id, len(blob),
                                             header.key_id)
                updated["original_bytes"] = original
                updated["sha256"] = digest
                try:
                    self._write_atomic(
                        self.meta_path(entry_id),
                        json.dumps(updated, sort_keys=True).encode("utf-8"))
                except OSError:
                    return "changed", None
                self._update_accounting_size(entry_id, fields["created"], len(blob))
                return "ok", plaintext
        except (OSError, StoreUnavailable):
            logger.warning("sutra: store crash-window recovery failed")
            return "deferred", None

    def _read_record_header(self, entry_id: str,
                            expected_size: int) -> _crypto.RecordHeader:
        """Read and parse one record header without following symlinks."""
        fd = os.open(self.data_path(entry_id), os.O_RDONLY | O_NOFOLLOW
                     | getattr(os, "O_BINARY", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise _crypto.RecordCorrupt("encrypted entry is not a regular file")
            if info.st_size != expected_size:
                raise _crypto.RecordCorrupt(
                    "encrypted record length does not match metadata")
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                head = fh.read(_crypto.RECORD_HEADER_BYTES)
        finally:
            if fd != -1:
                try:
                    os.close(fd)
                except OSError as exc:
                    logger.debug("sutra: record header descriptor close failed (%s)",
                                 exc.__class__.__name__)
        if len(head) != _crypto.RECORD_HEADER_BYTES:
            raise _crypto.RecordCorrupt("encrypted record is truncated")
        return _crypto.parse_header(head)

    def _migrate_legacy_scan(self, now: float | None = None) -> dict[str, int]:
        report = {"migrated": 0, "deferred": 0, "corrupt": 0, "failed": 0}
        try:
            names = os.listdir(self.dir)
        except OSError:
            return report
        for name in names:
            if not name.endswith(META_SUFFIX) or name.startswith(TMP_PREFIX):
                continue
            stem = name[:-len(META_SUFFIX)]
            if not ID_RE.match(stem):
                continue
            meta = self._read_meta(stem)
            if meta is None:
                continue
            fields = self._parse_meta_fields(stem, meta)
            if fields is None:
                continue
            if fields["version"] == 2:
                continue
            outcome = self._migrate_v1_entry(stem, meta, now=now)
            if outcome == "migrated":
                report["migrated"] += 1
            elif outcome == "deferred":
                report["deferred"] += 1
            elif outcome in ("corrupt", "missing"):
                report["corrupt"] += 1
        return report

    def migrate_legacy(self, now: float | None = None) -> dict[str, int]:
        """Encrypt every legacy v1 plaintext entry under the store lock."""
        if not self.config.enabled:
            return {"migrated": 0, "deferred": 0, "corrupt": 0, "failed": 0}
        try:
            with self._mutation():
                report = self._migrate_legacy_scan(now=now)
                if report["migrated"]:
                    self.prune(now=now)
                return report
        except (OSError, StoreUnavailable):
            logger.warning("sutra: legacy store migration failed (store unavailable)")
            return {"migrated": 0, "deferred": 0, "corrupt": 0, "failed": 1}

    def rotate_key(self) -> str | None:
        """Add a new active key while retaining old keys for existing entries."""
        if not self.config.enabled:
            return None
        try:
            if not _crypto.crypto_available():
                raise _crypto.CryptoUnavailable("store encryption is unavailable")
            with self._mutation():
                status, keyring, reason = self._keyring_status()
                if status == "invalid":
                    logger.warning("sutra: store key file is invalid; not rotating")
                    return None
                if status == "missing":
                    if self._has_encrypted_entries():
                        logger.warning(
                            "sutra: store key file is missing for encrypted entries; not rotating")
                        return None
                    fresh = _crypto.new_keyring()
                    try:
                        _crypto.create_keyring_file(self.key_path(), fresh)
                    except OSError:
                        logger.warning("sutra: could not create store key file")
                        return None
                    return fresh.active_key_id
                if keyring is None:
                    logger.warning("sutra: store key file is unreadable; not rotating")
                    return None
                if len(keyring.keys) >= _crypto.MAX_KEYRING_KEYS:
                    logger.warning("sutra: store keyring is full; not rotating")
                    return None
                key_id, key = _crypto.new_key()
                while key_id in keyring.keys:
                    key_id, key = _crypto.new_key()
                updated = _crypto.Keyring(
                    active_key_id=key_id,
                    keys={**keyring.keys, key_id: key},
                )
                _crypto.replace_keyring_file(self.key_path(), updated)
                return key_id
        except (OSError, StoreUnavailable) as exc:
            logger.warning("sutra: could not rotate store key (%s)",
                           type(exc).__name__)
            return None

    def rewrap(self) -> int:
        """Re-encrypt every v2 entry under the active key with fresh nonces."""
        if not self.config.enabled:
            return 0
        count = 0
        try:
            if not _crypto.crypto_available():
                raise _crypto.CryptoUnavailable("store encryption is unavailable")
            with self._mutation():
                keyring = self._require_keyring()
                try:
                    names = sorted(os.listdir(self.dir))
                except OSError:
                    return 0
                for name in names:
                    if not name.endswith(META_SUFFIX) or name.startswith(TMP_PREFIX):
                        continue
                    entry_id = name[:-len(META_SUFFIX)]
                    if not ID_RE.match(entry_id):
                        continue
                    meta = self._read_meta(entry_id)
                    if meta is None:
                        continue
                    fields = self._parse_meta_fields(entry_id, meta)
                    if fields is None or fields["version"] != 2:
                        continue
                    if fields["key_id"] == keyring.active_key_id:
                        continue
                    entry = Entry(
                        id=entry_id,
                        original_bytes=fields["original_bytes"],
                        sha256=fields["sha256"],
                        created_at=fields["created"],
                        data_path=self.data_path(entry_id),
                        meta_path=self.meta_path(entry_id),
                        version=2,
                        stored_bytes=fields["stored_bytes"],
                        key_id=fields["key_id"],
                    )
                    try:
                        plaintext = self._read_plaintext(entry)
                    except (OSError, StoreUnavailable):
                        logger.warning("sutra: could not rewrap a store entry; left unchanged")
                        continue
                    blob = _crypto.seal(plaintext, entry_id, fields["original_bytes"],
                                        fields["sha256"], keyring)
                    updated = self._v2_meta_from(meta, entry_id, len(blob),
                                                 keyring.active_key_id)
                    updated["original_bytes"] = fields["original_bytes"]
                    updated["sha256"] = fields["sha256"]
                    try:
                        self._write_atomic(self.data_path(entry_id), blob)
                        self._write_atomic(
                            self.meta_path(entry_id),
                            json.dumps(updated, sort_keys=True).encode("utf-8"))
                    except OSError:
                        logger.warning("sutra: could not rewrap a store entry; stopped")
                        break
                    self._update_accounting_size(entry_id, fields["created"], len(blob))
                    count += 1
            return count
        except (OSError, StoreUnavailable) as exc:
            logger.warning("sutra: could not rewrap store entries (%s)",
                           type(exc).__name__)
            return count

    def _write_atomic(self, path: str, data: bytes) -> None:
        tmp = os.path.join(
            os.path.dirname(path),
            f"{TMP_PREFIX}{os.path.basename(path)}-{os.getpid()}-{secrets.token_hex(4)}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            # Atomic rename: a reader sees the old state or the complete new file,
            # never a half-written one. No fsync: this is a cache, and a lost
            # entry is reported as missing rather than served wrong.
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def delete(self, entry_id: str) -> None:
        if not ID_RE.match(str(entry_id or "")):
            return
        if not os.path.isdir(self.dir):
            return
        try:
            with self._mutation():
                self._delete(entry_id)
        except (OSError, StoreUnavailable):
            logger.debug("sutra: recovery store unavailable for deletion")

    def _delete(self, entry_id: str) -> None:
        data_path = self.data_path(entry_id)
        try:
            size = os.path.getsize(data_path)
        except OSError:
            size = 0
        removed = False
        for path in (data_path, self.meta_path(entry_id)):
            try:
                os.unlink(path)
                removed = removed or path == data_path
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.debug("sutra: could not delete %s (%s)", path, exc)
        if removed:
            self._note_removed(size)
            key = self._accounting_key()
            with _ACCOUNTING_LOCK:
                usage = _ACCOUNTING.get(key)
                if usage is not None:
                    usage.index.pop(entry_id, None)

    # -- reads --------------------------------------------------------------

    def _discard_observed(self, entry_id: str, observed: dict[str, Any]) -> None:
        # A writer may already have replaced an expired or damaged pair.
        try:
            with self._mutation():
                if self._read_meta(entry_id) == observed:
                    self._delete(entry_id)
        except (OSError, StoreUnavailable):
            logger.debug("sutra: deferred recovery cleanup")

    def get(self, entry_id: str, now: float | None = None) -> Lookup:
        """Look up a retained original, enforcing the TTL."""
        if not ID_RE.match(str(entry_id or "")):
            self._telemetry.record_recovery("invalid")
            return Lookup(None, "invalid")
        if not self.config.enabled:
            self._telemetry.record_recovery("unavailable")
            return Lookup(None, "unavailable")
        now = time.time() if now is None else now
        meta_path = self.meta_path(entry_id)
        for _attempt in range(3):
            meta = self._read_meta(entry_id)
            if meta is None:
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            fields = self._parse_meta_fields(entry_id, meta)
            if fields is None:
                if "encryption" in meta or meta.get("version") == 2:
                    self._discard_observed(entry_id, meta)
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            created = fields["created"]
            size = fields["original_bytes"]
            if self.config.ttl_hours > 0 and now - created > self.config.ttl_hours * 3_600:
                self._discard_observed(entry_id, meta)
                _record_cleanup({"expired": 1, "bytes": fields["stored_bytes"]})
                self._telemetry.record_recovery("expired")
                return Lookup(None, "expired")
            if fields["version"] == 2:
                try:
                    keyring = self._require_keyring()
                except _crypto.CryptoUnavailable as exc:
                    logger.warning("sutra: encrypted store entry unavailable (%s)", exc)
                    self._telemetry.record_recovery("unavailable")
                    return Lookup(None, "unavailable", reason="crypto")
                except _crypto.KeyUnavailable as exc:
                    logger.warning("sutra: encrypted store entry unavailable (%s)", exc)
                    self._telemetry.record_recovery("unavailable")
                    return Lookup(None, "unavailable", reason="key")
                if fields["key_id"] not in keyring.keys:
                    logger.warning(
                        "sutra: encrypted store entry references a key id not in the keyring")
                    self._telemetry.record_recovery("unavailable")
                    return Lookup(None, "unavailable", reason="key")
                try:
                    info = os.lstat(self.data_path(entry_id))
                    if not stat.S_ISREG(info.st_mode):
                        self._discard_observed(entry_id, meta)
                        self._telemetry.record_recovery("missing")
                        return Lookup(None, "missing")
                    if info.st_size != fields["stored_bytes"]:
                        # Interrupted or truncated write: never serve a partial original.
                        self._discard_observed(entry_id, meta)
                        self._telemetry.record_recovery("missing")
                        return Lookup(None, "missing")
                except OSError:
                    self._discard_observed(entry_id, meta)  # orphaned meta
                    self._telemetry.record_recovery("missing")
                    return Lookup(None, "missing")
                if fields["key_id"] != keyring.active_key_id:
                    try:
                        header = self._read_record_header(
                            entry_id, fields["stored_bytes"])
                    except (OSError, _crypto.CryptoError):
                        header = None
                    if header is not None and header.key_id != fields["key_id"]:
                        outcome, _ = self._recover_v2_crash_window(entry_id, meta)
                        if outcome in ("ok", "changed"):
                            continue
                        if outcome == "unavailable":
                            self._telemetry.record_recovery("unavailable")
                            return Lookup(None, "unavailable", reason="key")
                        self._discard_observed(entry_id, meta)
                        self._telemetry.record_recovery("missing")
                        return Lookup(None, "missing")
                self._telemetry.record_recovery("ok")
                return Lookup(Entry(
                    id=entry_id,
                    original_bytes=size,
                    sha256=fields["sha256"],
                    created_at=created,
                    data_path=self.data_path(entry_id),
                    meta_path=meta_path,
                    tool=str(meta.get("tool") or ""),
                    session_id=str(meta.get("session_id") or ""),
                    owners=_owners(meta),
                    version=2,
                    stored_bytes=fields["stored_bytes"],
                    key_id=fields["key_id"],
                ), "ok")
            # Legacy v1 plaintext entry.
            try:
                info = os.lstat(self.data_path(entry_id))
            except OSError:
                self._discard_observed(entry_id, meta)  # orphaned meta
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            if not stat.S_ISREG(info.st_mode):
                self._discard_observed(entry_id, meta)
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            if info.st_size == size + _RECORD_OVERHEAD:
                outcome = self._recover_crash_window(entry_id, meta)
                if outcome in ("ok", "changed"):
                    continue
                if outcome == "unavailable":
                    self._telemetry.record_recovery("unavailable")
                    return Lookup(None, "unavailable", reason="key")
                self._discard_observed(entry_id, meta)
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            if info.st_size != size:
                # Interrupted or truncated write: never serve a partial original.
                self._discard_observed(entry_id, meta)
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            outcome = self._migrate_v1_entry(entry_id, meta, now=now)
            if outcome in ("migrated", "changed"):
                continue
            if outcome in ("missing", "corrupt"):
                self._discard_observed(entry_id, meta)
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
            # "deferred": key or crypto unavailable. Legacy plaintext is still
            # readable; no new plaintext is written and migration waits.
            self._telemetry.record_recovery("ok")
            return Lookup(Entry(
                id=entry_id,
                original_bytes=size,
                sha256=fields["sha256"],
                created_at=created,
                data_path=self.data_path(entry_id),
                meta_path=meta_path,
                tool=str(meta.get("tool") or ""),
                session_id=str(meta.get("session_id") or ""),
                owners=_owners(meta),
            ), "ok")
        self._telemetry.record_recovery("missing")
        return Lookup(None, "missing")

    def _read_plaintext(self, entry: Entry) -> bytes:
        """Read and authenticate the whole entry once, bounded."""
        encrypted = entry.version >= 2 or bool(entry.key_id)
        if not encrypted:
            bound = min(max(entry.original_bytes, 0) + 1,
                        _MAX_DECRYPT_BYTES + 1)
            fd = os.open(entry.data_path, os.O_RDONLY | O_NOFOLLOW
                         | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "rb") as fh:
                return fh.read(bound)
        if not ID_RE.match(entry.id or "") or not _crypto.SHA256_HEX_RE.match(entry.sha256):
            raise _crypto.RecordCorrupt("invalid encrypted entry metadata")
        expected = entry.original_bytes + _RECORD_OVERHEAD
        if entry.original_bytes < 0 or expected > _MAX_DECRYPT_BYTES:
            raise _crypto.RecordCorrupt("encrypted entry exceeds the read bound")
        fd = os.open(entry.data_path, os.O_RDONLY | O_NOFOLLOW
                     | getattr(os, "O_BINARY", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise _crypto.RecordCorrupt("encrypted entry is not a regular file")
            if info.st_size != expected:
                raise _crypto.RecordCorrupt("encrypted record length does not match metadata")
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                blob = fh.read(expected + 1)
        finally:
            if fd != -1:
                try:
                    os.close(fd)
                except OSError as exc:
                    logger.debug("sutra: encrypted record descriptor close failed (%s)",
                                 exc.__class__.__name__)
        if len(blob) != expected:
            raise _crypto.RecordCorrupt("encrypted record is truncated")
        header = _crypto.parse_header(blob)
        keyring = self._require_keyring()
        if header.key_id == entry.key_id:
            return _crypto.open_record(
                blob, entry.id, entry.original_bytes, entry.sha256, keyring,
                expected_key_id=entry.key_id)
        # Rewrap crash window: data was replaced under another valid key but
        # metadata still names the old one. Authenticate and repair it first.
        outcome = "corrupt"
        for _attempt in range(2):
            current = self._read_meta(entry.id)
            if current is None:
                raise _crypto.RecordCorrupt("encrypted entry metadata is missing")
            fields = self._parse_meta_fields(entry.id, current)
            if fields is None or fields["version"] != 2:
                raise _crypto.RecordCorrupt("encrypted entry metadata is invalid")
            if fields["key_id"] == header.key_id:
                plaintext = _crypto.open_record(
                    blob, entry.id, entry.original_bytes, entry.sha256, keyring,
                    expected_key_id=header.key_id)
                if (len(plaintext) == entry.original_bytes
                        and hashlib.sha256(plaintext).hexdigest() == entry.sha256):
                    return plaintext
                raise _crypto.RecordCorrupt("recovered record does not match entry")
            outcome, plaintext = self._recover_v2_crash_window(entry.id, current)
            if outcome == "ok" and plaintext is not None:
                if (len(plaintext) == entry.original_bytes
                        and hashlib.sha256(plaintext).hexdigest() == entry.sha256):
                    return plaintext
                raise _crypto.RecordCorrupt("recovered record does not match entry")
            if outcome == "changed":
                continue
            break
        if outcome == "unavailable":
            raise _crypto.KeyUnavailable("record key id is missing from the keyring")
        raise _crypto.RecordCorrupt("encrypted record key id does not match metadata")

    def read_bytes(self, entry: Entry, start: int = 0, length: int | None = None) -> bytes:
        """Read a slice of the stored original; raises OSError if it vanished.

        An encrypted entry is opened and authenticated once, then sliced in
        memory. A tampered, truncated or wrong-key record raises without
        returning any plaintext.
        """
        encrypted = entry.version >= 2 or bool(entry.key_id)
        if not encrypted:
            fd = os.open(entry.data_path, os.O_RDONLY | O_NOFOLLOW
                         | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "rb") as fh:
                fh.seek(max(0, start))
                return fh.read() if length is None else fh.read(max(0, length))
        plaintext = self._read_plaintext(entry)
        start = max(0, start)
        if length is None:
            return plaintext[start:]
        return plaintext[start:start + max(0, length)]

    def verify(self, entry: Entry, data: bytes | None = None) -> bool:
        """True when the entry's bytes still hash to the recorded value.

        Pass ``data`` when the caller already read the entry: the digest is then
        computed over exactly the bytes that caller is about to serve, and the
        file is not opened a second time. Without it, the entry file is read
        once here.
        """
        try:
            if not entry.sha256:
                return False
            if data is not None:
                return hashlib.sha256(data).hexdigest() == entry.sha256
            plaintext = self._read_plaintext(entry)
            return hashlib.sha256(plaintext).hexdigest() == entry.sha256
        except (OSError, StoreUnavailable, ValueError):
            return False

    # -- housekeeping -------------------------------------------------------

    def usage(self) -> tuple[int, int]:
        """``(entries, total_bytes)`` currently on disk, ignoring temp files.

        This unlocked snapshot is for reporting only. Publishing it to the
        quota cache could undo a concurrent writer's accounting update.
        """
        entries = total = 0
        try:
            names = os.listdir(self.dir)
        except OSError:
            names = []
        key_path = os.path.abspath(self.key_path())
        for name in names:
            if not name.endswith(DATA_SUFFIX) or name.startswith(TMP_PREFIX):
                continue
            path = os.path.join(self.dir, name)
            if os.path.abspath(path) == key_path:
                continue
            try:
                total += os.path.getsize(path)
                entries += 1
            except OSError:
                continue
        return entries, total

    def prune(self, now: float | None = None) -> dict[str, int]:
        """Delete expired entries, orphans and temp files; then enforce the quota.

        Returns a small report; never raises. Safe to run concurrently with
        readers, which see either a complete entry or a missing one.

        Entries written by this process are aged and sized from an in-process
        index instead of re-reading their metadata files on every sweep.
        Indexed metadata is trusted only while its mtime is unchanged: a missing
        or rewritten metadata file falls back to re-reading it, and an entry
        whose metadata cannot be read is treated as an orphan.
        """
        now = time.time() if now is None else now
        report = {"expired": 0, "orphans": 0, "temp": 0, "quota": 0, "bytes": 0}
        if not os.path.isdir(self.dir):
            return report
        try:
            with self._mutation():
                return self._prune(now, report)
        except (OSError, StoreUnavailable):
            logger.debug("sutra: recovery store unavailable for pruning")
            return report

    def _prune(self, now: float, report: dict[str, int]) -> dict[str, int]:
        try:
            names = os.listdir(self.dir)
        except OSError:
            return report
        ttl_seconds = self.config.ttl_hours * 3_600
        live: list[tuple[float, int, str]] = []
        data_names = {n[:-len(DATA_SUFFIX)] for n in names
                      if n.endswith(DATA_SUFFIX) and not n.startswith(TMP_PREFIX)}
        key = self._accounting_key()
        with _ACCOUNTING_LOCK:
            usage = _ACCOUNTING.get(key)
            index = dict(usage.index) if usage else {}
        discards: list[str] = []  # indexed entries removed during this sweep
        key_path = os.path.abspath(self.key_path())
        for name in names:
            path = os.path.join(self.dir, name)
            if os.path.abspath(path) == key_path or name.startswith(".tmp-key-"):
                continue
            if name.startswith(TMP_PREFIX):
                if self._age(path, now) > TMP_MAX_AGE_SECONDS:
                    report["bytes"] += int(self._age(path, now, size=True))
                    self._unlink(path)
                    report["temp"] += 1
                    self._telemetry.record_recovery("temp")
                continue
            if not name.endswith(DATA_SUFFIX):
                continue
            stem = name[:-len(DATA_SUFFIX)]
            tracked = index.get(stem)
            if tracked is not None:
                created, size, meta_mtime = tracked
                try:
                    info = os.stat(self.meta_path(stem))
                except OSError:
                    info = None
                if info is None or info.st_mtime != meta_mtime:
                    # Metadata was deleted or rewritten outside this process:
                    # re-read it, then treat the entry like an unindexed one.
                    meta = self._read_meta(stem)
                    if meta is None:
                        if self._age(path, now) > TMP_MAX_AGE_SECONDS:
                            report["bytes"] += int(self._age(path, now, size=True))
                            self._unlink(path)
                            # Its metadata is what made this an orphan; drop it
                            # too, or it outlives every prune.
                            self._unlink(self.meta_path(stem))
                            report["orphans"] += 1
                            self._telemetry.record_recovery("orphan")
                            discards.append(stem)
                        continue
                    try:
                        created = float(meta.get("created_at"))
                    except (TypeError, ValueError):
                        created = now - self._age(path, now)
                    size = self._age(path, now, size=True)
                    try:
                        meta_info = os.stat(self.meta_path(stem))
                    except OSError:
                        meta_info = None
                    if meta_info is not None:
                        index[stem] = (created, int(size), meta_info.st_mtime)
            else:
                meta = self._read_meta(stem)
                if meta is None:
                    if self._age(path, now) > TMP_MAX_AGE_SECONDS:
                        report["bytes"] += int(self._age(path, now, size=True))
                        self._unlink(path)
                        # Its metadata is what made this an orphan; drop it too,
                        # or it outlives every prune and is never accounted for.
                        self._unlink(self.meta_path(stem))
                        report["orphans"] += 1
                        self._telemetry.record_recovery("orphan")
                    continue
                try:
                    created = float(meta.get("created_at"))
                except (TypeError, ValueError):
                    created = now - self._age(path, now)
                size = self._age(path, now, size=True)
                try:
                    meta_info = os.stat(self.meta_path(stem))
                except OSError:
                    meta_info = None
                if meta_info is not None:
                    index[stem] = (created, int(size), meta_info.st_mtime)
            if ttl_seconds and now - created > ttl_seconds:
                report["bytes"] += int(size)
                self.delete(stem)
                report["expired"] += 1
                self._telemetry.record_recovery("expired")
                continue
            live.append((created, int(size), stem))
        # Meta files whose data file is gone.
        for name in names:
            if name.endswith(META_SUFFIX) and not name.startswith(TMP_PREFIX):
                stem = name[:-len(META_SUFFIX)]
                if stem not in data_names:
                    self._unlink(os.path.join(self.dir, name))
                    report["orphans"] += 1
                    self._telemetry.record_recovery("orphan")
        total = sum(item[1] for item in live)
        over_count = len(live) > self.config.max_entries
        over_bytes = total > self.config.max_bytes
        if over_count or over_bytes:
            live.sort()  # oldest first
            while live and (len(live) > self.config.max_entries
                            or total > self.config.max_bytes):
                _, size, stem = live.pop(0)
                self.delete(stem)
                total -= size
                report["quota"] += 1
                report["bytes"] += size
                self._telemetry.record_recovery("quota")
        with _ACCOUNTING_LOCK:
            usage = _ACCOUNTING.get(key) or _Accounting()
            usage.entries = len(live)
            usage.bytes = total
            usage.writes = 0
            usage.swept_at = now
            for stem in discards:
                usage.index.pop(stem, None)
            _ACCOUNTING[key] = usage
        _record_cleanup(report)
        return report

    def _read_meta(self, entry_id: str) -> dict[str, Any] | None:
        """Read metadata without following a symlink.

        Data reads were already ``O_NOFOLLOW``; metadata was not, so a symlink
        at ``su_…json`` could redirect the lookup. It is treated as missing
        (and its data file is collected by the next sweep as an orphan).
        """
        try:
            fd = os.open(self.meta_path(entry_id), os.O_RDONLY | O_NOFOLLOW)
            with os.fdopen(fd, "rb") as fh:
                meta = json.loads(fh.read(65_536).decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return meta if isinstance(meta, dict) else None

    @staticmethod
    def _age(path: str, now: float, *, size: bool = False) -> float:
        try:
            info = os.stat(path)
        except OSError:
            return 0.0 if size else now
        return info.st_size if size else now - info.st_mtime

    @staticmethod
    def _unlink(path: str) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass


def _session_value(value: Any) -> str:
    """A stored or caller session id, bounded the way metadata stores it."""
    if not isinstance(value, str):
        return ""
    value = value[:64]
    return value if value.strip() else ""


def _owners(meta: dict[str, Any]) -> tuple[str, ...]:
    """Every session that owns this payload, in discovery order.

    The writer's ``session_id`` is always included, and every caller recorded
    for a content-addressed reuse adds its session without ever replacing the
    writer. Metadata written before ``callers`` existed yields just the writer;
    a payload written with no session yields an empty tuple.
    """
    owners: list[str] = []

    def add(value: Any) -> None:
        session = _session_value(value)
        if session and session not in owners:
            owners.append(session)

    add(meta.get("session_id"))
    callers = meta.get("callers")
    if isinstance(callers, list):
        for caller in callers:
            if isinstance(caller, dict):
                add(caller.get("session_id"))
    return tuple(owners)


def _record_cleanup(report: dict[str, int]) -> None:
    """Account for one cleanup. A failed metric never fails a prune."""
    try:
        metrics.record_cleanup(report)
    except Exception:
        logger.debug("sutra: cleanup metric failed", exc_info=True)
