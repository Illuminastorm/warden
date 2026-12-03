"""A stdio MCP server that hands Warden's tools to an outside agent (Claude Code).

When ``[llm] backend = "claude-code"``, each wake starts ``claude -p`` with this server as
its only MCP server. The server knows nothing about Warden: it forwards every request over a
Unix socket the wake opened (``--socket``), and the wake's harness answers, refuses or
counts each call, as it does for any other backend. When the wake ends the socket goes away,
and every call after that fails.

Run as ``python -m warden.mcp --socket PATH``; Claude Code starts it, so nobody types this.

The MCP side is the tools part of the protocol, over newline-delimited JSON-RPC 2.0 on
stdin/stdout: ``initialize``, ``ping``, ``tools/list`` and ``tools/call``. The socket side is
one JSON line each way per connection::

    {"op": "list"}                                    -> {"tools": [{name, description, inputSchema}]}
    {"op": "call", "name": "...", "arguments": {...}} -> {"text": "...", "is_error": false}
"""

import argparse
import json
import socket
import sys
from collections.abc import Callable, Iterable
from typing import Any

PROTOCOL_VERSION = "2025-06-18"  # answered when the client doesn't say which it speaks
SERVER_INFO = {"name": "warden", "version": "1"}
SOCKET_TIMEOUT_S = 30.0
MAX_LINE = 1 << 20  # a socket answer longer than this is cut off and fails to parse

type ListTools = Callable[[], list[dict[str, Any]]]
type CallTool = Callable[[str, dict[str, Any]], tuple[str, bool]]


def serve(
    lines: Iterable[str], write: Callable[[str], None], tools: ListTools, call: CallTool
) -> None:
    """Answer each JSON-RPC message in ``lines`` until they run out (stdin closed)."""
    for line in lines:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            write(_error(None, -32700, "parse error"))
            continue
        answer = handle(message, tools, call)
        if answer is not None:
            write(answer)


def handle(message: Any, tools: ListTools, call: CallTool) -> str | None:
    """The answer to one JSON-RPC message, or None for a notification."""
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        return _error(
            message.get("id") if isinstance(message, dict) else None, -32600, "bad request"
        )
    mid = message.get("id")
    if mid is None:
        return None  # a notification (notifications/initialized, cancelled, ...): no answer
    method = message["method"]
    params = message.get("params")
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        version = params.get("protocolVersion")
        return _result(
            mid,
            {
                "protocolVersion": version if isinstance(version, str) else PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        try:
            return _result(mid, {"tools": tools()})
        except (OSError, ValueError, KeyError) as e:
            return _error(mid, -32603, f"warden isn't answering: {e}")
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str):
            return _error(mid, -32602, "tools/call needs a tool name")
        if not isinstance(arguments, dict):
            text, is_error = "refused: the arguments must be a JSON object", True
        else:
            try:
                text, is_error = call(name, arguments)
            except (OSError, ValueError, KeyError):
                text, is_error = "refused: Warden ended this check; stop here", True
        return _result(mid, {"content": [{"type": "text", "text": text}], "isError": is_error})
    return _error(mid, -32601, f"method not found: {method[:60]}")


def _result(mid: Any, result: dict[str, Any]) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}, ensure_ascii=False)


def _error(mid: Any, code: int, text: str) -> str:
    return json.dumps(
        {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}, ensure_ascii=False
    )


# --- the socket side ---------------------------------------------------------------------------


def ask(path: str, request: dict[str, Any], timeout: float = SOCKET_TIMEOUT_S) -> dict[str, Any]:
    """Send one request to the wake's socket and read its one-line answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(json.dumps(request).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n") and len(data) < MAX_LINE:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    answer = json.loads(data)
    if not isinstance(answer, dict):
        raise ValueError("the socket's answer isn't a JSON object")
    return answer


def socket_tools(path: str) -> tuple[ListTools, CallTool]:
    def tools() -> list[dict[str, Any]]:
        listed = ask(path, {"op": "list"})["tools"]
        if not isinstance(listed, list):
            raise ValueError("the tool list isn't a list")
        return listed

    def call(name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        answer = ask(path, {"op": "call", "name": name, "arguments": arguments})
        return str(answer["text"]), bool(answer.get("is_error"))

    return tools, call


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m warden.mcp", description=__doc__)
    parser.add_argument("--socket", required=True, help="the wake's Unix socket")
    args = parser.parse_args(argv)
    tools, call = socket_tools(args.socket)

    def write(text: str) -> None:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    serve(sys.stdin, write, tools, call)
    return 0


if __name__ == "__main__":
    sys.exit(main())
