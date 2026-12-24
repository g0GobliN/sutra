"""The MCP adapter: the shared tool contract over the real stdio protocol.

Every test spawns ``scripts/sutra-mcp-server.py`` as a subprocess and speaks
newline-delimited JSON-RPC 2.0 through its actual stdin/stdout — the same
transport a real MCP client uses. No SDK, no mocking.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "scripts" / "sutra-mcp-server.py"


class McpSession:
    def __init__(self, env=None):
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            bufsize=1, cwd=str(ROOT), env=env)

    def send(self, payload: dict) -> None:
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def receive(self) -> dict:
        line = self.proc.stdout.readline()
        assert line, "server closed stdout unexpectedly"
        return json.loads(line)

    def request(self, method: str, params=None, request_id=None) -> dict:
        self.send({"jsonrpc": "2.0", "id": request_id if request_id is not None else method,
                   "method": method, "params": params or {}})
        while True:
            response = self.receive()
            if response.get("id") == (request_id if request_id is not None else method):
                return response

    def call_tool(self, name: str, arguments: dict, request_id="call") -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments},
                            request_id=request_id)

    def close(self) -> int:
        self.proc.stdin.close()
        rest = self.proc.stderr.read()
        assert not rest, f"unexpected stderr: {rest[:400]}"
        return self.proc.wait(timeout=30)


def tool_text(response: dict) -> dict:
    assert "result" in response, response
    content = response["result"]["content"]
    assert content[0]["type"] == "text"
    return json.loads(content[0]["text"])


PAYLOAD = "\n".join(
    ["mcp fixture line %d with stable padding" % i for i in range(1000)]
    [:500] + ["CLUE: mcp-equivalence-token-9Z"]
    + ["mcp fixture line %d with stable padding" % i for i in range(500, 1000)]) + "\n"


def test_initialize_lists_tools():
    session = McpSession()
    try:
        init = session.request("initialize", request_id=1)
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["serverInfo"]["name"] == "sutra"
        assert init["result"]["serverInfo"]["version"]
        tools = session.request("tools/list", request_id=2)["result"]["tools"]
        names = [tool["name"] for tool in tools]
        assert names == ["sutra_compress", "sutra_restore", "sutra_policy"]
        assert "output" in tools[0]["inputSchema"]["required"]
        assert tools[1]["inputSchema"]["required"] == ["id"]
        assert tools[2]["inputSchema"]["additionalProperties"] is False
    finally:
        assert session.close() == 0


def test_compress_then_restore_recovers_the_buried_clue():
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        compressed = tool_text(session.call_tool("sutra_compress", {"output": PAYLOAD}))
        assert compressed["changed"] is True
        assert compressed["marker"] is True
        assert compressed["id"]
        assert "mcp-equivalence-token-9Z" not in compressed["output"]

        restored = tool_text(session.call_tool(
            "sutra_restore",
            {"id": compressed["id"], "mode": "search",
             "query": "mcp-equivalence-token-9Z", "context": 1}))
        assert restored["status"] == "ok"
        assert "mcp-equivalence-token-9Z" in restored["content"]
        # An explicit recovery status is a successful execution, not isError.
        assert session.call_tool(
            "sutra_restore", {"id": compressed["id"]},
            request_id="r2")["result"]["isError"] is False
    finally:
        assert session.close() == 0


def test_case_insensitive_restore_keeps_a_match_inside_a_clipped_line():
    """The MCP surface must not announce a hit and then clip it away when the
    query needs a case-insensitive match on expanding Unicode lowercase."""
    line = "İ" * 3000 + "x" * 4000 + "NEEDLE-AT-END" + "y" * 15000
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        compressed = tool_text(session.call_tool("sutra_compress", {"output": line}))
        assert compressed["id"]
        restored = tool_text(session.call_tool(
            "sutra_restore",
            {"id": compressed["id"], "mode": "search", "query": "NEEDLE-AT-END",
             "case_sensitive": False, "max_bytes": 8192},
            request_id="casefold"))
        assert restored["status"] == "ok"
        assert "NEEDLE-AT-END" in restored["content"]
    finally:
        assert session.close() == 0


def test_byte_restore_preserves_a_literal_replacement_character_at_the_range_end():
    """The MCP surface must return a valid U+FFFD at the end of a range; the old
    rstrip deleted it and reported the range complete."""
    payload = "a" * 30000 + "\ufffd" + "z"
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        compressed = tool_text(session.call_tool("sutra_compress", {"output": payload}))
        assert compressed["id"]
        restored = tool_text(session.call_tool(
            "sutra_restore",
            {"id": compressed["id"], "mode": "bytes", "start": 30000, "end": 30003},
            request_id="replacement"))
        assert restored["status"] == "ok"
        assert restored["content"] == "\ufffd"
        assert restored["returned_bytes"] == 3
        assert restored["complete"] is True
    finally:
        assert session.close() == 0


def test_bad_requests_are_isError_not_protocol_errors():
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        response = session.call_tool("sutra_compress", {"output": 42}, request_id="bad")
        assert response["result"]["isError"] is True
        assert "error" in tool_text(response)
        missing = session.call_tool("sutra_restore", {}, request_id="missing")
        assert missing["result"]["isError"] is True
        assert tool_text(missing)["status"] == "error"
    finally:
        assert session.close() == 0


def test_unknown_tool_and_method_are_protocol_errors():
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        unknown_tool = session.call_tool("nope", {}, request_id="u1")
        assert unknown_tool["error"]["code"] == -32602
        unknown_method = session.request("resources/list", request_id="u2")
        assert unknown_method["error"]["code"] == -32601
    finally:
        assert session.close() == 0


def test_parse_error_and_notifications():
    session = McpSession()
    try:
        session.proc.stdin.write("this is not json\n")
        session.proc.stdin.flush()
        response = session.receive()
        assert response["error"]["code"] == -32700
        session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})  # no response
        session.send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                      "params": {"requestId": "x"}})
        pong = session.request("ping", request_id="p1")
        assert pong["result"] == {}
    finally:
        assert session.close() == 0


def test_eof_shuts_down_cleanly_after_work():
    session = McpSession()
    session.request("initialize", request_id=1)
    tool_text(session.call_tool("sutra_compress", {"output": "small"}))
    assert session.close() == 0


def test_malformed_params_and_arguments_do_not_kill_the_server():
    """Regression: a truthy non-dict `params` or `arguments` used to raise
    AttributeError inside the request loop and terminate the process — one bad
    message from a client lost the whole server. Now: -32602, server lives."""
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        bad_params = session.request(
            "tools/call", ["not", "a", "dict"], request_id="bp")
        assert bad_params["error"]["code"] == -32602
        bad_args = session.request(
            "tools/call", {"name": "sutra_compress", "arguments": ["x"]},
            request_id="ba")
        assert bad_args["error"]["code"] == -32602
        # The server must still serve after both.
        pong = session.request("ping", request_id="after")
        assert pong["result"] == {}
        compressed = tool_text(session.call_tool("sutra_compress", {"output": "fine"}))
        assert compressed["changed"] is False
    finally:
        assert session.close() == 0


def test_stdout_carries_only_protocol_lines():
    """The protocol stream is sacred: a compression that stores an entry, a
    failed restore, and a malformed request must not leak anything but
    JSON-RPC responses onto stdout (diagnostics belong on stderr)."""
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        big = "\n".join(f"purity line {i}" for i in range(2000)) + "\n"
        tool_text(session.call_tool("sutra_compress", {"output": big}))
        missing = tool_text(session.call_tool("sutra_restore",
                                              {"id": "su_" + "ff" * 16}))
        assert missing["status"] == "not_found"
        session.proc.stdin.write("{{broken\n")
        session.proc.stdin.flush()
        session.receive()  # parse error response
    finally:
        assert session.close() == 0  # also asserts stderr stayed empty


def test_partial_line_at_eof_is_handled_not_lost():
    """A client killed mid-write leaves a final line without a newline; the
    server must process it (or reject it) and still exit cleanly."""
    proc = subprocess.Popen(
        [sys.executable, str(SERVER)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(ROOT))
    try:
        proc.stdin.write('{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}')
        # no trailing newline; communicate() closes stdin (EOF) itself
        out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, err
        response = json.loads(out.strip().splitlines()[-1])
        assert response["id"] == 1 and response["result"] == {}
        assert not err
    finally:
        if proc.poll() is None:
            proc.kill()


def test_invalid_utf8_is_one_parse_error_and_the_server_survives():
    """The text wrapper used to decode ahead and raise before the first valid
    request was handled. One bad line must not kill the stdio server."""
    initialize = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    invalid = b'{"jsonrpc":"2.0","id":2,"method":"ping","x":"\xff"}'
    ping = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"})
    result = subprocess.run(
        [sys.executable, str(SERVER)],
        input=(initialize.encode() + b"\n" + invalid + b"\n" + ping.encode() + b"\n"),
        capture_output=True, timeout=60, cwd=str(ROOT))
    assert result.returncode == 0, result.stderr
    assert not result.stderr, result.stderr[:400]
    responses = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines()]
    assert responses[0]["id"] == 1
    assert responses[1]["error"]["code"] == -32700
    assert responses[2]["id"] == 3 and responses[2]["result"] == {}


@pytest.mark.parametrize("output", [
    "small\ud800 output",
    "head\ud800" + "x" * 30_000,
])
def test_compress_preserves_text_that_is_not_utf8_encodable(output):
    session = McpSession()
    try:
        session.request("initialize", request_id=1)
        compressed = tool_text(session.call_tool("sutra_compress", {"output": output}))
        assert compressed["changed"] is False
        assert compressed["output"] == output
        assert compressed["id"] is None
    finally:
        assert session.close() == 0
