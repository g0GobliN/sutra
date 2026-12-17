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
from .telemetry import get_telemetry

logger = logging.getLogger(__name__)

ID_RE = re.compile(r"^su_[0-9a-f]{32}$")
_HOST_KEY_FILENAME = ".sutra-host-key"
_HOST_KEY_BYTES = 32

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


@dataclass(frozen=True)
class Lookup:
    entry: Entry | None
    status: str  # ok | missing | expired | invalid | unavailable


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
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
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
        if entry_id is not None:
            existing, readable = self._existing(entry_id, len(data), digest,
                                                now=created)
            if existing is not None:
                # The id is derived from the bytes, so a second tool reaching
                # the same payload reuses this entry. Its ``tool``/``session_id``
                # stay the writer's provenance; the caller is appended to
                # ``callers`` instead of replacing it, and the data file is not
                # rewritten.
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
        try:
            meta = {
                "id": entry_id,
                "created_at": created,
                "original_bytes": len(data),
                "sha256": digest,
                "tool": str(tool_name or "")[:64],
                "session_id": str(session_id or "")[:64],
                "version": 1,
            }
            # Meta last: a data file without meta is invisible to readers.
            self._ensure_accounting(created)
            self._write_atomic(data_path, data)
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
                usage.index[entry_id] = (created, len(data), meta_mtime)
            # Enforce the budget *after* writing, so the store is never over the
            # limit while a marker claims the original is available. Most writes
            # are under budget and skip the sweep entirely.
            if self._note_write(len(data), created):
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
        try:
            created = float(meta.get("created_at") or 0)
            stored = int(meta.get("original_bytes") or 0)
        except (TypeError, ValueError):
            self.delete(entry_id)
            return None, False
        if stored != size:
            # The id came from the caller, so a live entry under it may
            # already be quoted by a marker; replace it with neither the old
            # bytes nor the new ones.
            return None, True
        if self.config.ttl_hours > 0 and now - created > self.config.ttl_hours * 3_600:
            self.delete(entry_id)
            return None, False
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
        if str(meta.get("sha256") or "") != digest:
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
        meta = self._read_meta(entry_id)
        if meta is None:
            self._telemetry.record_recovery("missing")
            return Lookup(None, "missing")
        try:
            created = float(meta.get("created_at") or 0)
            size = int(meta.get("original_bytes") or 0)
        except (TypeError, ValueError):
            self._telemetry.record_recovery("missing")
            return Lookup(None, "missing")
        if self.config.ttl_hours > 0 and now - created > self.config.ttl_hours * 3_600:
            self._discard_observed(entry_id, meta)
            _record_cleanup({"expired": 1, "bytes": size})
            self._telemetry.record_recovery("expired")
            return Lookup(None, "expired")
        try:
            if os.path.getsize(self.data_path(entry_id)) != size:
                # Interrupted or truncated write: never serve a partial original.
                self._discard_observed(entry_id, meta)
                self._telemetry.record_recovery("missing")
                return Lookup(None, "missing")
        except OSError:
            self._discard_observed(entry_id, meta)  # orphaned meta: no data file behind it
            self._telemetry.record_recovery("missing")
            return Lookup(None, "missing")
        self._telemetry.record_recovery("ok")
        return Lookup(Entry(
            id=entry_id,
            original_bytes=size,
            sha256=str(meta.get("sha256") or ""),
            created_at=created,
            data_path=self.data_path(entry_id),
            meta_path=meta_path,
            tool=str(meta.get("tool") or ""),
            session_id=str(meta.get("session_id") or ""),
            owners=_owners(meta),
        ), "ok")

    def read_bytes(self, entry: Entry, start: int = 0, length: int | None = None) -> bytes:
        """Read a slice of the stored original; raises OSError if it vanished."""
        fd = os.open(entry.data_path, os.O_RDONLY | O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            fh.seek(max(0, start))
            return fh.read() if length is None else fh.read(max(0, length))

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
            digest = hashlib.sha256()
            fd = os.open(entry.data_path, os.O_RDONLY | O_NOFOLLOW)
            with os.fdopen(fd, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            return digest.hexdigest() == entry.sha256
        except OSError:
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
        for name in names:
            if not name.endswith(DATA_SUFFIX) or name.startswith(TMP_PREFIX):
                continue
            try:
                total += os.path.getsize(os.path.join(self.dir, name))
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
        for name in names:
            path = os.path.join(self.dir, name)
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
