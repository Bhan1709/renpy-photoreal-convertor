"""Safe dry-run and clean-copy composite application CLI."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from ..config import load_composite_config
from .game import apply_to_game
from .verify import compile_renpy_project

app = typer.Typer(add_completion=False, help="Apply a SQLite composite matrix to Ren'Py sources.")


@app.command()
def apply(
    database: Path = typer.Option(..., "--database", exists=True, file_okay=True, dir_okay=False),  # noqa: B008
    run_id: str = typer.Option(..., "--run-id"),
    game_folder: Path = typer.Option(..., "--game-folder", exists=True, file_okay=False, dir_okay=True),  # noqa: B008
    write: bool = typer.Option(False, "--write/--dry-run", help="Write only when every usage is ready; dry-run is the default."),
    compile: bool = typer.Option(False, "--compile/--no-compile", help="Compile the written clean copy with its real Ren'Py runtime."),
    config_path: Path | None = typer.Option(None, "--config", help="Composite config used for live-folder protection and the runtime."),  # noqa: B008
) -> None:
    """Plan a complete application, refusing partial writes."""
    if compile and not write:
        raise typer.BadParameter("--compile requires --write")
    game_folder = game_folder.resolve()
    config = load_composite_config(config_path) if config_path is not None else load_composite_config()
    live_folders = {
        config.game_folder.resolve(),
        (config.runtime_base / "game").resolve(),
    }
    if write and game_folder in live_folders:
        raise typer.BadParameter("--write requires a clean game copy, not a configured live game folder")
    if compile and game_folder.name != "game":
        raise typer.BadParameter("--compile requires the clean copy's game folder to be named 'game'")

    from ..storage import connect

    conn = connect(database)
    try:
        result = apply_to_game(conn, run_id, game_folder, write=write)
    finally:
        conn.close()
    compile_result = None
    if compile and result.written:
        assert config.runtime_executable is not None
        compile_result = compile_renpy_project(
            game_folder.parent,
            runtime_python=config.runtime_executable,
            launcher=config.runtime_base / config.launcher_name,
            runtime_base=config.runtime_base,
        )
    payload = {
        "application_id": result.report_id,
        "apply_ready": result.apply_ready,
        "written": result.written,
        "source_results": len(result.sources),
        "changed_sources": sum(
            item.result.source_hash_before != item.result.source_hash_after
            for item in result.sources
        ),
        "generated_sources": [str(item.path) for item in result.generated],
        "unchanged_usages": len(result.unchanged),
        "blockers": list(result.blockers),
        "compile": (
            {
                "returncode": compile_result.returncode,
                "output": compile_result.output,
            }
            if compile_result is not None
            else None
        ),
    }
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))
    if not result.apply_ready or (write and not result.written):
        raise typer.Exit(code=1)
    if compile_result is not None and compile_result.returncode != 0:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
