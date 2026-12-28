"""`utux cache`: the machine-wide cache of API responses and source texts.

With `--project DIR`, the model answers of one project instead (ADR-0025).
"""

from pathlib import Path
from typing import Annotated

import typer

from utux.errors import UtuxError
from utux.sources.cache import ContentCache, cache_directory
from utux.workspace.model_cache import ModelCache

cache_app = typer.Typer(help="The machine-wide cache of API responses and source texts.")


@cache_app.callback()
def cache_root() -> None:
    """The machine-wide cache of API responses and source texts."""


@cache_app.command("clear")
def clear(
    project: Annotated[
        Path | None,
        typer.Option(
            "--project",
            help="Clear the model answers of this project instead of the machine-wide cache.",
        ),
    ] = None,
) -> None:
    """Remove every entry of the cache, under the cache's lock."""
    try:
        if project is None:
            directory = cache_directory()
            removed = ContentCache(directory).clear()
        else:
            model_cache = ModelCache(project)
            directory = model_cache.directory
            removed = model_cache.clear()
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    entries = f"{removed} {'entry' if removed == 1 else 'entries'}"
    typer.echo(f"Removed {entries} from the cache in {directory}.")
