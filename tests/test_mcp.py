"""The stdio MCP server that hands Warden's tools to Claude Code: the protocol it speaks,
and the socket it forwards every call to. The end-to-end path (``claude -p`` starting it) is
in ``test_claude_code.py``."""

import json
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from warden.mcp import PROTOCOL_VERSION, ask, handle, serve, socket_tools

LISTED = [{"name": "list_apps", "description": "The apps.", "inputSchema": {"type": "object"}}]


def run(*messages: object, call=None, tools=None) -> list[dict]:
    out: list[str] = []
    lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    serve(
        lines,
        out.append,
        tools or (lambda: LISTED),
        call or (lambda name, args: (f"ran {name} {json.dumps(args)}", False)),
    )
    return [json.loads(line) for line in out]


def rpc(mid: int, method: str, **params: object) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}


def test_the_handshake_and_the_tool_list() -> None:
    init, ping, listed = run(
        rpc(1, "initialize", protocolVersion="2025-11-25", capabilities={}),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},  # a notification: no answer
        rpc(2, "ping"),
        rpc(3, "tools/list"),
    )
    assert init["id"] == 1
    assert init["result"]["protocolVersion"] == "2025-11-25"  # what the client speaks
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert init["result"]["serverInfo"]["name"] == "warden"
    assert ping == {"jsonrpc": "2.0", "id": 2, "result": {}}
    assert listed["result"] == {"tools": LISTED}


def test_initialize_without_a_version_gets_ours() -> None:
    [init] = run(rpc(1, "initialize"))
    assert init["result"]["protocolVersion"] == PROTOCOL_VERSION


def test_a_tool_call_is_forwarded_and_its_answer_wrapped() -> None:
    seen: list[tuple[str, dict]] = []

    def call(name: str, args: dict) -> tuple[str, bool]:
        seen.append((name, args))
        return "refused: no tool calls left in this wake", True

    [answer] = run(rpc(7, "tools/call", name="inspect_app", arguments={"app_id": "x"}), call=call)
    assert seen == [("inspect_app", {"app_id": "x"})]
    assert answer["id"] == 7
    assert answer["result"] == {
        "content": [{"type": "text", "text": "refused: no tool calls left in this wake"}],
        "isError": True,
    }


def test_a_call_without_arguments_sends_an_empty_object() -> None:
    [answer] = run(rpc(1, "tools/call", name="list_apps"))
    assert answer["result"]["content"][0]["text"] == "ran list_apps {}"


def test_arguments_that_are_not_an_object_never_reach_warden() -> None:
    def call(name: str, args: dict) -> tuple[str, bool]:
        raise AssertionError("forwarded")

    [answer] = run(rpc(1, "tools/call", name="notify", arguments=["x"]), call=call)
    assert answer["result"]["isError"] is True
    assert "JSON object" in answer["result"]["content"][0]["text"]


def test_a_wake_that_ended_fails_the_call_plainly() -> None:
    def gone(name: str, args: dict) -> tuple[str, bool]:
        raise FileNotFoundError("tools.sock")

    [answer] = run(rpc(1, "tools/call", name="list_apps", arguments={}), call=gone)
    assert answer["result"]["isError"] is True
    assert "ended this check" in answer["result"]["content"][0]["text"]

    def unlisted() -> list[dict]:
        raise ConnectionRefusedError("tools.sock")

    [answer] = run(rpc(2, "tools/list"), tools=unlisted)
    assert answer["error"]["code"] == -32603


def test_bad_messages_get_json_rpc_errors() -> None:
    parse, bad, nameless, unknown = run(
        "{not json",
        "",  # a blank line is skipped
        json.dumps(["a", "list"]),
        rpc(3, "tools/call", arguments={}),
        rpc(4, "resources/list"),
    )
    assert parse["error"]["code"] == -32700 and parse["id"] is None
    assert bad["error"]["code"] == -32600
    assert nameless["error"]["code"] == -32602
    assert unknown["error"]["code"] == -32601 and unknown["id"] == 4


def test_handle_answers_nothing_to_a_notification() -> None:
    no_call = lambda name, args: ("", False)  # noqa: E731
    assert handle({"jsonrpc": "2.0", "method": "notifications/cancelled"}, list, no_call) is None


# --- the socket side -----------------------------------------------------------------------


@pytest.fixture
def wake_socket() -> Iterator[tuple[Path, list[dict]]]:
    """A stand-in for the wake's socket: answers list and call, and keeps what it was asked."""
    directory = Path(tempfile.mkdtemp(prefix="wmcp-"))
    path = directory / "tools.sock"
    asked: list[dict] = []
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen()

    def answer() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                request = json.loads(conn.makefile().readline())
                asked.append(request)
                if request["op"] == "list":
                    reply: dict = {"tools": LISTED}
                else:
                    reply = {
                        "text": f"recorded: {request['arguments']['verdict']}",
                        "is_error": False,
                    }
                conn.sendall(json.dumps(reply).encode() + b"\n")

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    yield path, asked
    server.close()
    path.unlink(missing_ok=True)
    directory.rmdir()


def test_the_socket_answers_list_and_call(wake_socket) -> None:
    path, asked = wake_socket
    tools, call = socket_tools(str(path))
    assert tools() == LISTED
    args = {"app_id": "x", "verdict": "off", "reason": "a game"}
    assert call("remember_verdict", args) == ("recorded: off", False)
    assert asked == [
        {"op": "list"},
        {"op": "call", "name": "remember_verdict", "arguments": args},
    ]


def test_a_missing_socket_is_an_os_error(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        ask(str(tmp_path / "gone.sock"), {"op": "list"})
