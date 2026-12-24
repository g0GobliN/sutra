"""At-rest encryption helpers for the recovery store.

A small per-store keyring (``sutra-store.key`` beside the store directory) holds
one or more 32-byte AES-256-GCM keys. Every stored record is a fixed 32-byte
header followed by ciphertext and its 16-byte authentication tag, with the
header, entry id, plaintext length and plaintext SHA-256 bound as AAD.

The primitive is imported lazily from PyCA ``cryptography``: importing the
package never requires it, and a missing or broken installation fails closed
(no plaintext fallback).
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import secrets
import stat
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

RECORD_MAGIC = b"SUTRAENC"
RECORD_FORMAT = 1
RECORD_ALGORITHM_AES_256_GCM = 1
RECORD_ALGORITHM_NAME = "aes-256-gcm"
RECORD_HEADER_BYTES = 32
RECORD_TAG_BYTES = 16
RECORD_OVERHEAD = RECORD_HEADER_BYTES + RECORD_TAG_BYTES
RECORD_FLAGS = 0
NONCE_BYTES = 12
KEY_BYTES = 32
KEY_ID_BYTES = 8
KEYRING_VERSION = 1
MAX_KEYRING_BYTES = 65_536
MAX_KEYRING_KEYS = 16
AAD_PREFIX = b"SUTRASTORE-AAD-V1\x00"

KEY_ID_RE = re.compile(r"^[0-9a-f]{16}$")
KEY_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_BINARY = getattr(os, "O_BINARY", 0)


class CryptoError(OSError):
    """The record could not be sealed or opened safely."""


class KeyUnavailable(CryptoError):
    """The keyring is missing, malformed, or lacks the requested key."""


class RecordCorrupt(CryptoError):
    """An encrypted record failed format, metadata or authentication checks."""


class CryptoUnavailable(CryptoError):
    """The AES-GCM primitive is not importable."""


@dataclass(frozen=True)
class Keyring:
    active_key_id: str
    keys: dict[str, bytes] = field(repr=False)

    def __repr__(self) -> str:  # never print key bytes
        return (f"Keyring(active_key_id={self.active_key_id!r}, "
                f"keys={sorted(self.keys)!r})")


@dataclass(frozen=True)
class RecordHeader:
    format: int
    algorithm: int
    flags: int
    key_id: str
    nonce: bytes
    raw: bytes


def default_key_path(store_dir: str) -> str:
    return os.path.abspath(store_dir).rstrip(os.sep) + ".key"


def resolve_key_path(store_dir: str, override: str | None) -> str:
    if override is not None and str(override).strip():
        return os.path.abspath(os.path.expanduser(str(override)))
    return default_key_path(store_dir)


_AESGCM = None
_AESGCM_CHECKED = False


def _aesgcm_class():
    global _AESGCM, _AESGCM_CHECKED
    if not _AESGCM_CHECKED:
        _AESGCM_CHECKED = True
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            _AESGCM = AESGCM
        except Exception as exc:  # missing or broken installation
            logger.warning("sutra: store encryption is unavailable (%s: %s)",
                           type(exc).__name__, exc)
            _AESGCM = None
    return _AESGCM


def crypto_available() -> bool:
    return _aesgcm_class() is not None


def reset_crypto_cache() -> None:
    """Test hook: forget a cached import attempt."""
    global _AESGCM, _AESGCM_CHECKED
    _AESGCM = None
    _AESGCM_CHECKED = False


def _aesgcm(key: bytes):
    cls = _aesgcm_class()
    if cls is None:
        raise CryptoUnavailable("store encryption is unavailable")
    return cls(key)


def new_key() -> tuple[str, bytes]:
    return secrets.token_hex(KEY_ID_BYTES), secrets.token_bytes(KEY_BYTES)


def new_keyring() -> Keyring:
    key_id, key = new_key()
    return Keyring(active_key_id=key_id, keys={key_id: key})


def keyring_to_bytes(keyring: Keyring) -> bytes:
    payload = {
        "version": KEYRING_VERSION,
        "active_key_id": keyring.active_key_id,
        "keys": {key_id: key.hex() for key_id, key in keyring.keys.items()},
    }
    return json.dumps(payload, sort_keys=True).encode("utf-8")


def parse_keyring(raw: bytes) -> Keyring | None:
    """Strict parser; returns None for anything malformed."""
    if not raw or len(raw) > MAX_KEYRING_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"version", "active_key_id", "keys"}:
        return None
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != KEYRING_VERSION:
        return None
    active = data.get("active_key_id")
    if not isinstance(active, str) or not KEY_ID_RE.match(active):
        return None
    raw_keys = data.get("keys")
    if not isinstance(raw_keys, dict) or not raw_keys or len(raw_keys) > MAX_KEYRING_KEYS:
        return None
    keys: dict[str, bytes] = {}
    for key_id, value in raw_keys.items():
        if not isinstance(key_id, str) or not KEY_ID_RE.match(key_id):
            return None
        if not isinstance(value, str) or not KEY_HEX_RE.match(value):
            return None
        keys[key_id] = bytes.fromhex(value)
    if active not in keys:
        return None
    return Keyring(active_key_id=active, keys=keys)


def read_keyring(path: str) -> tuple[str, Keyring | None, str]:
    """Read and validate a keyring.

    Returns ``(status, keyring, reason)`` where status is ``ok``, ``missing``
    or ``invalid``. Reasons never include key material.
    """
    if os.name != "posix":
        try:
            linfo = os.lstat(path)
        except FileNotFoundError:
            return "missing", None, "key file does not exist"
        except OSError:
            return "invalid", None, "key file could not be inspected"
        if not stat.S_ISREG(linfo.st_mode) or stat.S_ISLNK(linfo.st_mode):
            return "invalid", None, "key file is not a regular file"
    flags = os.O_RDONLY | O_NOFOLLOW | O_BINARY
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return "missing", None, "key file does not exist"
    except OSError as exc:
        return "invalid", None, f"key file could not be opened ({exc.errno or exc.__class__.__name__})"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return "invalid", None, "key file is not a regular file"
        if info.st_nlink != 1:
            return "invalid", None, "key file has multiple links"
        if os.name == "posix":
            if info.st_uid != os.geteuid():
                return "invalid", None, "key file is owned by another user"
            if stat.S_IMODE(info.st_mode) != 0o600:
                return "invalid", None, "key file mode must be 0600"
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_KEYRING_BYTES + 1)
    except OSError as exc:
        return "invalid", None, f"key file could not be read ({exc.__class__.__name__})"
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError as exc:
                logger.debug("sutra: key file descriptor close failed (%s)",
                             exc.__class__.__name__)
    if len(raw) > MAX_KEYRING_BYTES:
        return "invalid", None, "key file is too large"
    keyring = parse_keyring(raw)
    if keyring is None:
        return "invalid", None, "key file format is invalid"
    return "ok", keyring, ""


def _create_parent(path: str) -> None:
    parent = os.path.dirname(path) or "."
    try:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise KeyUnavailable(f"key directory could not be created ({exc.__class__.__name__})") from None


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError(errno.EIO, "short write")
        view = view[written:]


def _temp_mode(fd: int) -> None:
    if os.name == "posix":
        try:
            os.fchmod(fd, 0o600)
        except OSError as exc:
            logger.warning("sutra: could not set the key file mode (%s)",
                           exc.__class__.__name__)


def create_keyring_file(path: str, keyring: Keyring) -> Keyring:
    """Create the key file atomically without replacing an existing one."""
    _create_parent(path)
    data = keyring_to_bytes(keyring)
    tmp = os.path.join(
        os.path.dirname(path) or ".",
        f".tmp-key-{os.getpid()}-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY
    fd = os.open(tmp, flags, 0o600)
    try:
        try:
            _temp_mode(fd)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            try:
                os.close(fd)
            except OSError as exc:
                logger.debug("sutra: key temp descriptor close failed (%s)",
                             exc.__class__.__name__)
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP,
                                 errno.EXDEV, errno.ENOSYS, errno.EACCES):
                raise
            # Filesystem without hard links: exclusive create at the final path.
            final_fd = os.open(path, flags, 0o600)
            try:
                try:
                    _temp_mode(final_fd)
                    _write_all(final_fd, data)
                    os.fsync(final_fd)
                finally:
                    try:
                        os.close(final_fd)
                    except OSError as exc:
                        logger.debug("sutra: key descriptor close failed (%s)",
                                     exc.__class__.__name__)
            except BaseException:
                try:
                    os.unlink(path)
                except OSError as cleanup:
                    logger.debug("sutra: key partial file cleanup failed (%s)",
                                 cleanup.__class__.__name__)
                raise
        return keyring
    finally:
        try:
            os.unlink(tmp)
        except OSError as exc:
            logger.debug("sutra: key temp file cleanup failed (%s)",
                         exc.__class__.__name__)


def replace_keyring_file(path: str, keyring: Keyring) -> None:
    """Atomically replace an already validated keyring (rotation)."""
    _create_parent(path)
    data = keyring_to_bytes(keyring)
    tmp = os.path.join(
        os.path.dirname(path) or ".",
        f".tmp-key-{os.getpid()}-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY
    fd = os.open(tmp, flags, 0o600)
    try:
        try:
            _temp_mode(fd)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            try:
                os.close(fd)
            except OSError as exc:
                logger.debug("sutra: key temp descriptor close failed (%s)",
                             exc.__class__.__name__)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError as exc:
            logger.debug("sutra: key temp file cleanup failed (%s)",
                         exc.__class__.__name__)
        raise


def record_aad(header: bytes, entry_id: str, original_bytes: int,
               sha256_hex: str) -> bytes:
    return (AAD_PREFIX + header + entry_id.encode("ascii") + b"\x00"
            + str(int(original_bytes)).encode("ascii") + b"\x00"
            + sha256_hex.encode("ascii"))


def build_header(key_id: str, nonce: bytes) -> bytes:
    if not KEY_ID_RE.match(key_id):
        raise RecordCorrupt("invalid key id")
    if len(nonce) != NONCE_BYTES:
        raise RecordCorrupt("invalid nonce length")
    return (RECORD_MAGIC + bytes([RECORD_FORMAT, RECORD_ALGORITHM_AES_256_GCM])
            + RECORD_FLAGS.to_bytes(2, "big") + bytes.fromhex(key_id) + nonce)


def parse_header(blob: bytes) -> RecordHeader:
    if len(blob) < RECORD_HEADER_BYTES:
        raise RecordCorrupt("encrypted record is truncated")
    header = blob[:RECORD_HEADER_BYTES]
    if header[:8] != RECORD_MAGIC:
        raise RecordCorrupt("encrypted record magic is invalid")
    fmt = header[8]
    algorithm = header[9]
    flags = int.from_bytes(header[10:12], "big")
    if fmt != RECORD_FORMAT or algorithm != RECORD_ALGORITHM_AES_256_GCM or flags != 0:
        raise RecordCorrupt("encrypted record header is unsupported")
    key_id = header[12:20].hex()
    nonce = header[20:32]
    return RecordHeader(fmt, algorithm, flags, key_id, nonce, header)


def seal(plaintext: bytes, entry_id: str, original_bytes: int, sha256_hex: str,
         keyring: Keyring, *, nonce: bytes | None = None) -> bytes:
    """Encrypt one record with a fresh random nonce.

    ``nonce`` is for known-answer tests only; production callers must omit it
    because reusing a nonce under one key breaks AES-GCM confidentiality.
    """
    if nonce is None:
        nonce = secrets.token_bytes(NONCE_BYTES)
    key = keyring.keys.get(keyring.active_key_id)
    if key is None:
        raise KeyUnavailable("active key is missing from the keyring")
    header = build_header(keyring.active_key_id, nonce)
    aad = record_aad(header, entry_id, original_bytes, sha256_hex)
    try:
        sealed = _aesgcm(key).encrypt(nonce, plaintext, aad)
    except CryptoError:
        raise
    except Exception:
        raise RecordCorrupt("could not encrypt record") from None
    if len(sealed) != len(plaintext) + RECORD_TAG_BYTES:
        raise RecordCorrupt("unexpected ciphertext length")
    return header + sealed


def open_record(blob: bytes, entry_id: str, original_bytes: int, sha256_hex: str,
                keyring: Keyring, *, expected_key_id: str | None = None,
                verify_sha: bool = True) -> bytes:
    header = parse_header(blob)
    if expected_key_id is not None and header.key_id != expected_key_id:
        raise RecordCorrupt("record key id does not match metadata")
    if len(blob) != original_bytes + RECORD_OVERHEAD:
        raise RecordCorrupt("encrypted record length does not match metadata")
    key = keyring.keys.get(header.key_id)
    if key is None:
        raise KeyUnavailable("record key id is missing from the keyring")
    aad = record_aad(header.raw, entry_id, original_bytes, sha256_hex)
    try:
        plaintext = _aesgcm(key).decrypt(header.nonce, blob[RECORD_HEADER_BYTES:], aad)
    except CryptoError:
        raise
    except Exception:
        raise RecordCorrupt("encrypted record failed authentication") from None
    if len(plaintext) != original_bytes:
        raise RecordCorrupt("decrypted length does not match metadata")
    if verify_sha:
        import hashlib
        if hashlib.sha256(plaintext).hexdigest() != sha256_hex:
            raise RecordCorrupt("decrypted hash does not match metadata")
    return plaintext
