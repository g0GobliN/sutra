"""Golden coverage for the single native helper implementations."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import load_plugin, plugin_module

load_plugin()
config = plugin_module("config")
core = plugin_module("core")
engine = plugin_module("engine")
hybrid = plugin_module("hybrid")
parsers = plugin_module("parsers")
prompt = plugin_module("prompt")

ROOT = Path(__file__).resolve().parent.parent
NODE_MODULE = ROOT / "rust" / "sutra-node" / "sutra_node.node"
NODE_HAS_BINDING = shutil.which("node") is not None and NODE_MODULE.is_file()
HELPERS = json.loads(
    (ROOT / "tests" / "fixtures" / "golden_helpers.json").read_text(encoding="utf-8")
)


def test_native_log_detector_matches_golden() -> None:
    binding = engine._RUST_PATCH
    check = getattr(binding, "looks_like_test_or_log", None) if binding is not None else None
    if check is None:
        pytest.skip("rust/engine-rs log detector not built")
    for text, expected in HELPERS["log"]:
        assert check(text) is expected, repr(text)
        assert engine._looks_like_test_or_log(text) is expected


def test_pipe_delimited_log_skips_new_parser_route() -> None:
    log = "".join(f"{i:04d} | ordinary log row for the benchmark\n"
                  for i in range(700))
    assert parsers._might_be_new_parser_input(log) is False
    assert parsers.PARSER_REGISTRY.find(log) is None
    table = " id | name\n----+------\n" + "".join(
        f" {i:2d} | user{i}\n" for i in range(1, 20))
    assert parsers._might_be_new_parser_input(table) is True
    assert parsers.PARSER_REGISTRY.find(table).name == "tabular"


def _node_process_full(text: str, store: Path, cfg) -> object:
    script = (
        "const b = require(process.argv[1]);"
        "const args = JSON.parse(require('node:fs').readFileSync(0,'utf8'));"
        "process.stdout.write(JSON.stringify(b.processResult("
        "args.text, args.maxBytes, args.headBytes, args.tailBytes, args.store,"
        " args.ttl, args.tool, args.session, args.mode, args.policyMode,"
        " args.searchMode, args.searchPasses, args.searchBudgetMs,"
        " args.searchOverhead, args.jsonItems, args.reuse, args.maxTokens,"
        " args.entryBytes, args.totalBytes, args.entries, args.keyFile)));"
    )
    store.mkdir(parents=True, exist_ok=True)
    payload = {
        "text": text,
        "maxBytes": cfg.max_bytes,
        "headBytes": cfg.head_bytes,
        "tailBytes": cfg.tail_bytes,
        "store": str(store),
        "ttl": 0,
        "tool": "bench",
        "session": "adaptive",
        "mode": "balanced",
        "policyMode": cfg.policy_mode,
        "searchMode": "off",
        "searchPasses": 4,
        "searchBudgetMs": 50,
        "searchOverhead": "nominal",
        "jsonItems": 0,
        "reuse": True,
        "maxTokens": None,
        "entryBytes": cfg.store_max_entry_bytes,
        "totalBytes": cfg.store_max_bytes,
        "entries": cfg.store_max_entries,
        "keyFile": str(store) + ".key",
    }
    out = subprocess.run(
        ["node", "-e", script, str(NODE_MODULE)],
        input=json.dumps(payload),
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(not NODE_HAS_BINDING,
                    reason="node or rust/sutra-node/sutra_node.node is not available")
def test_native_adaptive_balanced_match_python() -> None:
    progress = "\n".join(
        f"[{i:05d}/08000] Compiling src/module_{i}.c" for i in range(1200))
    timestamp_log = "".join(
        f"2026-01-01T00:00:00Z INFO worker {i % 7} line {i} finished\n"
        for i in range(700))
    for payload in (progress, timestamp_log):
        with tempfile.TemporaryDirectory() as tmp:
            py_store = Path(tmp) / "py-store"
            native_store = Path(tmp) / "native-store"
            cfg = replace(
                config.resolve(),
                mode="balanced",
                search_mode="off",
                policy_mode="balanced",
                store_enabled=True,
                store_dir=str(py_store),
                store_ttl_hours=0,
            )
            py_store.mkdir(parents=True, exist_ok=True)
            expected = core.process_text(
                payload, cfg=cfg, tool_name="bench", session_id="adaptive")
            native = _node_process_full(payload, native_store, cfg)
            assert native is not None, "adaptive log must answer natively"
            assert native["changed"] == expected.changed
            assert native["text"] == expected.output
            assert native["id"] == expected.id


@pytest.mark.skipif(not NODE_HAS_BINDING,
                    reason="node or rust/sutra-node/sutra_node.node is not available")
@pytest.mark.parametrize("layout", [
    ("prebuilds",),
    ("node_modules", "@goblin01", "core", "prebuilds"),
])
def test_openclaw_plugin_loads_a_prebuilt_binding(tmp_path: Path, layout) -> None:
    """A host plugin finds the binding under prebuilds/<triple>/ or the published package."""
    import platform
    import sys

    machine = platform.machine().lower()
    triple = {
        ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
        ("Linux", "aarch64"): "aarch64-unknown-linux-gnu",
        ("Darwin", "x86_64"): "x86_64-apple-darwin",
        ("Darwin", "arm64"): "aarch64-apple-darwin",
        ("Windows", "AMD64"): "x86_64-pc-windows-msvc",
    }.get((platform.system(), machine))
    if triple is None:
        pytest.skip(f"no prebuild triple for {platform.system()}/{machine}")
    openclaw = plugin_module("openclaw")
    plugin = tmp_path / "plugin.js"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=tmp_path / "home",
                        pythonpath=str(ROOT.parent)),
        encoding="utf-8",
    )
    prebuild = tmp_path.joinpath(*layout, triple, "sutra_node.node")
    prebuild.parent.mkdir(parents=True)
    shutil.copy2(NODE_MODULE, prebuild)
    script = (
        "const plugin = require(process.argv[1]);"
        "const core = plugin._probe.loadNativeCore();"
        "if (!core) process.exit(2);"
        "process.stdout.write(String(core.processResultArity()));"
    )
    out = subprocess.run(["node", "-e", script, str(plugin)],
                         capture_output=True, text=True, check=True)
    assert int(out.stdout.strip()) >= 21


def test_native_canonical_json_matches_python_reference() -> None:
    binding = engine._RUST_PATCH
    size_fn = getattr(binding, "canonical_json_len", None) if binding is not None else None
    digest_fn = (getattr(binding, "canonical_json_sha256", None)
                 if binding is not None else None)
    text_fn = getattr(binding, "canonical_json_text", None) if binding is not None else None
    if size_fn is None or digest_fn is None or text_fn is None:
        pytest.skip("rust/engine-rs canonical JSON helpers not built")
    samples = [
        None, True, False, 0, -1, 42, 2 ** 80, -10 ** 40,
        0.2, 1.0, -0.0, 1e-7, 1e-6, 1e20, 123456789.123456,
        float("nan"), float("inf"), float("-inf"),
        "", "plain", "a\"b\\c\n\t\r\b\f\x00\x01\x1f\x7f",
        "café", "雪", "\u2028\u2029", "/", "x" * 300,
        [], [1, 2, 3], (1, 2), {}, {"b": 1, "a": 2}, {1: "a"},
        {2: "a", 10: "b"}, {True: "a"}, {"a": {"y": "雪", "x": 1e-5}},
        {"messages": [{"role": "user", "content": "hello" * 50}],
         "z": [True, None, 3]},
    ]
    for value in samples:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        expected_len = len(encoded)
        expected_digest = hashlib.sha256(encoded).hexdigest()
        assert size_fn(value) == expected_len
        assert digest_fn(value) == expected_digest
        assert text_fn(value).encode("utf-8") == encoded
        assert hybrid._serialized_bytes(value) == expected_len
        assert hybrid._schema_json_bytes(value) == expected_len
        assert hybrid._request_digest(value) == expected_digest
        assert hybrid.request_tokens(value) == (
            expected_len + config.BYTES_PER_TOKEN_ESTIMATE - 1
        ) // config.BYTES_PER_TOKEN_ESTIMATE
    # Unsupported mixed-key dicts fail like a serialization exception: the
    # helpers' contract is 0 / empty string, never a second Python serializer.
    assert size_fn({1: "a", "b": 2}) is None
    assert hybrid._serialized_bytes({1: "a", "b": 2}) == 0
    assert hybrid._request_digest({"a": "\ud800"}) == ""


def test_native_preview_salient_matches_golden() -> None:
    binding = engine._RUST_ELIDE
    for body, limit, expected in HELPERS["salient"]:
        assert binding.preview_salient(body, limit) == expected, (limit, repr(body[:80]))
        assert prompt._salient(body, limit=limit) == expected, (limit, repr(body[:80]))


def test_native_collapse_runs_matches_golden() -> None:
    binding = engine._RUST_PATCH
    native = getattr(binding, "collapse_runs", None) if binding is not None else None
    if native is None:
        pytest.skip("rust/engine-rs collapse_runs helper not built")
    for text, expected in HELPERS["collapse"]:
        assert native(text) == expected, repr(text)
        assert prompt._collapse_runs(text) == expected


def test_table_payload_fast_path_matches_python_registry() -> None:
    mixed = "".join(f"{i:04d} | ordinary log row for the benchmark\n"
                    for i in range(700))
    markdown = "| id | name | status |\n| ---: | :--- | :---: |\n" + "".join(
        f"| {i} | user{i} | ok |\n" for i in range(20))
    pipe = " id | name\n----+------\n" + "".join(
        f" {i:2d} | user{i}\n" for i in range(20))
    psql = ("$ psql -c \"SELECT id, name\"\n\n"
            " id | name\n------+------\n"
            + "".join(f" {i:2d} | user{i}\n" for i in range(20)))
    csv_text = "id,name,status\n" + "".join(
        f"{i},user{i},ok\n" for i in range(20))
    tsv_text = "id\tname\n" + "".join(f"{i}\tuser{i}\n" for i in range(20))
    json_log_field = "\n".join(
        f"log line {i}: request processed, trace id {i * 977}, payload ok"
        for i in range(300))
    ansible = "host-1 | SUCCESS => {\"changed\": false}\n" * 20
    tiny = "a,b\n1,2\n"
    for payload in (mixed, markdown, pipe, psql, csv_text, tsv_text,
                    json_log_field, ansible, tiny):
        found = parsers.PARSER_REGISTRY.find(payload)
        reference = parsers.PARSER_REGISTRY._find_python(payload)
        assert (found.name if found else None) == (
            reference.name if reference else None), repr(payload[:160])
    assert parsers.PARSER_REGISTRY.find(mixed) is None
    assert parsers.PARSER_REGISTRY.find(markdown).name == "tabular"
    assert parsers.PARSER_REGISTRY.find(pipe).name == "tabular"
    assert parsers.PARSER_REGISTRY.find(json_log_field) is None
