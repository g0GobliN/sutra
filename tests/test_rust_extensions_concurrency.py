"""The native extensions must stay deterministic when a host uses them in parallel.

Hosts compress several tool results at once, and every native path is shared
between calls. These tests drive ``core.process_text`` from a thread pool and
compare each outcome with the one the same call produced serially, so a race in
the scanner, the wording pass or the content-addressed id shows up as a
difference rather than as a flaky failure somewhere else.
"""

from __future__ import annotations

import importlib
from concurrent.futures import ThreadPoolExecutor

import pytest

core = importlib.import_module("sutra_plugin.core")
_config = importlib.import_module("sutra_plugin.config")
store_module = importlib.import_module("sutra_plugin.store")

PAYLOADS = [
    "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
    "ValueError: boom",
    "{\"alpha\": 1, \"beta\": [2, 3], \"gamma\": {\"delta\": 4}}\n" + "row\n" * 40,
    "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b",
    "Note that this is due to the fact that it is cold. " * 30,
    "\x1b[31mred\x1b[0m " + "a line of ordinary output\n" * 25,
]


@pytest.fixture()
def configured_store(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.delenv("SUTRA_STORE", raising=False)
    return _config.resolve()


def test_parallel_calls_match_the_serial_results(configured_store) -> None:
    cfg = configured_store
    expected = [core.process_text(PAYLOADS[i % len(PAYLOADS)], cfg=cfg,
                                  tool_name=f"tool-{i % len(PAYLOADS)}",
                                  session_id=f"s-{i % 2}")
                for i in range(48)]

    def call(index: int):
        return core.process_text(PAYLOADS[index % len(PAYLOADS)], cfg=cfg,
                                 tool_name=f"tool-{index % len(PAYLOADS)}",
                                 session_id=f"s-{index % 2}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        actual = list(pool.map(call, range(48)))

    for want, got in zip(expected, actual):
        assert (got.changed, got.output, got.id, got.rule) == (
            want.changed, want.output, want.id, want.rule)


def test_every_parallel_marker_resolves_from_the_store(configured_store) -> None:
    cfg = configured_store

    def call(index: int):
        return core.process_text(PAYLOADS[index % len(PAYLOADS)], cfg=cfg,
            tool_name=f"tool-{index % len(PAYLOADS)}",
            session_id=f"s-{index % 2}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(call, range(48)))

    open_store = store_module.Store(store_module.StoreConfig.from_env(), cfg)
    for outcome in outcomes:
        if not outcome.marker:
            continue
        assert outcome.id is not None
        assert f"[sutra:{outcome.id}" in outcome.output
        assert open_store.get(outcome.id).status == "ok"
