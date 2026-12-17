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
from pathlib import Path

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

    store = store_mod.Store(
        store_mod.StoreConfig.from_config(cfg), telemetry_config=cfg
    )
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
    cfg = store_mod.StoreConfig(
        directory=str(tmp_path / "store"), enabled=True, ttl_hours=168
    )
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


def test_refused_marker_leaves_no_entry_behind(tmp_path, monkeypatch):
    """A rewrite that fails the marker check must not retain anything.

    The store write happens after every refusal check, so a marker that does
    not quote the prospective id returns the original *and* leaves the store
    empty: no unreachable entry is created for a rewrite nobody received.
    """
    cfg = _cfg(tmp_path, monkeypatch)

    def fake_compress(text, *, ref=None, cfg=None, **kwargs):
        stats = {
            "changed": True,
            "omitted_bytes": 64,
            "partial": False,
            "original_bytes": len(text.encode("utf-8")),
            "rule": "elide",
        }
        # Shorter than the input, so the growth check passes; no marker.
        return text[: len(text) // 2], stats

    monkeypatch.setattr(engine, "compress", fake_compress)
    out, stats = core._compress_and_store(_payload(), cfg=cfg)

    assert out == _payload()
    assert stats["stored"] is False
    assert stats["id"] is None
    assert stats["rule"] == "recovery-marker-failed-kept"
    assert not list((tmp_path / "store" / "entries").glob("su_*"))


def test_reused_entry_keeps_every_caller(tmp_path, monkeypatch):
    """Two tools reaching the same bytes share one entry and keep both callers."""
    cfg = _cfg(tmp_path, monkeypatch)
    store_cfg = store_mod.StoreConfig.from_config(cfg)
    store = store_mod.Store(store_cfg)
    text = "shared bytes reachable from two hosts"

    first = store.put(text, tool_name="hermes", session_id="s1")
    second = store.put(text, tool_name="dsh", session_id="s2", entry_id=first.id)

    assert second is not None
    assert second.id == first.id
    meta_path = Path(store.meta_path(first.id))
    meta = __import__("json").loads(meta_path.read_text())
    # Provenance stays with the writer; every later reference is appended.
    assert meta["tool"] == "hermes"
    assert meta["session_id"] == "s1"
    callers = [(caller["tool"], caller["session_id"]) for caller in meta["callers"]]
    assert callers == [("hermes", "s1"), ("dsh", "s2")]
    assert store.get(first.id).status == "ok"


def test_marker_naming_another_id_is_refused(tmp_path, monkeypatch):
    """The quoted id is compared as a token, not as a substring of prose."""
    cfg = _cfg(tmp_path, monkeypatch)
    other = "su_" + "b" * 32

    def fake_compress(text, *, ref=None, cfg=None, **kwargs):
        stats = {
            "changed": True,
            "omitted_bytes": 64,
            "partial": False,
            "original_bytes": len(text.encode("utf-8")),
            "rule": "elide",
        }
        # A marker that names some other entry (e.g. a truncated or stale id).
        body = text[: len(text) // 2].rstrip()
        return f"{body}\n[sutra: partial · 64 bytes summarised · id={other}]", stats

    monkeypatch.setattr(engine, "compress", fake_compress)
    out, stats = core._compress_and_store(_payload(), cfg=cfg)

    assert out == _payload()
    assert stats["rule"] == "recovery-marker-failed-kept"
    assert stats["stored"] is False
    assert not list((tmp_path / "store" / "entries").glob("su_*"))


def test_a_payload_may_mention_another_id_and_still_store(tmp_path, monkeypatch):
    """Membership, not equality: prose can legitimately mention a second id."""
    cfg = _cfg(tmp_path, monkeypatch)
    payload = _payload()
    prospective = "su_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
    other = "su_" + "s" * 32

    def fake_compress(text, *, ref=None, cfg=None, **kwargs):
        stats = {
            "changed": True,
            "omitted_bytes": 64,
            "partial": False,
            "original_bytes": len(text.encode("utf-8")),
            "rule": "elide",
        }
        body = text[: len(text) // 2].rstrip()
        return (f"{body}\n[sutra: partial · 64 bytes summarised · id={prospective}]"
                f"\nAn earlier marker quoted {other}."), stats

    monkeypatch.setattr(engine, "compress", fake_compress)
    out, stats = core._compress_and_store(payload, cfg=cfg)

    assert stats["stored"] is True
    assert stats["id"] == prospective
    assert prospective in out


def test_engine_compress_quotes_the_reference_it_is_given():
    """The marker names the caller's id, not one the engine mints itself.

    `_compress_and_store` refuses a rewrite whose marker omits the id it is
    about to store under, so this is the coupling that makes the refusal safe:
    the engine must render the id from the `Ref` it was handed.
    """
    quoted = "su_" + "0123456789abcdef" * 2
    out, _stats = engine.compress(_payload(), ref=engine.Ref(quoted, None))
    assert out != _payload()
    assert f"id={quoted}" in out, "the marker must quote the reference id"
    assert quoted in out and "id=su_" in out


def test_text_without_a_utf8_form_is_kept_under_its_own_rule(tmp_path, monkeypatch):
    """A lone surrogate has no id, so it is kept by name, not by accident."""
    cfg = _cfg(tmp_path, monkeypatch)
    text = "ok \ud800 tail\n" * 200

    out, stats = core._compress_and_store(text, cfg=cfg, tool_name="terminal")

    assert out == text
    assert stats["rule"] == "invalid-utf8-kept"
    assert stats["stored"] is False
    assert stats["changed"] is False


def test_a_payload_without_a_utf8_form_is_kept_when_the_store_is_enabled(sutra):
    """A lone surrogate must not compare against the store's byte limit.

    The refusal chain priced the rewrite by encoding the original, but text
    that has no UTF-8 form left that length at ``None`` and the next branch
    compared ``None > max_entry_bytes``. Keep the payload under the rule that
    already describes it, whatever the store's state.
    """
    payload = "\ud800" + "word " * 400

    outcome = sutra.process_text(payload)

    assert outcome.output == payload
    assert outcome.rule == "invalid-utf8-kept"
    assert outcome.changed is False


def test_same_size_corruption_keeps_full_output(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    text = _payload()
    _, first = core._compress_and_store(text, cfg=cfg, tool_name="terminal")
    assert first["stored"]
    store = store_mod.Store(store_mod.StoreConfig.from_config(cfg))
    data = Path(store.data_path(first["id"]))
    meta = Path(store.meta_path(first["id"]))
    before = meta.read_bytes()
    raw = data.read_bytes()
    damaged = bytes([raw[0] ^ 0xFF]) + raw[1:]
    data.write_bytes(damaged)

    out, stats = core._compress_and_store(text, cfg=cfg, tool_name="second")
    assert out == text
    assert stats["changed"] is False
    assert stats["rule"] == "recovery-store-failed-kept"
    assert meta.read_bytes() == before
    assert data.read_bytes() == damaged
