"""Host-side CLI for run-store ingestion and debug exports.

This never launches Ren'Py and never writes game sources. It turns an existing
NDJSON worker journal into the transactional SQLite run store and can emit the
optional non-authoritative JSON inspection payload.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from .db import create_run, database_checks, finalize_run
from .export import write_run_export
from .ingest import ingest_shard

app = typer.Typer(add_completion=False, help="Composite SQLite run-store operations.")


@app.command()
def ingest(
    shard: Path = typer.Option(..., "--shard", exists=True, file_okay=True, dir_okay=False),  # noqa: B008
    database: Path = typer.Option(..., "--database", help="SQLite run database path."),  # noqa: B008
    run_id: str | None = typer.Option(None, "--run-id", help="Reuse/create a stable run ID."),
    provider: str = typer.Option("runtime", "--provider"),
    source_root: Path | None = typer.Option(None, "--source-root", exists=True, file_okay=False, dir_okay=True),  # noqa: B008
    finalize: bool = typer.Option(False, "--finalize/--no-finalize", help="Attempt finalization after ingest."),
    require_apply_ready: bool = typer.Option(
        False, "--require-apply-ready/--no-require-apply-ready"
    ),
    export: Path | None = typer.Option(None, "--export", help="Optional atomic debug JSON path."),  # noqa: B008
) -> None:
    from .db import connect

    conn = connect(database)
    info = create_run(conn, provider=provider, run_id=run_id)
    stats = ingest_shard(conn, info.run_id, shard, source_root=source_root)
    checks = database_checks(conn)
    result = finalize_run(conn, info.run_id, require_apply_ready=require_apply_ready) if finalize else None
    payload = {
        "run_id": info.run_id,
        "ingest": stats.__dict__,
        "database": checks.__dict__,
        "finalize": result.__dict__ if result is not None else None,
        "export_path": str(export) if export is not None else None,
    }
    if export is not None:
        write_run_export(conn, info.run_id, export)
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))
    if finalize and result is not None and result.lifecycle != "complete":
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
