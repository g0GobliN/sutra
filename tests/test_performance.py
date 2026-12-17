"""Performance regression guards.

Bounds are intentionally loose: machines vary widely, and these tests
exist to catch pathological slowdowns (quadratic scans, unbounded
retries, missing short-circuits), not to certify precise timings. Each
test also asserts functional outcomes, so a slow pass is still a
correct pass.
"""

import json
import os
import pytest
import time

from conftest import load_plugin, plugin_module

sutra = load_plugin()
config_mod = plugin_module("config")
store_mod = plugin_module("store")
Store = store_mod.Store
StoreConfig = store_mod.StoreConfig
recovery_mod = plugin_module("recovery")


def _elapsed(start: float) -> float:
    return time.perf_counter() - start


def test_compress_repeated_calls_stay_bounded(tmp_path, monkeypatch):
    text = "stable output line with some padding\n" * 100
    start = time.perf_counter()
    for _ in range(200):
        output, stats = sutra.compress(text)
        assert isinstance(output, str)
        assert stats.original_bytes == len(text.encode("utf-8"))
    assert _elapsed(start) < 10.0, _elapsed(start)


@pytest.mark.skipif(os.name == "nt", reason="store I/O quota is environment-sensitive on Windows")
def test_store_many_puts_stay_under_quota(tmp_path, monkeypatch):
    """2,000 inserts into a full quota stay inside a bounded amount of scanning.

    What costs time here is the algorithm, not the machine: a write into a full
    store sweeps the directory to evict, so the work is bounded by
    inserts x retained entries. Counting the directory names each insert scans
    measures that work exactly, while the same loop timed 4.5 s on an idle host
    and 10.4 s with a build running — which is why a wall-clock ceiling could
    fail a change that does not touch the store.

    Measured here, twice, identically: 2,000 payloads of 200 bytes into a
    64 KB store scan 1,067,948 names in 1,686 listings (the quota holds ~320
    entries, so a sweep runs per insert once it is full); the same payloads
    into a store whose quota never binds scan 30,736 names in 16. The
    allowances below leave 1.5x over those numbers — enough for a different
    directory layout, and still failed by a regression that scans twice as
    much. If a change legitimately moves the number, re-measure it and say so.
    """
    scanned = {"listings": 0, "names": 0}
    real_listdir = store_mod.os.listdir

    def counting(path):
        names = real_listdir(path)
        scanned["listings"] += 1
        scanned["names"] += len(names)
        return names

    def fill(name: str, max_bytes: int) -> list[str]:
        store = Store(StoreConfig(
            directory=str(tmp_path / name),
            max_bytes=max_bytes,
            max_entry_bytes=1_000,
            max_entries=10_000,
        ))
        ids = []
        for text in payloads:
            entry = store.put(text)
            assert entry is not None
            ids.append(entry.id)
        return ids

    payloads = [f"payload {i} " + "x" * 190 for i in range(2_000)]
    monkeypatch.setattr(store_mod.os, "listdir", counting)

    control = fill("store-unbounded", 1_000_000_000)
    assert control  # the payloads are retained either way
    plain = dict(scanned)
    scanned.update(listings=0, names=0)

    ids = fill("store-64k", 64_000)  # full after ~320 inserts, so it evicts
    assert scanned["names"] <= 1_600_000, scanned
    assert scanned["listings"] <= 2_500, scanned
    # No eviction means no sweep: the control is what a plain insert costs.
    assert plain["names"] <= 46_000, plain
    assert plain["listings"] <= 24, plain

    store = Store(StoreConfig(
        directory=str(tmp_path / "store-64k"),
        max_bytes=64_000,
        max_entry_bytes=1_000,
        max_entries=10_000,
    ))
    count, total = store.usage()
    assert total <= 64_000, (count, total)
    # every retained entry still reads back exactly
    for entry_id in ids[-50:]:
        assert store.get(entry_id).status == "ok"


def test_compress_large_compiler_diagnostic_stays_bounded(tmp_path):
    lines = [
        f"src/widget.c:{line}:{col}: warning: unused variable 'v{line % 40}'"
        f" (initialized and not used) [-Wunused-but-set-variable]"
        for line in range(1, 12000)
        for col in (1, 12)
    ]
    diagnostic = "\n".join(lines) + "\n"
    assert len(diagnostic) > 1_000_000

    start = time.perf_counter()
    output, stats = sutra.compress(diagnostic)
    assert _elapsed(start) < 15.0, _elapsed(start)
    assert isinstance(output, str)
    assert stats.original_bytes == len(diagnostic.encode("utf-8"))
    # fail-open guarantee: something round-trips
    assert len(output) > 0


def test_restore_after_many_puts_stays_bounded(tmp_path):
    store = Store(StoreConfig(
        directory=str(tmp_path / "store"),
        max_bytes=1_000_000,
        max_entries=10_000,
    ))
    payload = "restore-me payload segment " * 10
    entry = store.put(payload)
    assert entry is not None

    start = time.perf_counter()
    for _ in range(100):
        payload_json = recovery_mod.restore({"id": entry.id}, store=store)
        assert isinstance(payload_json, str)
    assert _elapsed(start) < 15.0, _elapsed(start)

    restored = json.loads(
        recovery_mod.restore({"id": entry.id, "mode": "full"}, store=store))
    assert restored["status"] == "ok"
    assert "restore-me payload segment" in restored["content"]


def test_config_resolve_repeated_calls_stay_bounded():
    start = time.perf_counter()
    for _ in range(500):
        cfg = config_mod.resolve()
        assert cfg is not None
    assert _elapsed(start) < 10.0, _elapsed(start)
