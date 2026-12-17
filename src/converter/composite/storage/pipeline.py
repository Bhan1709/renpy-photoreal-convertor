"""SQL-first persistence for completed runtime composite generation."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cli import loading, progress_bar

from .db import (
    canonical_json,
    connect,
    create_run,
    database_checks,
    finalize_run,
    stable_hash,
    transaction,
)
from .ingest import ingest_shard
from .manifest import ingest_composites_payload
from .matrix import refresh_substitution_matrix


def shard_identity(path: Path) -> dict[str, str]:
    """Return a stable path/content identity for an evidence shard."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"path": str(path), "sha256": digest.hexdigest()}


def runtime_run_id(shard_path: Path, options: dict[str, Any]) -> str:
    """Return a stable run ID for equivalent evidence and generation options."""
    return "composite-" + stable_hash(
        {"shard_sha256": shard_identity(shard_path)["sha256"], "options": options}
    )[:16]


def persist_runtime_run(
    *,
    database: Path,
    run_id: str,
    shard_path: Path,
    composite_payload: dict[str, Any],
    game_folder: Path,
    options: dict[str, Any],
    run_summary: dict[str, Any],
    playthrough_shards: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Ingest, refresh, finalize, and compact one runtime generation run."""
    started = time.perf_counter()
    conn = connect(database)
    try:
        existing = conn.execute(
            "SELECT 1 FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if existing is None:
            create_run(conn, provider="runtime", run_id=run_id, options=options)
        with loading("Ingesting introspection evidence into SQLite"):
            shard_stats = ingest_shard(
                conn, run_id, shard_path, source_root=game_folder
            )
        playthrough_stats = []
        for witness_path in progress_bar(
            playthrough_shards,
            desc="Ingesting witnesses",
            unit="shard",
        ):
            playthrough_stats.append(
                ingest_shard(conn, run_id, witness_path, source_root=game_folder)
            )
        with loading("Ingesting composite manifest into SQLite"):
            manifest_stats = ingest_composites_payload(
                conn, run_id, composite_payload, game_folder=game_folder
            )
        with loading("Refreshing substitution matrix"):
            matrix = refresh_substitution_matrix(conn, run_id, game_folder=game_folder)
        with loading("Finalizing run and compacting SQLite"):
            finalized = finalize_run(conn, run_id)
        metrics_row = conn.execute(
            "SELECT metrics_json FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        try:
            metrics = json.loads(metrics_row["metrics_json"] or "{}")
        except json.JSONDecodeError:
            metrics = {}
        generation_summary = dict(run_summary)
        generation_summary["legacy_substitution"] = run_summary.get("substitution")
        generation_summary["apply_ready"] = finalized.apply_ready
        generation_summary["substitution_status"] = (
            "ready" if finalized.apply_ready else "partial"
        )
        generation_summary["substitution"] = asdict(matrix)
        metrics["generation_summary"] = generation_summary
        metrics["generation_options"] = options
        metrics["storage"] = {
            "ingest": asdict(shard_stats),
            "playthrough": {
                "shards": len(playthrough_stats),
                "records_read": sum(item.records_read for item in playthrough_stats),
                "states": sum(item.states for item in playthrough_stats),
            },
            "manifest": asdict(manifest_stats),
            "matrix": asdict(matrix),
            "finalize": asdict(finalized),
        }
        with transaction(conn):
            conn.execute(
                "UPDATE runs SET options_json = ?, metrics_json = ? WHERE run_id = ?",
                (canonical_json(options), canonical_json(metrics), run_id),
            )
        with loading("Compacting SQLite database"):
            conn.execute("ANALYZE")
            conn.execute("VACUUM")
        checks = database_checks(conn)
    finally:
        conn.close()
    return {
        "run_id": run_id,
        "database": str(database),
        "lifecycle": finalized.lifecycle,
        "apply_ready": finalized.apply_ready,
        "blockers": list(finalized.blockers),
        "ingest": asdict(shard_stats),
        "playthrough": {
            "shards": len(playthrough_stats),
            "records_read": sum(item.records_read for item in playthrough_stats),
            "states": sum(item.states for item in playthrough_stats),
        },
        "manifest": asdict(manifest_stats),
        "matrix": asdict(matrix),
        "integrity": checks.integrity,
        "foreign_key_violations": list(checks.foreign_key_violations),
        "database_bytes": database.stat().st_size,
        "elapsed_s": round(time.perf_counter() - started, 2),
    }
