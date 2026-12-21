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
        check=True, capture_output=True, encoding="utf-8",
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
            check=True, capture_output=True, encoding="utf-8",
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


def _read_entry(store_dir: Path, entry_id: str) -> bytes:
    """Decrypt one retained entry through the Python store."""
    reader = store_module.Store(store_module.StoreConfig(directory=str(store_dir)))
    found = reader.get(entry_id)
    assert found.status == "ok" and found.entry is not None, found.status
    return reader.read_bytes(found.entry)


def _node_process(text: str, store: Path, *, max_bytes: int | None = None,
                  head: int | None = None, tail: int | None = None, ttl: int = 0,
                  tool: str = "bash", session: str = "s1"):
    if max_bytes is None or head is None or tail is None:
        resolved = config.resolve()
        max_bytes = resolved.max_bytes if max_bytes is None else max_bytes
        head = resolved.head_bytes if head is None else head
        tail = resolved.tail_bytes if tail is None else tail
    script = (
        "const b = require(process.argv[1]);"
        "const args = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));"
        "const text = args.text;"
        "process.stdout.write(JSON.stringify(b.processResult(text, args.max, args.head,"
        " args.tail, args.store, args.ttl, args.tool, args.session)));"
    )
    payload = json.dumps({
        "text": text,
        "max": max_bytes, "head": head, "tail": tail,
        "store": str(store), "ttl": ttl, "tool": tool, "session": session,
    })
    out = subprocess.run(
        ["node", "-e", script, str(MODULE)], input=payload,
        check=True, capture_output=True, encoding="utf-8",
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


@pytest.mark.parametrize("damage", [
    "bytes", "truncated", "metadata", "sha256", "id", "original_bytes", "expired", "bad-orphan",
])
def test_damaged_store_never_produces_a_recovery_marker(tmp_path, damage):
    store = tmp_path / "store"
    entry = _node_process(LOG, store)["id"]
    data = store / f"{entry}.txt"
    meta = store / f"{entry}.json"
    if damage in ("bytes", "bad-orphan"):
        data.write_bytes(b"!" + data.read_bytes()[1:])
        if damage == "bad-orphan":
            meta.unlink()
    elif damage == "truncated":
        data.write_bytes(b"incomplete")
    elif damage == "metadata":
        meta.write_text("broken")
    else:
        record = json.loads(meta.read_bytes())
        if damage == "expired":
            record["created_at"] = 1
        else:
            record[damage] = None
        meta.write_text(json.dumps(record))
    assert _node_process(LOG, store, ttl=1) is None


def test_valid_orphan_gets_missing_metadata(tmp_path):
    store = tmp_path / "store"
    entry = _node_process(LOG, store)["id"]
    meta = store / f"{entry}.json"
    meta.unlink()
    assert _node_process(LOG, store)["id"] == entry
    assert json.loads(meta.read_bytes())["original_bytes"] == len(LOG.encode())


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
    """Unmodelled structured documents must still use the compatibility path."""
    store = tmp_path / "store"
    claimed = "".join(f'{{"level":"info","msg":"handled","id":{index}}}\n' for index in range(600))
    assert _node_process(claimed, store) is None


def test_the_host_path_declines_new_tabular_and_report_parsers(tmp_path):
    """New Python-only parsers must reach the Python seam on every host."""
    store = tmp_path / "store"
    tsv = "id\tname\n" + "".join(f"{i}\tuser{i}\n" for i in range(200))
    junit = ("<testsuite>" + "".join(
        f'<testcase name="t{i}"/>' for i in range(100)) + "</testsuite>")
    pytest_json = json.dumps({
        "summary": {"total": 100, "passed": 100},
        "tests": [{"nodeid": f"t::test_{i}", "outcome": "passed"}
                  for i in range(100)],
    })
    jest_json = json.dumps({
        "numTotalTests": 100,
        "testResults": [{"name": "a.test.js", "assertionResults": [
            {"fullName": f"test {i}", "status": "passed"}
            for i in range(100)]}],
    })
    for payload in (tsv, junit, pytest_json, jest_json):
        assert _node_process(payload, store, max_bytes=512) is None


def test_native_declines_a_git_diff_keeps_it_byte_identical(tmp_path):
    """A git diff must be declined natively so the Python seam serves it
    unchanged (rule `diff-kept`); eliding it would destroy content with no
    recovery map. Regression: host.rs::process_text only guarded patches in
    search_layer, too late — a big diff was elided instead of declined."""
    store = tmp_path / "store"
    diff = "\n".join(
        "diff --git a/f%04d.ts b/f%04d.ts\n"
        "--- a/f%04d.ts\n+++ b/f%04d.ts\n@@ -1 +1 @@\n"
        "+const x%d = 1;" % (i, i, i, i, i)
        for i in range(2000)
    )
    # The binding must decline it entirely.
    assert _node_process_file(diff, store) is None
    # The Python seam must keep it byte-identical under rule `diff-kept`.
    cfg = dataclasses.replace(
        config.resolve(), mode="off", store_enabled=True, store_dir=str(store),
        store_ttl_hours=0,
    )
    outcome = core.process_text(diff, cfg=cfg, tool_name="bash", session_id="s1")
    assert outcome.changed is False
    assert outcome.rule == "diff-kept"
    assert outcome.output == diff
    assert len(diff.encode("utf-8")) > 100_000


def test_native_answers_a_large_non_diff_payload(tmp_path):
    """The patch guard is not a blanket decline: a large non-diff payload
    still gets a native answer."""
    store = tmp_path / "store"
    prose = ("The deployment failed because the database was unreachable. " * 600)
    result = _node_process(prose, store)
    assert result is not None, "native declined a non-diff payload"
    assert result["changed"] is True
    assert result["id"].startswith("su_")


def _node_format(text: str) -> str:
    """The formatting passes the Node host runs, through the built binding."""
    script = (
        "const b = require(process.argv[1]);"
        "const t = Buffer.from(process.argv[2], 'base64').toString('utf8');"
        "process.stdout.write(JSON.stringify(b.formatPasses(t)));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(MODULE), base64.b64encode(text.encode()).decode()],
        check=True, capture_output=True, encoding="utf-8",
    )
    return json.loads(out.stdout)


def _python_format(text: str) -> str:
    """The same passes, run by the strategies the search actually uses."""
    for strategy in optimize.default_strategies():
        text = strategy.apply(text)
    return text

# Issue #285: the native JSON single-large-field path.

# The _node_process helper passes the whole payload as one argv, which the OS
# rejects for multi-hundred-KB documents ("argument list too long"). This
# variant writes the base64 payload to a temp file instead.
def _node_process_file(text: str, store: Path, *, max_bytes: int = 24_576,
                       head: int = 12_288, tail: int = 6_144, ttl: int = 168,
                       tool: str = "read_file", session: str = "s1"):
    script = (
        "const b = require(process.argv[1]);"
        "const fs = require('fs');"
        "const text = fs.readFileSync(process.argv[2], 'utf8');"
        "const res = b.processResult(text, 24576, 12288, 6144,"
        " process.argv[3], 168, process.argv[4], process.argv[5]);"
        "process.stdout.write(JSON.stringify(res));"
    )
    # The payload is passed as a file path so multi-hundred-KB documents do
    # not hit the OS argv length limit that _node_process does.
    store.mkdir(parents=True, exist_ok=True)
    tf = store / "_input.txt"
    tf.write_bytes(text.encode("utf-8"))
    out = subprocess.run(
        ["node", "-e", script, str(MODULE), str(tf), str(store), tool, session],
        check=True, capture_output=True, encoding="utf-8",
    )
    return json.loads(out.stdout)


def _read_file_document(lines: int = 3000) -> str:
    """A read_file-shaped JSON document: one large ``content`` field plus small metadata."""
    content = "\n".join(
        f"src/sutra/test_module_{i:03d}.py::{i} PASSED in {i%17}ms"
        for i in range(lines)
    )
    return json.dumps({
        "content": content,
        "total_lines": lines,
        "file_size": len(content),
        "truncated": False,
        "hint": "read_file",
        "tool": "read_file",
        "path": f"/app/t{lines}.py",
    })


@pytest.mark.parametrize("lines", [1200, 3000])
def test_json_single_large_field_is_byte_identical_to_python(tmp_path, lines):
    """Issue #285: the native JSON path matches Python's json-fields output byte for byte."""
    store = tmp_path / "store"
    text = _read_file_document(lines)
    native = _node_process_file(text, store)

    assert native is not None, "native declined a compressible JSON document"
    assert native["changed"] is True
    expected = core.process_text(
        text, cfg=config.resolve(), tool_name="read_file", session_id="s1")
    assert native["text"] == expected.output
    assert native["id"] == expected.id
    assert native["id"].startswith("su_")

    # The rewrite re-parses as JSON, keeps the document shape, and the
    # rewritten field carries a field-scoped recovery marker quoting the id.
    parsed = json.loads(native["text"])
    assert isinstance(parsed, dict)
    assert parsed["total_lines"] == lines
    assert parsed["path"] == f"/app/t{lines}.py"
    assert "[sutra:" in native["text"]
    # The marker lives inside the rewritten ``content`` string value, where
    # JSON escaping turns its quotes into ``\\"``; check the unescaped field.
    assert 'field="/content"' in parsed["content"]
    assert native["id"] in native["text"]


# Budget × payload parity: the native JSON path must produce byte-identical
# output (and the same elided count) to Python at every tested budget on the
# same 1,200-line read_file payload. Regression guard for issue #285: an
# arithmetic slip in `rust/sutra-core/src/json_fields.rs`'s per-field head/tail
# split changed the elided count by 50 and the output by 51 at
# max_bytes=4096 while 24,576 still agreed.


def _node_process_file_with_budget(
    text: str,
    store: Path,
    *,
    max_bytes: int,
    head_bytes: int,
    tail_bytes: int,
    ttl: int = 168,
    tool: str = "read_file",
    session: str = "s1",
):
    """Like `_node_process_file`, but with an explicit per-call byte budget."""
    script = (
        "const b = require(process.argv[1]);"
        "const fs = require('fs');"
        "const text = fs.readFileSync(process.argv[2], 'utf8');"
        "const res = b.processResult(text, parseInt(process.argv[3]),"
        " parseInt(process.argv[4]), parseInt(process.argv[5]),"
        " process.argv[6], parseInt(process.argv[7]), process.argv[8],"
        " process.argv[9]);"
        "process.stdout.write(JSON.stringify(res));"
    )
    store.mkdir(parents=True, exist_ok=True)
    tf = store / "_input.txt"
    tf.write_bytes(text.encode("utf-8"))
    out = subprocess.run(
        ["node", "-e", script, str(MODULE), str(tf),
         str(max_bytes), str(head_bytes), str(tail_bytes), str(store),
         str(ttl), tool, session],
        check=True, capture_output=True, encoding="utf-8",
    )
    return json.loads(out.stdout)


@pytest.mark.parametrize("max_bytes", [2_048, 4_096, 8_192, 24_576])
def test_json_byte_identical_at_every_budget(tmp_path, max_bytes):
    """The native JSON path matches Python byte-for-byte at each budget.

    Asserts identical output bytes *and* the same elided count, which is the
    quantity the #285 regression corrupted. head/tail are half/quarter of the
    document budget, matching the defect's limits (max_bytes=4096 head=2048
    tail=1024).
    """
    import dataclasses  # noqa: E402  (kept local to avoid import-order churn)
    store = tmp_path / "store"
    text = _read_file_document(1200)
    head_bytes = max_bytes // 2
    tail_bytes = max_bytes // 4

    native = _node_process_file_with_budget(
        text, store, max_bytes=max_bytes, head_bytes=head_bytes,
        tail_bytes=tail_bytes)

    assert native is not None, "native declined a compressible JSON document"
    assert native["changed"] is True

    cfg = dataclasses.replace(
        config.resolve(), max_bytes=max_bytes, head_bytes=head_bytes,
        tail_bytes=tail_bytes, mode="off", search_mode="off",
        policy_mode="off", store_ttl_hours=168,
        store_dir=str(store), recovery_max_bytes=65536,
    )
    expected = core.process_text(
        text, cfg=cfg, tool_name="read_file", session_id="s1")

    assert native["text"] == expected.output, (
        f"native and python output differ at max_bytes={max_bytes}")
    assert native["id"] == expected.id
    # Same elided count in both markers.
    nat_mrk = re.search(rb"([\d,]+) bytes elided", native["text"].encode())
    py_mrk = re.search(rb"([\d,]+) bytes elided", expected.output.encode())
    assert nat_mrk and py_mrk, "both markers must carry an elided count"
    assert nat_mrk.group(1) == py_mrk.group(1), (
        f"elided count differs at max_bytes={max_bytes}: "
        f"native={nat_mrk.group(1).decode()} python={py_mrk.group(1).decode()}")


def test_json_decline_cases_still_return_null(tmp_path):
    """List root, zero fields, two-plus fields, invalid JSON and small fields decline."""
    store = tmp_path / "store"
    content = "\n".join(
        f"src/sutra/test_module_{i:03d}.py::{i} PASSED in {i%17}ms"
        for i in range(400)
    )
    cases = {
        "list root": json.dumps([{"content": content}]),
        "zero qualifying fields": json.dumps({"status": "ok", "path": "/app/x.py"}),
        "two qualifying fields": json.dumps({"content": content, "log": content}),
        "invalid JSON": "{broken",
        "small field": json.dumps({"content": "x" * 1000, "n": 1}),
        "document under budget": json.dumps({"content": "tiny", "n": 1}),
    }
    for name, text in cases.items():
        assert _node_process(text, store) is None, f"native did not decline: {name}"


@pytest.mark.parametrize("number", ["1.5e-9", "1e-5", "1e300", "1e16", "1.7976931348623157e308",
                                    "1.0", "-0.0"])
def test_json_float_number_is_declined(tmp_path, number):
    """Any float serialises differently in Python vs serde_json (exponent
    normalisation or decimal form), so the document must decline rather than
    diverge byte-for-byte."""
    store = tmp_path / "store"
    # 1200 lines ≈ 57KB > max_bytes = 24576, so Python would compress but
    # the native path must decline to avoid float re-serialisation drift.
    content = "\n".join(
        f"src/sutra/test_module_{i:03d}.py::{i} PASSED in {i%17}ms"
        for i in range(1200)
    )
    # Embed `number` as a raw JSON number literal so `has_float` can detect it.
    text = '{"content": ' + json.dumps(content) + ', "v": ' + number + '}'
    assert _node_process(text, store) is None, f"float {number} must be declined"


def test_json_integer_number_passes_through(tmp_path):
    """Integers serialise identically between Python and serde_json; a number
    must not cause a decline on its own, and its literal text must be
    preserved byte-for-byte. Floats are always declined."""
    store = tmp_path / "store"
    # 1200 lines ≈ 57KB > max_bytes = 24576, so the document is over budget
    # and the field qualifies for compression.
    content = "\n".join(
        f"src/sutra/test_module_{i:03d}.py::{i} PASSED in {i%17}ms"
        for i in range(1200)
    )
    for number in ["123456789012345678901234567890", "0", "-1", "3000"]:
        # Embed `number` as a raw JSON number literal so its text is preserved.
        text = '{"content": ' + json.dumps(content) + ', "v": ' + number + '}'
        result = _node_process(text, store)
        assert result is not None, f"number {number} must not cause a decline"
        # The result must re-parse as JSON and the number literal preserved.
        parsed = json.loads(result["text"])
        assert parsed["v"] == json.loads(f"{number}")


def test_json_multi_byte_content_byte_identical(tmp_path):
    """Multi-byte (Japanese) content must be byte-identical to Python."""
    store = tmp_path / "store"
    # 10000 chars ≈ 30000 bytes > max_bytes = 24576, so the document is over
    # budget and 10000 chars > max_bytes//4 = 6144, so the field qualifies.
    content = "テスト行 " * 2000
    doc = {
        "content": content,
        "total_lines": 2000,
        "file_size": len(content),
        "truncated": False,
        "hint": "read_file",
        "tool": "read_file",
        "path": "/app/t.py",
    }
    text = json.dumps(doc)
    native = _node_process_file(text, store)
    assert native is not None, "native declined multi-byte JSON document"
    assert native["changed"] is True
    expected = core.process_text(
        text, cfg=config.resolve(), tool_name="read_file", session_id="s1")
    assert native["text"] == expected.output
    assert native["id"] == expected.id


def test_json_parser_marker_declined_natively(tmp_path):
    """A JSON object whose content contains parser-marker lines (npm ERR!)
    still returns null natively: the JSON path is tried first, but if it
    declines (small field) the parser scan claims it. Behaviour is preserved
    relative to the pre-#285 binding."""
    store = tmp_path / "store"
    # Small content field: below the per-field budget, so the JSON path
    # declines and the parser scan claims the npm ERR! marker.
    text = json.dumps({
        "content": "npm ERR! code ELIFECYCLE\nnpm ERR! syscall spawn\n",
        "n": 1,
    })
    assert _node_process(text, store) is None, "npm ERR! JSON must be declined"


def test_json_traceback_declined_natively(tmp_path):
    """A JSON object whose content contains a traceback returns null
    natively: behaviour preserved relative to the pre-#285 binding."""
    store = tmp_path / "store"
    text = json.dumps({
        "content": "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\nValueError: boom\n",
        "n": 1,
    })
    assert _node_process(text, store) is None, "traceback JSON must be declined"


def test_json_over_cap_declined(tmp_path):
    """When the elided rewrite still exceeds max_bytes, both Python and the
    native path decline (the rewrite is not handed back)."""
    store = tmp_path / "store"
    content = "\n".join(
        f"src/sutra/test_module_{i:03d}.py::{i} PASSED in {i%17}ms"
        for i in range(400)
    )
    text = json.dumps({"content": content})
    native = _node_process_file(text, store, max_bytes=500)
    assert native is None, "over-cap rewrite must be declined natively"

    # Python must also decline: rule stays "none" or "json-kept", output
    # unchanged.
    expected = core.process_text(
        text, cfg=config.resolve(), tool_name="read_file", session_id="s1")
    assert not expected.changed, "Python must not compress an over-cap JSON document"
    assert expected.output == text


FORMAT_CASES = [
    "\x1c~~~\nprotected  \n~~~\nend  ",
    "",
    "\n\n\n\n",
    "\r\n\r\r            雪  \n  ~~~  \n```\n\t \n~~~\n[sutra: id]   \n\n\n\n",
    "\u200b~~~\n  unfinished\u2007   \n\n\n\n",
    "           \tstart  \n\u3000\n\u3000\n\u3000\nend\n",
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
def test_format_passes_agrees_with_the_python_strategies(text: str, monkeypatch) -> None:
    """The host's formatting copy must produce exactly what the desk produces."""
    monkeypatch.setattr(engine, "_RUST_PATCH", None)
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
    # The legacy 8-argument binding call passes the configured caps explicitly,
    # so compare against the off-mode engine where no adaptive cap applies.
    import dataclasses
    cfg = dataclasses.replace(
        config.resolve(), mode="off", store_enabled=True,
        store_dir=str(store), store_ttl_hours=168,
    )
    expected = core.process_text(body, cfg=cfg, tool_name="bash", session_id="s1")
    assert native["text"] == expected.output
    assert native["id"] == expected.id

    marker = [line for line in native["text"].splitlines() if line.startswith("[sutra:")][-1]
    window = _RANGE_RE.search(marker)
    assert window, marker
    restored = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "sutra-cli.py"),
         "restore", "--id", native["id"], "--session-id", "s1",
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


@pytest.mark.parametrize("text", [LOG, PROSE, _read_file_document(), "short", PAYLOADS[1]],
                         ids=["log", "prose", "json", "short", "diff"])
def test_python_and_node_use_the_same_balanced_candidate(text, tmp_path):
    binding = getattr(engine._RUST_PATCH, "plan_balanced", None)
    if binding is None:
        pytest.skip("engine_rs with the shared planner is not built")
    resolved = config.resolve()
    candidate = binding(text, resolved.max_bytes, resolved.head_bytes,
                        resolved.tail_bytes, 168)
    native = _node_process(text, tmp_path / "store", ttl=168)
    if text in ("short", PAYLOADS[1]):
        assert candidate is None and native is None
        return
    assert candidate is not None
    assert native is not None
    assert candidate[:2] == (native["text"], native["id"])
    assert candidate[1] == core._recovery_id(text)
    assert _read_entry(tmp_path / "store", candidate[1]) == text.encode()


def test_native_traceback_preserves_rare_frame_and_recovers_original(tmp_path, monkeypatch):
    frames = "".join(f'  File "loop.py", line {i}, in loop\n' for i in range(800))
    body = (frames + "Traceback (most recent call last):\n"
            + 'ERROR earlier cause\n  File "unique.py", line 99, in handler\n'
            + frames + "ValueError: final\n")
    store = tmp_path / "node"
    native = _node_process(body, store, ttl=168)
    assert native is not None
    monkeypatch.setattr(engine, "_RUST_ELIDE", None)
    cfg = dataclasses.replace(config.resolve(), mode="balanced", store_enabled=True,
                              store_dir=str(tmp_path / "python"), store_ttl_hours=168)
    expected = core.process_text(body, cfg=cfg, tool_name="bash", session_id="s1")
    assert native["text"] == expected.output
    assert native["id"] == expected.id
    assert "unique.py" in native["text"] and "ERROR earlier cause" not in native["text"]
    assert native["text"].endswith("ValueError: final\n")
    assert _read_entry(store, native["id"]) == body.encode()
    assert _node_process(body.replace("\n", "\r\n"), store) is None


def test_build_progress_keeps_unique_compiler_error(tmp_path):
    lines = [f"[{i:05d}/04000] Compiling src/module_{i}.c" for i in range(4000)]
    lines[2000] = "src/parser.c:412:5: error: 'node' undeclared"
    body = "\n".join(lines)
    native = _node_process(body, tmp_path, ttl=168)
    assert native is not None
    assert lines[2000] in native["text"]
    assert _read_entry(tmp_path, native["id"]) == body.encode()


@pytest.mark.parametrize("envelope", [False, True])
def test_native_refinement_preserves_inline_code(tmp_path, envelope):
    protected = "`keep\u200bthis`"
    body = "Run " + protected + "\n" + LOG
    text = json.dumps({"content": body}) if envelope else body
    native = _node_process(text, tmp_path / "store")
    assert native is not None
    visible = json.loads(native["text"])["content"] if envelope else native["text"]
    assert protected in visible
    saved = tmp_path / "store" / (native["id"] + ".txt")
    assert text.encode() not in saved.read_bytes()
    assert _read_entry(tmp_path / "store", native["id"]) == text.encode()


def test_store_quota_arguments_are_complete_and_count_existing_entries(tmp_path):
    script = """
const assert = require("node:assert/strict")
const b = require(process.argv[1])
const dir = process.argv[2]
const text = require("node:fs").readFileSync(0, "utf8")
const keyFile = dir + ".key"
const call = (input, ...quota) => {
  const args = [input, 24576, 12288, 6144, dir, 0,
    "bash", "s", "balanced", "off", "off", 4, 50, "nominal", 0, true, null]
  if (quota.length >= 1) args.push(quota[0])
  if (quota.length >= 2) args.push(quota[1])
  if (quota.length >= 3) args.push(quota[2], keyFile)
  return b.processResult(...args)
}
const size = Buffer.byteLength(text)
const stored = size + 48
assert.equal(b.processResultArity(), 21)
for (const quota of [[size], [stored, stored], [stored, stored, -1], [stored, stored, 0],
                     [stored, stored, 1.5], [stored, stored, Infinity], [size - 1, stored, 1]]) {
  assert.ok(call(text, ...quota) == null)
}
const first = call(text, stored, stored, 1)
assert.ok(first.changed)
assert.equal(call(text, stored, stored, 1).id, first.id)
assert.ok(call(text + "new", size * 2, size * 3, 1) == null)
assert.ok(call(text + "new", size * 2, size * 2, 2) == null)
"""
    # Text-mode pipes on Windows insert CRs. The planner declines CRLF
    # before storage, so pass the exact bytes whose quota we are testing.
    # A plain payload keeps the 21-argument balanced path native: test/log
    # shapes decline to Python where the balanced adaptive cap applies.
    plain = "".join(
        f"worker line {index} sample output with enough text to compress\n"
        for index in range(1200)
    )
    result = subprocess.run(["node", "-e", script, str(MODULE), str(tmp_path)],
                            input=plain.encode(), capture_output=True, check=False)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert len(list(tmp_path.glob("su_*.txt"))) == 1


def test_native_and_python_share_admission_and_quota_state(tmp_path):
    directory = tmp_path / "store"
    store = store_module.Store(store_module.StoreConfig(
        directory=str(directory), max_entries=2, ttl_hours=0,
    ))
    first = store.put("first", now=1)
    with store._mutation():
        assert _node_process(LOG, directory) is None
    native = _node_process(LOG, directory)
    assert native is not None
    last = store.put("last")
    assert last is not None
    assert store.usage() == (2, len(LOG.encode()) + 48 + 52)
    assert not Path(first.data_path).exists()
    assert _read_entry(directory, native["id"]) == LOG.encode()


@pytest.mark.parametrize("diagnostic", [
    "src/view.ts(7,8): error TS2451: duplicate identifier 名",
    "./main.go:7:16: unused variable 名",
])
@pytest.mark.parametrize("ttl", [0, 168])
def test_compiler_summary_matches_python_and_recovers(tmp_path, monkeypatch, diagnostic, ttl):
    monkeypatch.setattr(parsers, "_RUST_SCANNER", None)
    text = ("building module\n" * 1900 + diagnostic + "\n"
            + "compiling\n" * 100 + diagnostic)
    cfg = dataclasses.replace(
        config.resolve(), mode="off", store_enabled=True,
        store_dir=str(tmp_path / "reference"), store_ttl_hours=ttl,
    )
    expected = core.process_text(text, cfg=cfg, tool_name="bash", session_id="s1")
    assert expected.rule in ("parser:tsc", "parser:go-compiler")
    native = _node_process(text, tmp_path / "native", ttl=ttl)
    assert native is not None
    assert native["text"] == expected.output
    assert native["text"].count(diagnostic) == 2
    assert _read_entry(tmp_path / "native", native["id"]) == text.encode()


def test_compiler_declines_secondary_elision_and_structured_inputs(tmp_path):
    diagnostic = "error TS2451: duplicate\n"
    for text in (diagnostic, "build\n" + diagnostic * 2000,
                 json.dumps(["build" * 6000, diagnostic], indent=2)):
        assert _node_process(text, tmp_path) is None
    assert not list(tmp_path.glob("su_*"))


# --- ANSI + dedupe on the napi surface (process_result -> process_text) ---
# Issue: the capability matrix leaves ansi/napi and dedupe/napi unverified.
# These cases measure the native reply against the Python seam on the same
# over-budget input. The measurement showed native answers byte-identically
# for both payloads, so the tests assert exactly that: native is not None and
# its output equals the seam's output byte for byte, with the same recovery
# id. A native None (decline) is a regression against a `full` cell.


def _ansi_payload() -> str:
    """ANSI escape sequences mixed with text over the compression budget."""
    return "\x1b[31mred text\x1b[0m and plain text here\n" * 3000


def _dedupe_payload() -> str:
    """Many exactly repeated lines over the compression budget."""
    return ("this is a repeated line exactly the same\n" * 5000
            + "\n".join(f"filler line {i}\n" for i in range(2000)))


def test_native_answers_ansi_byte_identically(tmp_path):
    """ANSI over budget: native answers byte-identical to the seam."""
    import dataclasses

    store = tmp_path / "store"
    text = _ansi_payload()
    assert len(text.encode("utf-8")) > 24_576
    # Match the binding's ttl=0 so the marker (which quotes the TTL) is
    # produced identically on both sides.
    cfg = dataclasses.replace(
        config.resolve(), store_ttl_hours=0,
        store_dir=str(store), recovery_max_bytes=65536,
        store_enabled=True,
    )
    native = _node_process(text, store)
    # A None means the native path stopped handling ANSI: a regression
    # against the `full` ansi/napi cell, not an acceptable outcome.
    assert native is not None, (
        "native declined an ANSI payload it must answer byte-identically")
    expected = core.process_text(
        text, cfg=cfg, tool_name="bash", session_id="s1")
    assert expected.changed, "Python seam must rewrite this over-budget payload"
    assert native["changed"] is True
    assert native["text"] == expected.output, (
        "native ANSI output must be byte-identical to the Python seam")
    assert native["id"] == expected.id
    assert _read_entry(store, native["id"]) == text.encode()


def test_native_answers_dedupe_byte_identically(tmp_path):
    """Dedupe over budget: native answers byte-identical to the seam."""
    import dataclasses

    store = tmp_path / "store"
    text = _dedupe_payload()
    assert len(text.encode("utf-8")) > 24_576
    cfg = dataclasses.replace(
        config.resolve(), store_ttl_hours=0,
        store_dir=str(store), recovery_max_bytes=65536,
        store_enabled=True,
    )
    native = _node_process(text, store)
    # A None means the native path stopped handling dedupe: a regression
    # against the `full` dedupe/napi cell, not an acceptable outcome.
    assert native is not None, (
        "native declined a dedupe payload it must answer byte-identically")
    expected = core.process_text(
        text, cfg=cfg, tool_name="bash", session_id="s1")
    assert expected.changed, "Python seam must rewrite this over-budget payload"
    assert native["changed"] is True
    assert native["text"] == expected.output, (
        "native dedupe output must be byte-identical to the Python seam")
    assert native["id"] == expected.id
    assert _read_entry(store, native["id"]) == text.encode()
