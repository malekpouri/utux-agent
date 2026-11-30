"""`utux mcp`: approve a domain pack's MCP server, and record its answers (M2-07).

The commands are thin over `utux.tools`. `approve` shows a server's
manifest and executable and records the approval only on yes; `record`
runs an approved server and writes its raw answers outside any git work
tree, for the maintainer. Neither starts an unapproved server.
"""

import getpass
import json
from pathlib import Path
from typing import Annotated

import typer

from utux.core.services import packs_directory
from utux.errors import ContractValidationError, ToolNotAllowedError, UtuxError
from utux.evalkit.public import ensure_outside_git
from utux.interfaces.tool_provider import JsonValue
from utux.tools.approval import record_approval
from utux.tools.mcp import McpToolProvider
from utux.tools.servers import server_binding
from utux.workspace.atomic import atomic_write_text
from utux.workspace.validation import require_valid

mcp_app = typer.Typer(help="MCP servers of the project's domain pack: approve and record.")

Directory = Annotated[Path, typer.Argument(help="The project directory.")]
Server = Annotated[str, typer.Argument(help="The server, as the domain pack names it.")]


def _fail(error: UtuxError) -> typer.Exit:
    if isinstance(error, ContractValidationError):
        for problem in error.problems:
            typer.echo(
                f"error: {error.source}: {problem.field}: {problem.reason} ({problem.code})",
                err=True,
            )
    else:
        typer.echo(f"error: {error}", err=True)
    return typer.Exit(code=1)


@mcp_app.callback()
def mcp_root() -> None:
    """MCP servers of the project's domain pack: approve and record."""


@mcp_app.command("approve")
def approve(
    directory: Directory,
    server: Server,
    by: Annotated[
        str | None,
        typer.Option("--by", help="Your id, recorded as human:<id>. Default: your login name."),
    ] = None,
) -> None:
    """Show a server's manifest and executable, and record your approval on yes.

    The approval binds the manifest's hash, the version it pins and the
    executable's hash; any change voids it. Nothing is started.
    """
    try:
        require_valid(directory, "mcp approve")
        manifest, binding = server_binding(directory, server, packs_directory())
    except UtuxError as error:
        raise _fail(error) from error
    lines = [
        f"Server {manifest.name}, version {manifest.version} (pinned)",
        f"  command:     {binding.binary_path} {' '.join(manifest.args)}",
        f"  executable:  {binding.binary_hash}",
        f"  manifest:    {binding.manifest_hash}",
        f"  tools:       {', '.join(manifest.tools)} (only these are called)",
        "  credentials: "
        + (", ".join(manifest.credentials) or "none")
        + " (passed only when set; no other variable reaches the server)",
        "  paths:       "
        + (", ".join(f"{p.path} ({p.access.value})" for p in manifest.paths) or "none")
        + " (shown, not enforced)",
        "  hosts:       " + (", ".join(manifest.hosts) or "none") + " (shown, not enforced)",
    ]
    if manifest.notes:
        lines.append(f"  notes:       {manifest.notes}")
    for line in lines:
        typer.echo(line)
    if not typer.confirm("Approve this server for the project?", default=False):
        typer.echo("The server is not approved; nothing was recorded.")
        raise typer.Exit(code=1)
    try:
        person = by if by is not None else getpass.getuser()
        event = record_approval(directory, binding, person=person)
    except (UtuxError, OSError, KeyError) as error:
        if isinstance(error, UtuxError):
            raise _fail(error) from error
        typer.echo("error: your login name cannot be read; give your id with --by", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Approved {manifest.name} as {event.actor} ({event.event_id}).")


def _calls(values: list[str]) -> list[tuple[str, dict[str, JsonValue]]]:
    calls = []
    for value in values:
        tool, separator, text = value.partition("=")
        try:
            arguments = json.loads(text) if separator else None
        except ValueError:
            arguments = None
        if not tool or not isinstance(arguments, dict):
            raise typer.BadParameter(
                f'{value!r} is not TOOL=JSON, such as get={{"entity": "article"}}',
                param_hint="--call",
            )
        calls.append((tool, arguments))
    return calls


@mcp_app.command("record")
def record(
    directory: Directory,
    server: Server,
    out: Annotated[Path, typer.Option("--out", help="Where to write, outside any git work tree.")],
    call: Annotated[
        list[str] | None,
        typer.Option("--call", help="A call to record, TOOL=JSON; give each one."),
    ] = None,
) -> None:
    """Record an approved server's raw answers: the session, its tools, and each call.

    For the maintainer, to see the shape of a server's answers. It prints
    file names only, never what the server answered.
    """
    calls = _calls(call or [])
    try:
        require_valid(directory, "mcp record")
        manifest, binding = server_binding(directory, server, packs_directory())
        refused = [tool for tool, _ in calls if tool not in manifest.tools]
        if refused:
            raise ToolNotAllowedError(
                f"{server}: {', '.join(refused)} is not a tool its manifest allows; it allows "
                f"{', '.join(manifest.tools)}"
            )
        ensure_outside_git(out)
        provider = McpToolProvider(manifest, binding, project=directory)
        try:
            initialize, tools = provider.raw_session()
            answers: list[tuple[str, object]] = [("initialize", initialize), ("tools-list", tools)]
            for tool, arguments in calls:
                answers.append((f"call-{tool}", provider.raw_call(tool, arguments)))
        finally:
            provider.close()
        out.mkdir(parents=True, exist_ok=True)
        names = []
        for number, (name, answer) in enumerate(answers, start=1):
            path = out / f"{number:02d}-{name}.json"
            atomic_write_text(path, json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
            names.append(path.name)
    except UtuxError as error:
        raise _fail(error) from error
    typer.echo(f"Wrote {len(names)} files to {out}: {', '.join(names)}")
    typer.echo("They hold the server's raw answers; keep them outside the repository.")
