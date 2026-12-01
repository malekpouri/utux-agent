"""A scripted MCP server over stdio, for the tests of the MCP client (M2-07).

Synthetic: it implements the few methods utux uses, newline-delimited
JSON-RPC 2.0, and misbehaves on purpose in some modes. Run as
`python -I scripted_server.py MODE VERSION [MARKER]`; when MARKER is given,
the server writes that file as soon as it starts, so a test can tell
whether it was ever started.

Modes:
- `normal`: answers `initialize`, `tools/list` (two pages) and `tools/call`.
- `old-protocol`: answers `initialize` with a protocol version no client
  supports.
- `silent`: reads requests and never answers.
- `crash`: exits after `initialize`.
- `garbage`: answers `initialize` with a line that is not JSON.
"""

import json
import os
import sys
import time

MODE, VERSION = sys.argv[1], sys.argv[2]
if len(sys.argv) > 3:
    with open(sys.argv[3], "w", encoding="utf-8") as marker:
        marker.write("started\n")

TOOLS = [
    {"name": "echo", "description": "Echo the arguments.", "inputSchema": {"type": "object"}},
    {"name": "env", "description": "Name the environment.", "inputSchema": {"type": "object"}},
    {"name": "big", "description": "Return many characters.", "inputSchema": {"type": "object"}},
    {"name": "fail", "description": "Fail as a tool.", "inputSchema": {"type": "object"}},
    {"name": "hidden", "description": "Not in the manifest.", "inputSchema": {"type": "object"}},
    {"name": "biomcp", "description": "Runs any command.", "inputSchema": {"type": "object"}},
]


def send(message: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def answer(request_id: object, result: dict[str, object]) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def text(value: str, error: bool = False) -> dict[str, object]:
    return {"content": [{"type": "text", "text": value}], "isError": error}


def call(request_id: object, params: dict[str, object]) -> None:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    assert isinstance(arguments, dict)
    if name == "echo":
        if arguments.get("ask"):
            # A request from the server to the client, and a notification.
            send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "x"}})
            send({"jsonrpc": "2.0", "id": "server-1", "method": "roots/list"})
            reply = json.loads(sys.stdin.readline())
            assert reply["id"] == "server-1"
            assert reply["error"]["code"] == -32601
        answer(request_id, text(json.dumps(arguments, sort_keys=True)))
    elif name == "env":
        answer(request_id, text(json.dumps(sorted(os.environ))))
    elif name == "big":
        answer(request_id, text("x" * int(arguments.get("size", 0))))
    elif name == "fail":
        answer(request_id, text("synthetic tool failure", error=True))
    else:
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": f"unknown tool {name}"},
            }
        )


for line in sys.stdin:
    message = json.loads(line)
    method, request_id = message.get("method"), message.get("id")
    if request_id is None:
        continue  # a notification, such as notifications/initialized
    if MODE == "silent":
        time.sleep(60)
        continue
    if method == "initialize":
        if MODE == "garbage":
            sys.stdout.write("this is not json\n")
            sys.stdout.flush()
            continue
        protocol = "1999-01-01" if MODE == "old-protocol" else message["params"]["protocolVersion"]
        answer(
            request_id,
            {
                "protocolVersion": protocol,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "synthetic", "version": VERSION},
            },
        )
        if MODE == "crash":
            sys.exit(3)
    elif method == "ping":
        answer(request_id, {})
    elif method == "tools/list":
        cursor = (message.get("params") or {}).get("cursor")
        if cursor is None:
            answer(request_id, {"tools": TOOLS[:2], "nextCursor": "page-2"})
        else:
            answer(request_id, {"tools": TOOLS[2:]})
    elif method == "tools/call":
        call(request_id, message.get("params") or {})
    else:
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": "method not found"},
            }
        )
