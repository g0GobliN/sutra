"""One compression pass per payload, under a content-addressed recovery id.

The seam used to compress twice: once to decide, then again with the id the
store had just minted so the marker could quote it. The marker now names a
prospective id derived from the payload, so a single pass produces the final
text and the entry is committed under exactly that id.

These tests own the two properties that make the change safe: the engine runs
once (measured, not assumed) and the id a marker quotes is the id the store
holds, including when the same bytes are compressed twice.
"""

import hashlib
import os
import re

from conftest import plugin_module

core = plugin_module("core")
config = plugin_module("config")
engine = plugin_module("engine")
recovery = plugin_module("recovery")
store_mod = plugin_module("store")

ID_RE = re.compile(r"^su_[0-9a-f]{32}$")
MARKED_RE = re.compile(r"id=(su_[0-9a-f]{32})")


def _payload():
    lines = [f"build line {i} nominal output with padding" for i in range(3000)]
    lines[1500] = "CLUE: single-pass-token"
    return "\n".join(lines)


def _cfg(tmp_path, monkeypatch, **env):
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STORE", "1")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return config.resolve()


def test_one_engine_pass_per_payload(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    calls = []
    real = engine.compress

    def counted(*args, **kwargs):
        calls.append(kwargs.get("ref"))
        return real(*args, **kwargs)

    monkeypatch.setattr(core.engine, "compress", counted)
    text = _payload()
    result = core._compress_and_store(text, cfg=cfg, tool_name="terminal")
    out, stats = result

    assert len(calls) == 1, f"expected one compression pass, saw {len(calls)}"
    assert stats["stored"] is True and stats["id"]
    assert ID_RE.fullmatch(stats["id"])
    assert f"id={stats['id']}" in out
    assert "CLUE: single-pass-token" not in out


def test_marker_quotes_the_stored_id_and_restores(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    text = _payload()

    out, stats = core._compress_and_store(text, cfg=cfg, tool_name="terminal")
    quoted = MARKED_RE.search(out)
    assert quoted is not None
    entry_id = quoted.group(1)
    assert entry_id == stats["id"]

    store = store_mod.Store(store_mod.StoreConfig.from_config(cfg), telemetry_config=cfg)
    lookup = store.get(entry_id)
    assert lookup.status == "ok"
    assert store.read_bytes(lookup.entry) == text.encode("utf-8")


def test_same_text_reuses_the_entry_without_rewriting(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    text = _payload()

    _, first = core._compress_and_store(text, cfg=cfg, tool_name="terminal")
    data_path = os.path.join(str(tmp_path / "store"), first["id"] + ".txt")
    before = os.stat(data_path).st_mtime_ns

    _, second = core._compress_and_store(text, cfg=cfg, tool_name="terminal")
    after = os.stat(data_path).st_mtime_ns

    assert first["id"] == second["id"]
    assert before == after, "a content-addressed repeat must not rewrite the data file"


def test_disabled_store_keeps_the_original(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch, SUTRA_STORE="0")
    text = _payload()

    out, stats = core._compress_and_store(text, cfg=cfg)
    assert out == text
    assert stats["changed"] is False
    assert stats["rule"] == "recovery-unavailable-kept"
    assert not os.path.exists(str(tmp_path / "store"))


def test_store_failure_keeps_the_original(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)

    def refusing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(store_mod.Store, "put", refusing)
    text = _payload()
    out, stats = core._compress_and_store(text, cfg=cfg)
    assert out == text
    assert stats["changed"] is False
    assert stats["rule"] == "recovery-store-failed-kept"


def test_explicit_id_appends_nothing_to_a_live_entry(tmp_path):
    cfg = store_mod.StoreConfig(directory=str(tmp_path / "store"), enabled=True,
                                ttl_hours=168)
    store = store_mod.Store(cfg)
    text = _payload()
    wanted = "su_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]

    first = store.put(text, entry_id=wanted)
    assert first is not None and first.id == wanted
    before = os.stat(first.data_path).st_mtime_ns
    second = store.put(text, entry_id=wanted)
    after = os.stat(second.data_path).st_mtime_ns

    assert second.id == wanted
    assert before == after
    assert store.get(wanted).status == "ok"
