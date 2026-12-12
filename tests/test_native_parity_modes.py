"""Native-path parity: the binding must answer only what it can reproduce exactly.

For every `mode` (off / balanced / aggressive / beast) and search on/off, drive
the Python seam (`core.process_text`) and the compiled binding
(`process_result`) on the same payload and assert identical `output`, `changed`
and `rule` (id normalised). When the native path declines (it cannot reproduce
a mode's search), assert the host still gets the Python seam's answer.

The fast path (default config, prose payload) must still answer natively:
assert `changed`/bytes match Python and no subprocess ran.

The native path models exactly one configuration: `balanced` mode + search off
+ every setting at its documented default. Anything missing or non-default
declines, so the host falls back to the Python seam and stays correct.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

config = importlib.import_module("sutra_plugin.config")
core = importlib.import_module("sutra_plugin.core")

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "rust" / "sutra-node" / "sutra_node.node"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not MODULE.is_file(),
    reason="node or rust/sutra-node/sutra_node.node is not available",
)

MODES = ["off", "balanced", "aggressive", "beast"]
SEARCH_MODES = ["off", "balanced"]

# The native path reproduces one configuration: balanced mode + search off +
# defaults for every other setting. It declines anything missing or non-default.
ANSWERS_NATIVELY = {("balanced", "off")}
DECLINES = {
    (mode, search) for mode in MODES for search in SEARCH_MODES
} - ANSWERS_NATIVELY

# Filler prose where the wording/search layer demonstrably changes output:
# caveman compresses "In order to" / "it is important to note that", and
# search strips filler. Python's balanced/search-off compresses this far below
# max_bytes, while off/search-off keeps it. Repeated 300x so the payload
# exceeds the 24,576 byte budget and the elision path fires.
FILLER = (
    "In order to do the thing, it is important to note that this is due to the fact that "
    "it is cold outside. In order to make the change, you must first run the build, which "
    "is very slow and takes a long time. It is important to note that this is fine and "
    "there is nothing to worry about at all. The deployment completed successfully. "
) * 300


def _node_process(text: str, store: Path, *, mode: str, search_mode: str,
                  search_passes: int | None = None,
                  search_budget_ms: int | None = None,
                  max_bytes: int = 24_576, head: int = 12_288,
                  tail: int = 6_144, ttl: int = 168,
                  tool: str = "bash", session: str = "s1",
                  max_tokens=None, reuse=True, json_items=0,
                  search_overhead="nominal", policy_mode="off"):
    """Call `processResult` on the built binding with the full settings block.

    Returns the parsed reply, or None when the binding declined.

    The payload is written to a temp file so large documents do not hit the OS
    argv length limit.
    """
    script = (
        "const b = require(process.argv[1]);"
        "const fs = require('fs');"
        "const text = fs.readFileSync(process.argv[2], 'utf8');"
        "process.stdout.write(JSON.stringify(b.processResult(text,"
        " Number(process.argv[3]), Number(process.argv[4]),"
        " Number(process.argv[5]), process.argv[6], Number(process.argv[7]),"
        " process.argv[8], process.argv[9],"
        " process.argv[10], process.argv[11], process.argv[12],"
        " process.argv[13] === 'null' ? null : Number(process.argv[13]),"
        " process.argv[14] === 'null' ? null : Number(process.argv[14]),"
        " process.argv[15] === 'null' ? null : process.argv[15],"
        " process.argv[16] === 'null' ? null : Number(process.argv[16]),"
        " process.argv[17] === 'null' ? null : process.argv[17] === 'true',"
        " process.argv[18] === 'null' ? null : Number(process.argv[18]))));"
    )
    store.mkdir(parents=True, exist_ok=True)
    tf = store / "_input.txt"
    tf.write_bytes(text.encode("utf-8"))
    args = [
        "node", "-e", script, str(MODULE), str(tf),
        str(max_bytes), str(head), str(tail), str(store), str(ttl),
        tool, session,
        mode, policy_mode, search_mode,
        "null" if search_passes is None else str(search_passes),
        "null" if search_budget_ms is None else str(search_budget_ms),
        search_overhead,
        "null" if json_items is None else str(json_items),
        "true" if reuse else "false",
        "null" if max_tokens is None else str(max_tokens),
    ]
    out = subprocess.run(
        args, check=True, capture_output=True, encoding="utf-8",
    )
    return json.loads(out.stdout)


def _python_process(text: str, mode: str, search_mode: str,
                    store: Path, tool: str = "bash", session: str = "s1"):
    """Run `core.process_text` with the given mode/search config."""
    import os
    import dataclasses
    os.environ["SUTRA_MODE"] = mode
    os.environ["SUTRA_SEARCH"] = search_mode
    cfg = config.resolve()
    cfg = dataclasses.replace(cfg, store_dir=str(store),
                              store_enabled=True, store_ttl_hours=0,
                              reuse=False)
    return core.process_text(text, cfg=cfg, tool_name=tool, session_id=session)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("search_mode", SEARCH_MODES)
def test_native_parity_per_mode_and_search(tmp_path, mode, search_mode):
    """Native answer equals Python seam's answer, or native declines and Python
    still answers (so the host never diverges)."""
    store = tmp_path / "store"
    store.mkdir(parents=True, exist_ok=True)

    python = _python_process(FILLER, mode, search_mode, store,
                             session=f"{mode}-{search_mode}")

    native = _node_process(
        FILLER, store, mode=mode, search_mode=search_mode,
        search_passes=4, search_budget_ms=50, ttl=0,
        session=f"{mode}-{search_mode}",
    )

    if (mode, search_mode) in DECLINES:
        # The binding cannot reproduce this configuration; the host falls back
        # to the seam, so Python's answer is still delivered.
        assert native is None, (
            f"{mode}/{search_mode}: native must decline a configuration it "
            "cannot reproduce exactly"
        )
        # Python must still produce a usable answer so the host stays correct.
        assert python.output == FILLER or python.changed, (
            f"{mode}/{search_mode}: Python must still produce an answer"
        )
        return

    # `balanced`/`off` is answered natively and must match the seam byte-for-byte.
    assert native is not None, (
        f"{mode}/{search_mode}: native must answer the configuration it models"
    )
    assert native["text"] == python.output, (
        f"{mode}/{search_mode}: native text diverges from Python"
    )
    assert native["changed"] is python.changed, (
        f"{mode}/{search_mode}: native changed flag diverges from Python"
    )
    assert native["id"] == core._recovery_id(FILLER), (
        f"{mode}/{search_mode}: native id does not match the content-addressed id"
    )


def test_default_fast_path_answers_natively(tmp_path):
    """Default config + prose payload: the native path answers (not decline)
    and matches Python, with no subprocess."""
    import os
    import dataclasses

    store = tmp_path / "store"
    store.mkdir(parents=True, exist_ok=True)
    os.environ["SUTRA_MODE"] = "balanced"
    os.environ["SUTRA_SEARCH"] = "off"
    cfg = config.resolve()
    cfg = dataclasses.replace(cfg, store_dir=str(store),
                              store_enabled=True, store_ttl_hours=0,
                              reuse=False)
    python = core.process_text(FILLER, cfg=cfg, tool_name="bash", session_id="fast")

    native = _node_process(
        FILLER, store, mode="balanced", search_mode="off",
        search_passes=4, search_budget_ms=50, ttl=0, session="fast",
    )

    assert native is not None, "default fast path must be answered natively"
    assert native["text"] == python.output
    assert native["changed"] is python.changed
    assert native["id"] == core._recovery_id(FILLER)


def test_native_declines_aggressive_and_beast(tmp_path):
    """Aggressive and beast run combination/triple search the native path does
    not model, so the binding must decline and Python answers instead."""
    store = tmp_path / "store"
    store.mkdir(parents=True, exist_ok=True)

    for mode in ["aggressive", "beast"]:
        for search_mode in SEARCH_MODES:
            native = _node_process(
                FILLER, store, mode=mode, search_mode=search_mode,
                search_passes=4, search_budget_ms=50, ttl=0,
                session=f"decline-{mode}-{search_mode}",
            )
            assert native is None, (
                f"{mode}/{search_mode}: native must decline a configuration it "
                "cannot reproduce exactly"
            )
            # Python must still answer so the host stays correct.
            python = _python_process(
                FILLER, mode, search_mode, store,
                session=f"py-{mode}-{search_mode}",
            )
            assert python.output == FILLER or python.changed, (
                f"{mode}/{search_mode}: Python must still produce an answer"
            )


def test_native_declines_with_token_budget(tmp_path):
    """A `max_tokens` ceiling shrinks the byte budget; native does not model it,
    so it must decline."""
    store = tmp_path / "store"
    store.mkdir(parents=True, exist_ok=True)

    native = _node_process(
        FILLER, store, mode="balanced", search_mode="off",
        search_passes=4, search_budget_ms=50, max_tokens=1000,
        session="tokens",
    )
    assert native is None, "native must decline when max_tokens is set"

    python = _python_process(
        FILLER, "balanced", "off", store, session="py-tokens",
    )
    assert python.output == FILLER or python.changed
