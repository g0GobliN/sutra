"""Encryption-at-rest behavior of the recovery store."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from conftest import plugin_module

store_mod = plugin_module("store")
crypto = plugin_module("store_crypto")
Store = store_mod.Store
StoreConfig = store_mod.StoreConfig

ROOT = Path(__file__).resolve().parent.parent
BINDING = ROOT / "rust" / "sutra-node" / "sutra_node.node"


def _config(directory, **overrides):
    fields = {
        "directory": str(directory),
        "ttl_hours": 0,
    }
    fields.update(overrides)
    return StoreConfig(**fields)


def _entry_id(text: str) -> str:
    return "su_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _legacy_entry(directory: Path, text: str, entry_id: str | None = None,
                  *, created: float = 1000.0, tool: str = "bash",
                  session: str = "s1", callers: list | None = None):
    directory.mkdir(parents=True, exist_ok=True)
    entry_id = entry_id or _entry_id(text)
    data = text.encode("utf-8")
    meta = {
        "id": entry_id,
        "created_at": created,
        "original_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "tool": tool,
        "session_id": session,
        "version": 1,
    }
    if callers is not None:
        meta["callers"] = callers
    (directory / f"{entry_id}.txt").write_bytes(data)
    (directory / f"{entry_id}.json").write_text(json.dumps(meta), encoding="utf-8")
    return entry_id, meta


@pytest.fixture
def store(tmp_path):
    return Store(_config(tmp_path / "store"))


def test_put_encrypts_at_rest_and_roundtrips_exact_bytes(store, tmp_path):
    samples = [
        "plain ASCII payload\n" * 20,
        "line one\r\nline two\r\n日本語 😀\x00nul",
        "",
    ]
    for text in samples:
        entry = store.put(text)
        assert entry is not None
        raw = Path(entry.data_path).read_bytes()
        data = text.encode("utf-8")
        assert raw[:8] == b"SUTRAENC"
        assert len(raw) == len(data) + 48
        if data:
            assert data not in raw
        assert store.read_bytes(entry) == data
        assert store.verify(entry) is True
        assert store.get(entry.id).status == "ok"
        meta = json.loads(Path(entry.meta_path).read_text(encoding="utf-8"))
        assert meta["version"] == 2
        assert meta["original_bytes"] == len(data)
        assert meta["stored_bytes"] == len(raw)
        assert meta["encryption"]["format"] == 1
        assert meta["encryption"]["algorithm"] == "aes-256-gcm"
        assert len(meta["encryption"]["key_id"]) == 16
        assert meta["sha256"] == hashlib.sha256(data).hexdigest()

    # The key is a sibling artifact, never inside the store directory.
    key_path = Path(store.key_path())
    assert key_path == tmp_path / "store.key"
    assert key_path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert key_path.name not in os.listdir(store.dir)


def test_known_answer_vector_and_unique_nonces(store, tmp_path):
    key = bytes(range(32))
    ring = crypto.Keyring("0123456789abcdef", {"0123456789abcdef": key})
    nonce = bytes(range(12))
    plaintext = b"fixed vector payload\n"
    sha = hashlib.sha256(plaintext).hexdigest()
    entry_id = "su_ba7816bf8f01cfea414140de5dae2223"
    blob = crypto.seal(plaintext, entry_id, len(plaintext), sha, ring, nonce=nonce)
    assert blob.hex() == (
        "5355545241454e43010100000123456789abcdef000102030405060708090a0b2"
        "16bae7ea1c5b47eee35f8f991991914efb9e650fa8ef598414d837054e5ecbb00"
        "f150a6a3")
    assert crypto.open_record(blob, entry_id, len(plaintext), sha, ring) == plaintext

    first = store.put("same payload for nonce uniqueness")
    second = store.put("same payload for nonce uniqueness")
    raw_first = Path(first.data_path).read_bytes()
    raw_second = Path(second.data_path).read_bytes()
    assert raw_first[20:32] != raw_second[20:32]
    assert raw_first[32:] != raw_second[32:]
    assert store.read_bytes(first) == store.read_bytes(second)

    # Content-addressed reuse keeps the ciphertext and nonce untouched.
    entry_id = _entry_id("reuse me")
    reused = store.put("reuse me", entry_id=entry_id)
    stamp = Path(reused.data_path).stat().st_mtime_ns
    raw = Path(reused.data_path).read_bytes()
    again = store.put("reuse me", entry_id=entry_id, tool_name="other")
    assert again is not None and again.id == entry_id
    assert Path(reused.data_path).stat().st_mtime_ns == stamp
    assert Path(reused.data_path).read_bytes() == raw


@pytest.mark.parametrize("field", ["magic", "format", "algorithm", "flags", "key_id",
                                   "nonce", "ciphertext", "tag"])
def test_tampering_any_record_byte_fails_without_content(store, field):
    entry = store.put("tamper target payload")
    path = Path(entry.data_path)
    raw = bytearray(path.read_bytes())
    index = {
        "magic": 0, "format": 8, "algorithm": 9, "flags": 10,
        "key_id": 12, "nonce": 20, "ciphertext": 32, "tag": len(raw) - 1,
    }[field]
    raw[index] ^= 0x5A
    path.write_bytes(bytes(raw))
    with pytest.raises(OSError):
        store.read_bytes(entry)
    assert store.verify(entry) is False
    if field in ("magic", "format", "algorithm", "flags", "key_id"):
        pass
    response = json.loads(plugin_module("recovery").restore(
        {"id": entry.id, "mode": "full", "max_bytes": 65_536}, store=store))
    assert response["status"] != "ok"
    assert "content" not in response


def test_wrong_and_missing_keys_fail_closed(store, tmp_path, monkeypatch):
    entry = store.put("secret key material target")
    key_path = Path(store.key_path())
    original_keyring = key_path.read_bytes()
    # Same key id, different key bytes: authentication fails.
    data = json.loads(original_keyring)
    active = data["active_key_id"]
    data["keys"][active] = ("00" * 32)
    key_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(OSError):
        store.read_bytes(entry)
    assert store.verify(entry) is False
    # Missing key file: encrypted entries are unavailable and no key regenerated.
    key_path.unlink()
    lookup = store.get(entry.id)
    assert lookup.status == "unavailable" and lookup.reason == "key"
    response = json.loads(plugin_module("recovery").restore(
        {"id": entry.id, "mode": "full"}, store=store))
    assert response["status"] == "unavailable"
    assert "SUTRA_STORE" not in response["note"]
    assert store.read_bytes  # no eager access
    with pytest.raises(OSError):
        store.read_bytes(entry)
    assert store.put("another payload") is None
    assert not key_path.exists()
    # Invalid key file is never overwritten.
    key_path.write_bytes(b"{not json")
    os.chmod(key_path, 0o600)
    assert store.put("third payload") is None
    assert key_path.read_bytes() == b"{not json"
    assert store.get(entry.id).status == "unavailable"
    key_path.write_bytes(original_keyring)
    os.chmod(key_path, 0o600)
    assert store.read_bytes(store.get(entry.id).entry) == b"secret key material target"


def test_swapped_record_files_fail_authentication(store):
    first = store.put("first payload same len", entry_id="su_" + "1" * 32)
    second = store.put("second payload same len", entry_id="su_" + "2" * 32)
    assert first and second
    first_raw = Path(first.data_path).read_bytes()
    second_raw = Path(second.data_path).read_bytes()
    Path(first.data_path).write_bytes(second_raw)
    with pytest.raises(OSError):
        store.read_bytes(first)
    assert store.verify(first) is False
    Path(first.data_path).write_bytes(first_raw)
    assert store.read_bytes(first) == b"first payload same len"


@pytest.mark.parametrize("field", [
    "id", "original_bytes", "stored_bytes", "sha256", "version",
    "encryption_format", "encryption_algorithm", "encryption_key_id",
])
def test_tampering_metadata_is_rejected(store, field):
    entry = store.put("metadata binding payload")
    meta_path = Path(entry.meta_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if field.startswith("encryption_"):
        name = field.split("_", 1)[1]
        if name == "format":
            meta["encryption"]["format"] = 2
        elif name == "algorithm":
            meta["encryption"]["algorithm"] = "aes-128-gcm"
        else:
            meta["encryption"]["key_id"] = "0" * 16
    elif field == "id":
        meta["id"] = "su_" + "9" * 32
    elif field == "original_bytes":
        meta["original_bytes"] += 1
    elif field == "stored_bytes":
        meta["stored_bytes"] += 1
    elif field == "sha256":
        meta["sha256"] = "0" * 64
    elif field == "version":
        meta["version"] = 1
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    lookup = store.get(entry.id)
    if lookup.status == "ok" and lookup.entry is not None:
        with pytest.raises(OSError):
            store.read_bytes(lookup.entry)
    response = json.loads(plugin_module("recovery").restore(
        {"id": entry.id, "mode": "full"}, store=store))
    assert response["status"] != "ok" and "content" not in response


def test_key_file_permission_symlink_hardlink_and_owner_checks(tmp_path, monkeypatch):
    store = Store(_config(tmp_path / "store"))
    entry = store.put("guarded payload")
    key_path = Path(store.key_path())
    assert key_path.exists()
    valid = key_path.read_bytes()

    if os.name == "posix":
        key_path.chmod(0o644)
        assert store.get(entry.id).status == "unavailable"
        assert store.put("new") is None
        assert key_path.read_bytes() == valid
        key_path.chmod(0o600)

        link = tmp_path / "hardlink.key"
        os.link(key_path, link)
        assert store.get(entry.id).status == "unavailable"
        link.unlink()
        assert store.get(entry.id).status == "ok"

        symlink = tmp_path / "symlink.key"
        os.symlink(key_path, symlink)
        overridden = Store(_config(tmp_path / "store", key_file=str(symlink)))
        assert overridden.key_path() == str(symlink)
        assert overridden.get(entry.id).status == "unavailable"
        assert overridden.put("x") is None
        assert symlink.is_symlink()

        # Owner check: pretend the process euid differs from the file owner.
        sc = plugin_module("store_crypto")
        real_geteuid = os.geteuid
        monkeypatch.setattr(sc.os, "geteuid", lambda: real_geteuid() + 1)
        assert store.get(entry.id).status == "unavailable"
        monkeypatch.setattr(sc.os, "geteuid", real_geteuid)
        assert store.get(entry.id).status == "ok"


def test_key_file_atomic_create_never_overwrites():
    ring = crypto.new_keyring()
    raw = crypto.keyring_to_bytes(ring)
    tmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"key-race-{os.getpid()}-{id(ring)}.key"
    try:
        crypto.create_keyring_file(str(tmp), ring)
        assert tmp.read_bytes() == raw
        replacement = crypto.new_keyring()
        with pytest.raises(FileExistsError):
            crypto.create_keyring_file(str(tmp), replacement)
        assert tmp.read_bytes() == raw
        assert crypto.parse_keyring(tmp.read_bytes()) == ring
    finally:
        tmp.unlink(missing_ok=True)


def test_keyring_strict_validation():
    ring = crypto.new_keyring()
    data = json.loads(crypto.keyring_to_bytes(ring))
    assert crypto.parse_keyring(json.dumps(data).encode()) == ring
    bad_variants = [
        {**data, "extra": 1},
        {**data, "version": 2},
        {**data, "version": True},
        {**data, "active_key_id": "ABCDEF0123456789"},
        {**data, "active_key_id": "0" * 16},
        {**data, "keys": {}},
        {**data, "keys": {ring.active_key_id: "00" * 31}},
        {**data, "keys": {ring.active_key_id: ("AA" * 32)}},
        {**data, "keys": {"short": "00" * 32}},
    ]
    for variant in bad_variants:
        assert crypto.parse_keyring(json.dumps(variant).encode()) is None, variant
    many = {f"{i:016x}": "00" * 32 for i in range(17)}
    assert crypto.parse_keyring(json.dumps(
        {"version": 1, "active_key_id": "0000000000000000", "keys": many}).encode()) is None
    assert crypto.parse_keyring(b"x" * 65_537) is None


def test_disabled_oversized_and_traversal_create_no_key(tmp_path):
    directory = tmp_path / "store"
    disabled = Store(_config(directory, enabled=False))
    assert disabled.put("payload") is None
    assert disabled.get("su_" + "0" * 32).status == "unavailable"
    assert not Path(disabled.key_path()).exists()
    assert disabled.rotate_key() is None

    small_entry = Store(_config(tmp_path / "small-entry", max_entry_bytes=100))
    assert small_entry.put("x" * 200) is None
    assert not Path(small_entry.key_path()).exists()

    small_total = Store(_config(tmp_path / "small-total", max_bytes=120))
    assert small_total.put("x" * 100) is None  # 148 stored > 120
    assert not Path(small_total.key_path()).exists()

    traversal = Store(_config(tmp_path / "trav"))
    assert traversal.get("su_" + "a" * 32 + "/..").status == "invalid"
    assert traversal.put("text", entry_id="../nope") is None
    assert not Path(traversal.key_path()).exists()


def test_quota_usage_overhead_and_prune_ignores_key_files(tmp_path):
    directory = tmp_path / "store"
    key_inside = directory / "custom.key"
    store = Store(_config(directory, max_bytes=400, max_entry_bytes=10_000,
                          max_entries=100, key_file=str(key_inside)))
    ids = []
    for now in (1000.0, 1001.0, 1002.0):
        entry = store.put("x" * 150, now=now)
        assert entry is not None
        ids.append(entry.id)
    assert store.usage() == (2, 2 * (150 + 48))
    assert store.get(ids[0], now=1002.0).status == "missing"
    assert store.get(ids[1], now=1002.0).status == "ok"
    assert key_inside.exists()

    # Plaintext entry cap excludes the encryption overhead.
    capped = Store(_config(tmp_path / "capped", max_entry_bytes=100,
                           max_bytes=10_000))
    ok = capped.put("y" * 100)
    assert ok is not None and ok.original_bytes == 100
    assert capped.put("y" * 101) is None

    # Host key and stale key temp files are not counted or pruned as entries.
    host_key = directory / ".sutra-host-key"
    host_key.write_bytes(b"h" * 32)
    stale_key_tmp = directory / ".tmp-key-old"
    stale_key_tmp.write_bytes(b"tmp")
    old = 1_000_000_000
    os.utime(stale_key_tmp, (old, old))
    entries_before, bytes_before = store.usage()
    store.prune(now=2_000_000_000)
    assert store.usage()[0] == entries_before
    assert host_key.exists()
    assert stale_key_tmp.exists()


def test_legacy_v1_is_readable_and_lazily_migrated(tmp_path):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    text = "legacy plaintext payload\r\n日本語"
    callers = [{"tool": "read", "session_id": "s2", "at": 1001.0}]
    entry_id, old_meta = _legacy_entry(directory, text, tool="bash",
                                       session="s1", callers=callers)
    assert text.encode() in (directory / f"{entry_id}.txt").read_bytes()

    lookup = store.get(entry_id, now=1000.0)
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.version == 2
    assert store.read_bytes(lookup.entry) == text.encode()
    raw = (directory / f"{entry_id}.txt").read_bytes()
    assert raw.startswith(b"SUTRAENC")
    assert text.encode() not in raw
    meta = json.loads((directory / f"{entry_id}.json").read_text(encoding="utf-8"))
    assert meta["version"] == 2
    assert meta["created_at"] == old_meta["created_at"]
    assert meta["sha256"] == old_meta["sha256"]
    assert meta["original_bytes"] == old_meta["original_bytes"]
    assert meta["tool"] == "bash" and meta["session_id"] == "s1"
    assert meta["callers"] == callers
    assert meta["stored_bytes"] == len(raw)
    # Owners survive migration: both the writer and caller sessions can recover.
    recovery = plugin_module("recovery")
    for session in ("s1", "s2"):
        response = json.loads(recovery.restore(
            {"id": entry_id, "mode": "full", "max_bytes": 65_536},
            store=store, session_id=session))
        assert response["status"] == "ok"
        assert response["content"] == text
        assert response["sha256_verified"] is True


def test_legacy_v1_readable_when_key_or_crypto_unavailable(tmp_path, monkeypatch):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    text = "legacy stays readable while migration waits"
    entry_id, _ = _legacy_entry(directory, text)
    data_path = directory / f"{entry_id}.txt"
    before = data_path.read_bytes()
    stamp = data_path.stat().st_mtime_ns

    sc = plugin_module("store_crypto")
    monkeypatch.setattr(sc, "crypto_available", lambda: False)
    lookup = store.get(entry_id, now=1000.0)
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.version == 1
    assert store.read_bytes(lookup.entry) == text.encode()
    assert data_path.read_bytes() == before
    assert data_path.stat().st_mtime_ns == stamp
    assert not Path(store.key_path()).exists()
    # New writes never fall back to plaintext.
    assert store.put("new plaintext must not be written") is None
    monkeypatch.undo()

    # An invalid key file defers migration without rewriting plaintext.
    key_path = Path(store.key_path())
    key_path.write_bytes(b"not-json")
    if os.name == "posix":
        key_path.chmod(0o600)
    assert store.get(entry_id).status == "ok"
    assert data_path.read_bytes() == before
    report = store.migrate_legacy(now=1000.0)
    assert report["deferred"] == 1
    assert data_path.read_bytes() == before
    assert key_path.read_bytes() == b"not-json"
    key_path.write_bytes(crypto.keyring_to_bytes(crypto.new_keyring()))
    if os.name == "posix":
        key_path.chmod(0o600)
    migrated = store.migrate_legacy(now=1000.0)
    assert migrated["migrated"] == 1
    assert data_path.read_bytes().startswith(b"SUTRAENC")
    assert json.loads(key_path.read_text())["version"] == 1


def test_legacy_crash_window_and_corrupt_cleanup(tmp_path):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    text = "crash window payload"
    entry_id, meta = _legacy_entry(directory, text, callers=[
        {"tool": "read", "session_id": "s2", "at": 1001.0}])
    # Simulate a crash after encrypted data replaced plaintext, before v2 meta.
    ring = crypto.new_keyring()
    crypto.create_keyring_file(store.key_path(), ring)
    digest = meta["sha256"]
    blob = crypto.seal(text.encode(), entry_id, len(text.encode()), digest, ring)
    (directory / f"{entry_id}.txt").write_bytes(blob)
    lookup = store.get(entry_id, now=1000.0)
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.version == 2
    assert store.read_bytes(lookup.entry) == text.encode()
    updated = json.loads((directory / f"{entry_id}.json").read_text())
    assert updated["version"] == 2
    assert updated["encryption"]["key_id"] == ring.active_key_id
    assert updated["callers"] == meta["callers"]
    assert updated["created_at"] == meta["created_at"]

    # Corrupt legacy entry: size/hash mismatch is removed, never served.
    bad_text = "bad legacy payload"
    bad_id, _ = _legacy_entry(directory, bad_text)
    (directory / f"{bad_id}.txt").write_bytes(b"X" * len(bad_text.encode()))
    assert store.get(bad_id).status == "missing"
    assert not (directory / f"{bad_id}.txt").exists()
    assert not (directory / f"{bad_id}.json").exists()


def test_migrate_legacy_report_put_reuse_and_quota(tmp_path):
    directory = tmp_path / "store"
    store = Store(_config(directory, max_bytes=1024, max_entry_bytes=10_000))
    first_text = "first legacy"
    second_text = "second legacy"
    first_id, _ = _legacy_entry(directory, first_text, created=100.0)
    second_id, _ = _legacy_entry(directory, second_text, created=200.0)
    report = store.migrate_legacy(now=300.0)
    assert report["migrated"] == 2
    for ident in (first_id, second_id):
        assert (directory / f"{ident}.txt").read_bytes().startswith(b"SUTRAENC")
        assert store.get(ident).status == "ok"

    # Explicit-id reuse of a legacy entry migrates it instead of keeping plaintext.
    third_text = "third legacy"
    third_id, _ = _legacy_entry(directory, third_text, created=150.0)
    reused = store.put(third_text, entry_id=third_id, now=400.0)
    assert reused is not None and reused.version == 2
    assert (directory / f"{third_id}.txt").read_bytes().startswith(b"SUTRAENC")
    assert store.read_bytes(reused) == third_text.encode()


def test_rotate_key_and_rewrap_preserve_entries(tmp_path):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    first = store.put("rewrap payload one", entry_id="su_" + "a" * 32,
                      tool_name="bash", session_id="s1")
    store.put("rewrap payload two", entry_id="su_" + "b" * 32)
    old_key_id = json.loads(Path(first.meta_path).read_text())["encryption"]["key_id"]
    old_raw = Path(first.data_path).read_bytes()
    old_created = first.created_at

    new_id = store.rotate_key()
    assert isinstance(new_id, str) and len(new_id) == 16
    assert new_id != old_key_id
    keyring = json.loads(Path(store.key_path()).read_text())
    assert keyring["active_key_id"] == new_id
    assert old_key_id in keyring["keys"] and new_id in keyring["keys"]
    # Old entries remain readable with the retained key.
    assert store.read_bytes(first) == b"rewrap payload one"
    new_entry = store.put("brand new payload")
    assert json.loads(Path(new_entry.meta_path).read_text())["encryption"]["key_id"] == new_id

    rewrapped = store.rewrap()
    assert rewrapped == 2
    meta = json.loads(Path(first.meta_path).read_text())
    assert meta["version"] == 2
    assert meta["encryption"]["key_id"] == new_id
    assert meta["id"] == first.id and meta["sha256"] == first.sha256
    assert meta["original_bytes"] == first.original_bytes
    assert meta["created_at"] == old_created
    assert meta["tool"] == "bash" and meta["session_id"] == "s1"
    raw_after = Path(first.data_path).read_bytes()
    assert raw_after[20:32] != old_raw[20:32]
    assert raw_after[12:20] == bytes.fromhex(new_id)
    fresh = store.get(first.id)
    assert fresh.status == "ok" and fresh.entry is not None
    assert fresh.entry.key_id == new_id
    assert store.read_bytes(fresh.entry) == b"rewrap payload one"

    # Rotation refuses a missing key when encrypted entries exist and never
    # overwrites an invalid key file.
    os.unlink(store.key_path())
    assert store.rotate_key() is None
    assert not Path(store.key_path()).exists()
    Path(store.key_path()).write_bytes(b"not-json")
    os.chmod(store.key_path(), 0o600)
    assert store.rotate_key() is None
    assert Path(store.key_path()).read_bytes() == b"not-json"


def test_key_purpose_separation_and_host_keyed_ids(tmp_path):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    assert store.host_entry_id("same host payload") == store.host_entry_id("same host payload")
    host_key_path = directory / ".sutra-host-key"
    host_key = host_key_path.read_bytes()
    entry = store.put("payload")
    encryption_key = json.loads(Path(store.key_path()).read_text())
    key_bytes = bytes.fromhex(encryption_key["keys"][encryption_key["active_key_id"]])
    assert key_bytes != host_key
    assert host_key_path.read_bytes() == host_key
    store.rotate_key()
    assert host_key_path.read_bytes() == host_key
    assert store.read_bytes(entry) == b"payload"


def test_failed_write_leaves_no_plaintext_or_partial_entry(tmp_path, monkeypatch):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    real_write = store._write_atomic

    def flaky(path, data):
        if path.endswith(".json"):
            raise OSError("disk full")
        return real_write(path, data)

    monkeypatch.setattr(store, "_write_atomic", flaky)
    assert store.put("must not leak to disk") is None
    assert [name for name in os.listdir(directory) if name.startswith("su_")] == []
    assert [name for name in os.listdir(directory) if name.startswith(".tmp-")] == []
    for name in os.listdir(directory):
        if name.endswith(".txt"):
            assert b"must not leak" not in (directory / name).read_bytes()


NODE_ARGS = """
const b = require(process.argv[1]);
const args = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const reply = b.processResult(
  args.text, 24576, 12288, 6144, args.store, 0,
  "bash", "s1", "balanced", "off", "off", 4, 50, "nominal", 0, true, null,
  33554432, 134217728, 2000, args.keyFile);
process.stdout.write(JSON.stringify(reply));
"""


def _node_store_call(text: str, store_dir: Path, key_file: Path):
    payload = json.dumps({"text": text, "store": str(store_dir),
                          "keyFile": str(key_file)})
    out = subprocess.run(["node", "-e", NODE_ARGS, str(ROOT / "rust" / "sutra-node")],
                         input=payload, capture_output=True, text=True, check=True,
                         timeout=120)
    return json.loads(out.stdout)


@pytest.mark.skipif(not BINDING.is_file() or shutil.which("node") is None,
                    reason="requires the compiled Node binding")
def test_python_and_rust_store_crypto_cross_compat(tmp_path):
    directory = tmp_path / "store"
    key_file = Path(str(directory) + ".key")
    store = Store(_config(directory))
    text = "".join(
        f"2026-01-01T00:00:00Z worker {i % 7} line {i} some log text here\n"
        for i in range(700))
    # Rust writes an encrypted entry; Python reads it byte for byte.
    reply = _node_store_call(text, directory, key_file)
    assert reply and reply["changed"] is True
    entry_id = reply["id"]
    assert entry_id == _entry_id(text)
    raw = (directory / f"{entry_id}.txt").read_bytes()
    assert raw.startswith(b"SUTRAENC")
    assert text.encode() not in raw
    lookup = store.get(entry_id)
    assert lookup.status == "ok" and lookup.entry is not None
    assert store.read_bytes(lookup.entry) == text.encode()
    assert json.loads((directory / f"{entry_id}.json").read_text())["version"] == 2

    # Python writes an entry; Rust reuses and verifies it without rewriting.
    other = "".join(
        f"2026-01-02T00:00:00Z python {i % 5} line {i} some payload text here\n"
        for i in range(700))
    other_id = _entry_id(other)
    written = store.put(other, entry_id=other_id)
    assert written is not None
    stamp = Path(written.data_path).stat().st_mtime_ns
    reused = _node_store_call(other, directory, key_file)
    assert reused and reused["id"] == other_id
    assert Path(written.data_path).stat().st_mtime_ns == stamp
    assert store.read_bytes(store.get(other_id).entry) == other.encode()

    # A legacy v1 plaintext entry is declined by native without being rewritten.
    legacy_dir = tmp_path / "legacy-store"
    legacy_text = "".join(f"line {i} legacy plaintext output padding\n" for i in range(900))
    legacy_id, _ = _legacy_entry(legacy_dir, legacy_text)
    legacy_before = (legacy_dir / f"{legacy_id}.txt").read_bytes()
    declined = _node_store_call(legacy_text, legacy_dir, tmp_path / "legacy-store.key")
    assert declined is None
    assert (legacy_dir / f"{legacy_id}.txt").read_bytes() == legacy_before
    assert not (tmp_path / "legacy-store.key").exists()


def test_missing_crypto_support_fails_closed(tmp_path, monkeypatch):
    store = Store(_config(tmp_path / "store"))
    entry = store.put("existing encrypted payload")
    assert entry is not None
    sc = plugin_module("store_crypto")
    monkeypatch.setattr(sc, "crypto_available", lambda: False)
    lookup = store.get(entry.id)
    assert lookup.status == "unavailable" and lookup.reason == "crypto"
    with pytest.raises(OSError):
        store.read_bytes(entry)
    assert store.verify(entry) is False
    response = json.loads(plugin_module("recovery").restore(
        {"id": entry.id, "mode": "full"}, store=store))
    assert response["status"] == "unavailable"
    assert "SUTRA_STORE" not in response["note"]
    assert store.put("no plaintext fallback") is None

    fresh = Store(_config(tmp_path / "fresh"))
    assert fresh.put("refused before any key is made") is None
    assert not Path(fresh.key_path()).exists()
    assert fresh.usage() == (0, 0)


def test_security_workflow_audits_runtime_dependencies():
    text = (ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    assert 'project_table.get("dependencies", [])' in text
    dependabot = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert "cryptography" in dependabot


def test_config_exposes_default_and_override_key_file(tmp_path, monkeypatch):
    config_mod = plugin_module("config")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SUTRA_STORE_DIR", raising=False)
    monkeypatch.delenv("SUTRA_STORE_KEY_FILE", raising=False)
    cfg = config_mod.resolve()
    assert cfg.store_key_file == str(tmp_path / "home" / "cache" / "sutra-store.key")
    assert cfg.as_dict()["store_key_file"] == cfg.store_key_file
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "custom" / "store"))
    assert config_mod.resolve().store_key_file == str(tmp_path / "custom" / "store.key")
    monkeypatch.setenv("SUTRA_STORE_KEY_FILE", "~/private/store.key")
    override = config_mod.resolve()
    assert override.store_key_file == os.path.abspath(
        os.path.expanduser("~/private/store.key"))
    store_config = StoreConfig.from_config(override)
    assert store_config.key_file == override.store_key_file
    resolved_store = Store(store_config)
    assert resolved_store.key_path() == override.store_key_file


def test_rewrap_metadata_failure_recovers_and_preserves_metadata(tmp_path, monkeypatch):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    first_text = "rewrap crash first payload"
    second_text = "rewrap crash second payload"
    first_id = "su_" + "a" * 32
    second_id = "su_" + "b" * 32
    first = store.put(first_text, entry_id=first_id, tool_name="bash",
                      session_id="s1", now=1000.0)
    assert first is not None
    store.put(first_text, entry_id=first_id, tool_name="read", session_id="s2")
    second = store.put(second_text, entry_id=second_id, session_id="s3", now=1001.0)
    assert second is not None
    old_meta_first = json.loads(Path(first.meta_path).read_text())
    old_meta_second = json.loads(Path(second.meta_path).read_text())
    old_key_id = old_meta_first["encryption"]["key_id"]
    new_id = store.rotate_key()
    assert new_id and new_id != old_key_id

    real_write = store._write_atomic

    def fail_one_meta(path, data):
        if path == first.meta_path:
            raise OSError("simulated metadata failure")
        return real_write(path, data)

    monkeypatch.setattr(store, "_write_atomic", fail_one_meta)
    store.rewrap()
    monkeypatch.setattr(store, "_write_atomic", real_write)

    # The target's data moved to the new key id while metadata still names old.
    raw_first = Path(first.data_path).read_bytes()
    assert raw_first[:8] == b"SUTRAENC"
    assert raw_first[12:20] == bytes.fromhex(new_id)
    assert json.loads(Path(first.meta_path).read_text())["encryption"]["key_id"] == old_key_id

    # get() detects and repairs the crash window under the lock.
    lookup = store.get(first_id)
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.key_id == new_id
    assert store.read_bytes(lookup.entry) == first_text.encode()
    fixed = json.loads(Path(first.meta_path).read_text())
    assert fixed["encryption"]["key_id"] == new_id
    assert fixed["id"] == first_id
    assert fixed["created_at"] == old_meta_first["created_at"]
    assert fixed["sha256"] == old_meta_first["sha256"]
    assert fixed["original_bytes"] == old_meta_first["original_bytes"]
    assert fixed["stored_bytes"] == old_meta_first["stored_bytes"]
    assert fixed["tool"] == "bash" and fixed["session_id"] == "s1"
    assert fixed["callers"] == old_meta_first["callers"]

    # read_bytes() with the pre-crash Entry also recovers the exact bytes.
    stale_lookup = store.get(second_id)
    assert stale_lookup.status == "ok" and stale_lookup.entry is not None
    # Simulate the same crash window on the second entry without get first.
    keyring = store._require_keyring()
    plain = store.read_bytes(stale_lookup.entry)
    blob = crypto.seal(plain, second_id, len(plain),
                       old_meta_second["sha256"], keyring)
    Path(second.data_path).write_bytes(blob)
    assert json.loads(Path(second.meta_path).read_text())["encryption"]["key_id"] == old_key_id
    assert store.read_bytes(stale_lookup.entry) == second_text.encode()
    repaired = json.loads(Path(second.meta_path).read_text())
    assert repaired["encryption"]["key_id"] == keyring.active_key_id


def test_rewrap_crash_window_rejects_unknown_key_and_tamper(tmp_path):
    directory = tmp_path / "store"
    store = Store(_config(directory))
    text = "crash window tamper target"
    entry_id = "su_" + "c" * 32
    entry = store.put(text, entry_id=entry_id, session_id="s1")
    assert entry is not None
    digest = entry.sha256
    old_key_id = json.loads(Path(entry.meta_path).read_text())["encryption"]["key_id"]
    new_id = store.rotate_key()
    assert new_id and new_id != old_key_id

    # Unknown header key id: never repaired, get reports unavailable.
    foreign = crypto.new_keyring()
    blob = crypto.seal(text.encode(), entry_id, len(text.encode()), digest,
                       foreign)
    Path(entry.data_path).write_bytes(blob)
    lookup = store.get(entry_id)
    assert lookup.status == "unavailable" and lookup.reason == "key"
    assert json.loads(Path(entry.meta_path).read_text())["encryption"]["key_id"] == old_key_id
    with pytest.raises(OSError):
        store.read_bytes(entry)
    assert json.loads(Path(entry.meta_path).read_text())["encryption"]["key_id"] == old_key_id

    # Tampered ciphertext under a valid header key: rejected without repair.
    keyring = store._require_keyring()
    blob = bytearray(crypto.seal(text.encode(), entry_id, len(text.encode()),
                                 digest, keyring))
    blob[-1] ^= 0x5A
    Path(entry.data_path).write_bytes(bytes(blob))
    with pytest.raises(OSError):
        store.read_bytes(entry)
    assert json.loads(Path(entry.meta_path).read_text())["encryption"]["key_id"] == old_key_id


def test_keyring_creation_failure_cleans_temp_and_partial_files(tmp_path, monkeypatch):
    ring = crypto.new_keyring()
    path = tmp_path / "store.key"
    real_write = os.write

    def partial_then_fail(fd, data):
        real_write(fd, bytes(data[:3]))
        raise OSError("simulated write failure")

    monkeypatch.setattr(crypto.os, "write", partial_then_fail)
    with pytest.raises(OSError):
        crypto.create_keyring_file(str(path), ring)
    monkeypatch.setattr(crypto.os, "write", real_write)
    assert not path.exists()
    assert not [n for n in os.listdir(tmp_path) if n.startswith(".tmp-key-")]

    real_fsync = os.fsync
    calls = {"n": 0}

    def fail_fsync(fd):
        calls["n"] += 1
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(crypto.os, "fsync", fail_fsync)
    with pytest.raises(OSError):
        crypto.create_keyring_file(str(path), ring)
    monkeypatch.setattr(crypto.os, "fsync", real_fsync)
    assert not path.exists()
    assert not [n for n in os.listdir(tmp_path) if n.startswith(".tmp-key-")]

    # No-hardlink fallback: the final path is created exclusively, then the
    # fsync failure removes the partial final file and the temp file.
    real_link = os.link

    def no_link(src, dst):
        raise OSError(errno.EPERM, "hard links unsupported")

    fsync_calls = {"n": 0}

    def fail_second_fsync(fd):
        fsync_calls["n"] += 1
        if fsync_calls["n"] == 2:
            raise OSError("simulated final fsync failure")
        return real_fsync(fd)

    monkeypatch.setattr(crypto.os, "link", no_link)
    monkeypatch.setattr(crypto.os, "fsync", fail_second_fsync)
    with pytest.raises(OSError):
        crypto.create_keyring_file(str(path), ring)
    monkeypatch.setattr(crypto.os, "link", real_link)
    monkeypatch.setattr(crypto.os, "fsync", real_fsync)
    assert not path.exists()
    assert not [n for n in os.listdir(tmp_path) if n.startswith(".tmp-key-")]

    # replace_keyring_file cleans its temp on write/fsync/rename failure.
    target = tmp_path / "replace.key"
    crypto.create_keyring_file(str(target), ring)
    before = target.read_bytes()

    def fail_replace_fsync(fd):
        raise OSError("simulated replace fsync failure")

    monkeypatch.setattr(crypto.os, "fsync", fail_replace_fsync)
    with pytest.raises(OSError):
        crypto.replace_keyring_file(str(target), crypto.new_keyring())
    monkeypatch.setattr(crypto.os, "fsync", real_fsync)
    assert target.read_bytes() == before
    assert not [n for n in os.listdir(tmp_path) if n.startswith(".tmp-key-")]


def test_parse_keyring_rejects_deeply_nested_json():
    deep = b"[" * 5000 + b"]" * 5000
    assert crypto.parse_keyring(deep) is None
