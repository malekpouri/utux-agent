"""The minimal MCP client of ADR-0013, a `ToolProvider` (ADR-0020).

It runs one server over stdio as a child process and speaks newline-delimited
JSON-RPC 2.0: the session opening (`initialize`, then the `initialized`
notification), `tools/list` and `tools/call`, and nothing else. A request the
server sends to the client is answered "method not found", except `ping`.

Before the server is started, its approval is checked (`utux.tools.approval`)
and the executable is hashed again; an unapproved server is never started.
When the session opens, the version the server reports must be the one its
manifest pins. The child gets an empty environment, apart from the
credentials its manifest names that are set. Tool output is data: text
only, refused whole when over the size limit. Every call writes one
`tool_call` event with the hashes of its arguments and result.
"""

import contextlib
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import IO, Self

from pydantic import ValidationError

from utux import __version__
from utux.errors import (
    ToolCallError,
    ToolNotAllowedError,
    ToolNotApprovedError,
    ToolOutputTooLargeError,
    ToolUnavailableError,
)
from utux.events.log import EventLog
from utux.interfaces.tool_provider import JsonValue, ToolResult, ToolSpec
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.tools.approval import ServerBinding, check_approval
from utux.tools.manifest import ServerManifest
from utux.workspace.hashing import hash_bytes, hash_file
from utux.workspace.layout import EVENT_LOG_FILE

PROTOCOL_VERSION = "2025-06-18"
"""The MCP protocol version the client asks for."""

SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2025-06-18", "2025-03-26", "2024-11-05"})
"""The versions whose `tools/list` and `tools/call` the client understands; a
server that answers with any other is unavailable."""

DEFAULT_TIMEOUT_SECONDS = 90.0
"""The longest wait for one answer. BioMCP gives its article search 60
seconds (its README), so the client waits longer than that."""

MAX_OUTPUT_CHARS = 1_000_000
"""The largest tool result passed on, in characters."""

MAX_LINE_BYTES = 8 * 1024 * 1024
"""The largest message the client reads from a server."""

MAX_TOOL_PAGES = 20
ACTOR = "system:utux"

_EOF = object()


class McpToolProvider:
    """One MCP server over stdio, started on first use. Thread-safe: calls are serialised."""

    def __init__(
        self,
        manifest: ServerManifest,
        binding: ServerBinding,
        *,
        project: Path,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_output_chars: int = MAX_OUTPUT_CHARS,
    ) -> None:
        if manifest.name != binding.server:
            raise ValueError("the binding is not the manifest's server")
        self._manifest = manifest
        self._binding = binding
        self._project = project
        self._log = EventLog(project / EVENT_LOG_FILE)
        self._timeout = timeout_seconds
        self._max_output = max_output_chars
        self._lock = threading.RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._messages: queue.Queue[object] = queue.Queue()
        self._workdir: Path | None = None
        self._unavailable: str | None = None
        self._closed = False
        self._next_id = 0
        self._server_version: str | None = None
        self._pending: tuple[str, float] = ("", 0.0)
        self.initialize_result: dict[str, object] = {}

    @property
    def name(self) -> str:
        """The server's name, from its manifest."""
        return self._manifest.name

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # The session ------------------------------------------------------------------

    def _fail(self, reason: str) -> ToolUnavailableError:
        """Mark the provider unavailable for good, stop the server, and return the error."""
        self._unavailable = f"{self.name}: {reason}; it is unavailable for this run"
        self._stop()
        return ToolUnavailableError(self._unavailable)

    def _start(self) -> None:
        if self._closed:
            raise ToolUnavailableError(f"{self.name}: the provider is closed")
        if self._unavailable is not None:
            raise ToolUnavailableError(self._unavailable)
        if self._process is not None:
            return
        check_approval(self._project, self._binding)
        executable = Path(self._binding.binary_path)
        if not executable.is_file() or hash_file(executable) != self._binding.binary_hash:
            raise ToolNotApprovedError(
                f"{self.name}: the executable changed since it was resolved; it is not started"
            )
        environment = {
            name: os.environ[name] for name in self._manifest.credentials if os.environ.get(name)
        }
        self._workdir = Path(tempfile.mkdtemp(prefix=f"utux-mcp-{self.name}-"))
        try:
            self._process = subprocess.Popen(
                [str(executable), *self._manifest.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=environment,
                cwd=self._workdir,
                start_new_session=True,
            )
        except OSError as error:
            raise self._fail(f"it could not be started ({error.strerror})") from None
        assert self._process.stdout is not None
        threading.Thread(target=self._read, args=(self._process.stdout,), daemon=True).start()
        self._open_session()

    def _read(self, stream: IO[bytes]) -> None:
        while True:
            line = stream.readline(MAX_LINE_BYTES + 1)
            if not line:
                self._messages.put(_EOF)
                return
            if len(line) > MAX_LINE_BYTES:
                self._messages.put(ValueError("a message over the size limit"))
                return
            try:
                self._messages.put(json.loads(line))
            except ValueError:
                self._messages.put(ValueError("a line that is not JSON"))
                return

    def _send(self, message: Mapping[str, object]) -> None:
        assert self._process is not None
        assert self._process.stdin is not None
        try:
            self._process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self._process.stdin.flush()
        except OSError:
            raise self._fail("it closed its input") from None

    def _request(self, method: str, params: Mapping[str, object]) -> dict[str, object]:
        """Send a request and return the server's whole answer to it."""
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params)})
        deadline = time.monotonic() + self._timeout
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise queue.Empty
                message = self._messages.get(timeout=remaining)
            except queue.Empty:
                raise self._fail(
                    f"it did not answer {method} within {self._timeout} seconds"
                ) from None
            if message is _EOF:
                raise self._fail(f"it exited before answering {method}")
            if isinstance(message, ValueError):
                raise self._fail(f"it broke the protocol: {message}")
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise self._fail("it broke the protocol: a message that is not JSON-RPC 2.0")
            if "method" in message:
                if "id" in message:
                    self._answer_server(message)
                continue  # a notification
            if message.get("id") == request_id and ("result" in message or "error" in message):
                return message

    def _answer_server(self, message: Mapping[str, object]) -> None:
        if message.get("method") == "ping":
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": {}})
        else:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "method not found"},
                }
            )

    def _open_session(self) -> None:
        answer = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "utux", "version": __version__},
            },
        )
        result = answer.get("result")
        if not isinstance(result, dict):
            raise self._fail("it refused to open a session")
        protocol = result.get("protocolVersion")
        if protocol not in SUPPORTED_PROTOCOL_VERSIONS:
            raise self._fail(f"it speaks MCP {protocol}, which the client does not support")
        info = result.get("serverInfo")
        reported = info.get("version") if isinstance(info, dict) else None
        if reported != self._manifest.version:
            raise self._fail(
                f"it reports version {reported}, but its manifest pins {self._manifest.version}"
            )
        self._server_version = str(reported)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.initialize_result = result

    def _stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            try:
                if process.stdin is not None:
                    process.stdin.close()
                process.terminate()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()
        if self._workdir is not None:
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None

    def close(self) -> None:
        """Stop the server; later calls raise `ToolUnavailableError`."""
        with self._lock:
            self._closed = True
            self._stop()

    # The tools ----------------------------------------------------------------------

    def _tools_result(self) -> dict[str, object]:
        """Every page of `tools/list`, merged into one result."""
        tools: list[object] = []
        cursor: object = None
        for _ in range(MAX_TOOL_PAGES):
            answer = self._request("tools/list", {} if cursor is None else {"cursor": cursor})
            result = answer.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise self._fail("it did not list its tools")
            tools += result["tools"]
            cursor = result.get("nextCursor")
            if cursor is None:
                return {"tools": tools}
        raise self._fail(f"it listed its tools over more than {MAX_TOOL_PAGES} pages")

    def list_tools(self) -> tuple[ToolSpec, ...]:
        """The server's tools that the manifest allows, in the server's order."""
        with self._lock:
            self._start()
            specs = []
            listed = self._tools_result()["tools"]
            assert isinstance(listed, list)
            for tool in listed:
                if not isinstance(tool, dict) or tool.get("name") not in self._manifest.tools:
                    continue
                try:
                    specs.append(
                        ToolSpec(
                            name=tool["name"],
                            description=tool.get("description"),
                            input_schema=tool.get("inputSchema") or {},
                        )
                    )
                except ValidationError:
                    raise self._fail(f"it described the tool {tool['name']} badly") from None
            return tuple(specs)

    def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        """Call one allowed tool; see `ToolProvider.call`."""
        with self._lock:
            answer = self._call(tool, arguments)
            return self._result(tool, arguments, answer)

    def raw_call(self, tool: str, arguments: Mapping[str, JsonValue]) -> dict[str, object]:
        """The server's whole answer to a call, for `utux mcp record`; logged as `call` is."""
        with self._lock:
            answer = self._call(tool, arguments)
            # Recorded as it came; the event says what was wrong with it.
            with contextlib.suppress(ToolCallError, ToolUnavailableError):
                self._result(tool, arguments, answer)
            return answer

    def raw_session(self) -> tuple[dict[str, object], dict[str, object]]:
        """The `initialize` result and all of `tools/list`, for `utux mcp record`."""
        with self._lock:
            self._start()
            return self.initialize_result, self._tools_result()

    def _call(self, tool: str, arguments: Mapping[str, JsonValue]) -> dict[str, object]:
        canonical = json.dumps(dict(arguments), sort_keys=True, separators=(",", ":"))
        self._pending = (hash_bytes(canonical.encode("utf-8")), time.monotonic())
        if tool not in self._manifest.tools:
            self._event(tool, EventStatus.REFUSED, "tool_not_allowed")
            raise ToolNotAllowedError(
                f"{self.name}: {tool} is not a tool its manifest allows; nothing was sent"
            )
        try:
            self._start()
            return self._request("tools/call", {"name": tool, "arguments": dict(arguments)})
        except ToolNotApprovedError:
            self._event(tool, EventStatus.REFUSED, "tool_not_approved")
            raise
        except ToolUnavailableError:
            self._event(tool, EventStatus.ERROR, "tool_unavailable")
            raise

    def _result(
        self, tool: str, arguments: Mapping[str, JsonValue], answer: Mapping[str, object]
    ) -> ToolResult:
        error = answer.get("error")
        if error is not None:
            self._event(tool, EventStatus.ERROR, "tool_call_failed")
            message = error.get("message") if isinstance(error, dict) else None
            raise ToolCallError(f"{self.name}: the server refused {tool}: {str(message)[:200]}")
        result = answer.get("result")
        content = result.get("content") if isinstance(result, dict) else None
        if not isinstance(content, list) or not all(
            isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
            for item in content
        ):
            self._event(tool, EventStatus.ERROR, "tool_call_failed")
            raise ToolCallError(f"{self.name}: {tool} answered with content other than text")
        assert isinstance(result, dict)
        text = "\n".join(str(item["text"]) for item in content)
        if len(text) > self._max_output:
            self._event(tool, EventStatus.ERROR, "output_too_large")
            raise ToolOutputTooLargeError(
                f"{self.name}: {tool} answered {len(text)} characters, over the limit of "
                f"{self._max_output}; nothing of it is passed on"
            )
        is_error = result.get("isError") is True
        self._event(
            tool,
            EventStatus.ERROR if is_error else EventStatus.OK,
            "tool_error" if is_error else None,
            output_hash=hash_bytes(text.encode("utf-8")),
        )
        return ToolResult(text=text, is_error=is_error)

    def _event(
        self,
        tool: str,
        status: EventStatus,
        reason: str | None,
        *,
        output_hash: str | None = None,
    ) -> None:
        input_hash, started = self._pending
        self._log.append(
            NewEvent(
                actor=ACTOR,
                type=EventType.TOOL_CALL,
                status=status,
                status_reason=reason,
                tool_version=self._server_version,
                input_hash=input_hash,
                output_hash=output_hash,
                duration_ms=max(0, round((time.monotonic() - started) * 1000)),
                data={"server": self.name, "tool": tool},
            )
        )
