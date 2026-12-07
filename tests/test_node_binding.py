"""The Node binding must agree with the Python core on the same text.

Skipped when Node or the built module is absent, so a plain checkout and an
installed wheel keep running; ``scripts/build_node_binding.sh`` builds it.
"""

from __future__ import annotations

import base64
import importlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

config = importlib.import_module("sutra_plugin.config")
core = importlib.import_module("sutra_plugin.core")

_RANGE_RE = re.compile(r'start=(\d+), end=(\d+)')

engine = importlib.import_module("sutra_plugin.engine")
parsers = importlib.import_module("sutra_plugin.parsers")

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "rust" / "sutra-node"
BUILT = MODULE / "sutra_node.node"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not BUILT.is_file(),
    reason="node or rust/sutra-node/sutra_node.node is not available",
)

PAYLOADS = [
    "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
    "ValueError: boom",
    "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b",
    "{\"a\": 1, \"b\": [2, 3]}\njson output\nmore",
    "error: cannot compile\nwarning: deprecated\n",
    "\x1b[31mred text\x1b[0m and a plain sentence",
    "[tool: shell]\n$ pytest -q\nthe word is here",
    "",
]


def _node(name: str, text: str):
    script = (
        "const b = require(process.argv[1]);"
        f"const text = Buffer.from(process.argv[2], 'base64').toString('utf8');"
        f"process.stdout.write(JSON.stringify(b.{name}(text)));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(MODULE), base64.b64encode(text.encode()).decode()],
        check=True, capture_output=True, text=True,
    )
    return json.loads(out.stdout)


@pytest.mark.parametrize("text", PAYLOADS)
def test_find_agrees_with_python(text: str) -> None:
    found = parsers.PARSER_REGISTRY.find(text)
    expected = [] if found is None else [found.name]
    actual = [pair[0] for pair in _node("find", text)]
    order = json.loads(
        subprocess.run(
            ["node", "-e",
             "const b = require(process.argv[1]);"
             "process.stdout.write(JSON.stringify(b.parserOrder()));",
             str(MODULE)],
            check=True, capture_output=True, text=True,
        ).stdout
    )
    index_of = {name: position for position, name in enumerate(order)}
    assert actual[:1] == expected
    # Every name the binding reports must be a real parser, and the order must
    # be the registry order, so a stray or duplicated name cannot hide behind
    # the first element.
    assert all(name in index_of for name in actual)
    positions = [index_of[name] for name in actual]
    assert positions == sorted(set(positions))


@pytest.mark.parametrize("text", PAYLOADS)
def test_looks_like_patch_agrees_with_python(text: str) -> None:
    assert _node("looksLikePatch", text) == engine._looks_like_patch(text)


language = importlib.import_module("sutra_plugin.language")

PROSE = [
    "Note that this is due to the fact that it is cold.",
    "In order to make the change, you must first run the build.\nThe build is slow.",
    "Here is a block:\n```\nkeep   the   text\n```\n"
    "It is very important to note that this is fine.",
    "  leading and trailing spaces  ",
    "",
]


@pytest.mark.parametrize("text", PROSE)
def test_compress_text_agrees_with_python(text: str) -> None:
    assert _node("compressText", text) == language.compress_text(text)


@pytest.mark.parametrize("text", PROSE)
def test_compress_tool_description_agrees_with_python(text: str) -> None:
    assert _node("compressToolDescription", text) == language.compress_tool_description(text)


@pytest.mark.parametrize("line", ["This is very important.", "A simple line.", ""])
def test_compress_line_agrees_with_python(line: str) -> None:
    assert _node("compressLine", line) == language.compress_line(line)


# ---------------------------------------------------------------------------
# The host path: compress and retain without starting Python.
# ---------------------------------------------------------------------------

import dataclasses  # noqa: E402

store_module = importlib.import_module("sutra_plugin.store")
optimize = importlib.import_module("sutra_plugin.optimize")

LOG = "".join(
    f"2026-01-01T00:00:00Z worker {index % 7} line {index} some log text here\n"
    for index in range(700)
)


def _node_process(text: str, store: Path, *, max_bytes: int = 24_576,
                  head: int = 12_288, tail: int = 6_144, ttl: int = 0,
                  tool: str = "bash", session: str = "s1"):
    script = (
        "const b = require(process.argv[1]);"
        "const args = JSON.parse(Buffer.from(process.argv[2], 'base64').toString('utf8'));"
        "const text = Buffer.from(args.text, 'base64').toString('utf8');"
        "process.stdout.write(JSON.stringify(b.processResult(text, args.max, args.head,"
        " args.tail, args.store, args.ttl, args.tool, args.session)));"
    )
    payload = base64.b64encode(json.dumps({
        "text": base64.b64encode(text.encode()).decode(),
        "max": max_bytes, "head": head, "tail": tail,
        "store": str(store), "ttl": ttl, "tool": tool, "session": session,
    }).encode()).decode()
    out = subprocess.run(
        ["node", "-e", script, str(MODULE), payload],
        check=True, capture_output=True, text=True,
    )
    return json.loads(out.stdout)


def test_the_host_path_agrees_with_python_and_leaves_a_readable_entry(tmp_path):
    store = tmp_path / "store"
    cfg = dataclasses.replace(
        config.resolve(), mode="off", store_enabled=True, store_dir=str(store),
        store_ttl_hours=0,
    )
    outcome = core.process_text(LOG, cfg=cfg, tool_name="bash", session_id="s1")
    native = _node_process(LOG, store)

    assert native is not None, "the Node host path declined a payload Python compresses"
    assert native["text"] == outcome.output
    assert native["changed"] is True
    assert native["id"] == core._recovery_id(LOG)

    # The entry the Node side wrote must be the one Python reads back.
    reader = store_module.Store(store_module.StoreConfig.from_config(cfg), cfg)
    entry = reader.get(native["id"])
    assert entry is not None and entry.status == "ok"
    assert reader.read_bytes(entry.entry) == LOG.encode()


def test_the_host_path_does_not_rewrite_an_entry_that_is_already_there(tmp_path):
    store = tmp_path / "store"
    first = _node_process(LOG, store)
    data = (store / f"{first['id']}.txt")
    stamp = data.stat().st_mtime_ns

    second = _node_process(LOG, store, tool="dsh", session="s2")
    assert second["id"] == first["id"]
    assert data.stat().st_mtime_ns == stamp


def test_the_host_path_leaves_a_payload_it_cannot_store_alone(tmp_path):
    small = "a short payload that fits every budget"
    assert _node_process(small, tmp_path / "store") is None


PROSE = "Note that this is due to the fact that it is a very important thing. " * 400


def test_the_host_path_runs_the_search_layer_when_a_marker_is_present(tmp_path):
    """The wording pass runs after the plan, on the text the marker is added to."""
    store = tmp_path / "store"
    cfg = dataclasses.replace(
        config.resolve(), mode="balanced", store_enabled=True,
        store_dir=str(store), store_ttl_hours=0,
    )
    outcome = core.process_text(PROSE, cfg=cfg, tool_name="bash", session_id="s1")
    native = _node_process(PROSE, store)

    assert native is not None, "the Node host path declined prose Python compresses"
    assert native["text"] == outcome.output
    assert native["id"] == core._recovery_id(PROSE)


def test_the_host_path_declines_a_payload_python_answers_differently(tmp_path):
    """A CRLF payload is the formatting pass's work; Python keeps the seam."""
    store = tmp_path / "store"
    crlf = "".join(f"2026-01-01 worker {index} line {index}\r\n" for index in range(700))
    assert _node_process(crlf, store) is None
    assert not store.exists() or not any(store.glob("su_*.txt"))


def test_the_host_path_declines_a_payload_a_parser_claims(tmp_path):
    """The 26 CLI parsers carry per-document limits this path does not model."""
    store = tmp_path / "store"
    claimed = "".join(f'{{"level":"info","msg":"handled","id":{index}}}\n' for index in range(600))
    assert _node_process(claimed, store) is None


def _node_format(text: str) -> str:
    """The formatting passes the Node host runs, through the built binding."""
    script = (
        "const b = require(process.argv[1]);"
        "const t = Buffer.from(process.argv[2], 'base64').toString('utf8');"
        "process.stdout.write(JSON.stringify(b.formatPasses(t)));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(MODULE), base64.b64encode(text.encode()).decode()],
        check=True, capture_output=True, text=True,
    )
    return json.loads(out.stdout)


def _python_format(text: str) -> str:
    """The same passes, run by the strategies the search actually uses."""
    for strategy in optimize.default_strategies():
        text = strategy.apply(text)
    return text


FORMAT_CASES = [
    "a\r\nb\r\nline with trailing spaces   \nend",
    "a\rb\rstray carriage returns",
    "text\u00a0with\u2009unicode\u3000spaces\u200b",
    "one\n\n\n\n\nfive blanks",
    "```\nfenced   \n\n\n\nkept exactly\r\n```\noutside   \n",
    "~~~\ntilde fence\n\n\n\n\n\nkept\n~~~\n",
    "deep\n              indented beyond the cap\nshort",
    "[sutra: partial · 10 bytes elided (large output)]\nmarker line   \n\n\n\n",
    "mixed  \r\n\r\ntrails and breaks\u00a0\n\n\n\n\n",
    "no changes at all",
]


@pytest.mark.parametrize("text", FORMAT_CASES)
def test_format_passes_agrees_with_the_python_strategies(text: str) -> None:
    """The host's formatting copy must produce exactly what the desk produces."""
    assert _node_format(text) == _python_format(text)


def test_the_native_reply_is_byte_identical_to_the_engine_and_restores():
    """The host path must be the engine's answer, not a lookalike.

    A marker that names an id the store cannot resolve is worse than no
    rewrite at all, so this checks the bytes against `core.process_text` and
    then restores the elided range through `sutra restore`.
    """
    import os
    import subprocess
    import tempfile

    body = "".join(
        f"2026-12-06T10:{index // 60:02d}:{index % 60:02d} "
        f"{('INFO', 'DEBUG', 'WARN', 'ERROR')[index % 4]} worker[{index % 7}] "
        f"step {index} finished in {index % 13}ms path=/tmp/run/{index}/out\n"
        for index in range(700)
    )
    assert len(body.encode()) > 24_576

    store = Path(tempfile.mkdtemp())
    native = _node_process(body, store, ttl=168)
    assert native["changed"] is True

    # The engine hashes the payload, so the store location does not change its
    # answer; comparing here keeps the two answers independent of each other.
    expected = core.process_text(body, cfg=config.resolve(), tool_name="bash", session_id="s1")
    assert native["text"] == expected.output
    assert native["id"] == expected.id

    marker = [line for line in native["text"].splitlines() if line.startswith("[sutra:")][-1]
    window = _RANGE_RE.search(marker)
    assert window, marker
    restored = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "sutra-cli.py"),
         "restore", "--id", native["id"],
         "--mode", "bytes", "--start", window.group(1), "--end", window.group(2)],
        capture_output=True, text=True,
        env={**os.environ, "SUTRA_STORE_DIR": str(store),
             "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
    )
    assert restored.returncode == 0, restored.stderr
    envelope = json.loads(restored.stdout)
    # `sutra restore` answers with the host envelope, and the size of the
    # window is the store's business: what matters here is that the id the
    # marker quotes resolves and that the bytes it hands back are the
    # original's bytes at that offset.
    assert envelope["status"] == "ok"
    assert envelope["id"] == native["id"]
    assert envelope["original_bytes"] == len(body.encode())
    returned = envelope["content"]
    # The window the marker names must be the bytes it names, not a substring
    # that happens to appear elsewhere in the payload. `sutra restore` answers
    # at most `recovery_max_bytes` per call, so a wider request is read as its
    # prefix rather than silently truncated.
    start, end = int(window.group(1)), int(window.group(2))
    limit = config.resolve().recovery_max_bytes
    requested_end = min(end, start + limit)
    expected_slice = body.encode()[start:requested_end].decode()
    assert returned == expected_slice
    if end - start > limit:
        assert len(expected_slice.encode()) <= limit
