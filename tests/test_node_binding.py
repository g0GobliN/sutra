"""The Node binding must agree with the Python core on the same text.

Skipped when Node or the built module is absent, so a plain checkout and an
installed wheel keep running; ``scripts/build_node_binding.sh`` builds it.
"""

from __future__ import annotations

import base64
import importlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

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
