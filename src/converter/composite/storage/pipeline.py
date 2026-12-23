"""SQL-first persistence for completed runtime composite generation."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cli import loading, progress_bar

from ..integrity import INTEGRITY_VALIDATOR_VERSION
from .db import (
    canonical_json,
    connect,
    create_run,
    database_checks,
    finalize_run,
    stable_hash,
    transaction,
)
from .ingest import IngestContext, ingest_shard
from .manifest import ingest_composites_payload
from .matrix import refresh_substitution_matrix
from .schema import SCHEMA_VERSION

STORAGE_PIPELINE_VERSION = 1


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


def _checkpoint_key(
    *,
    run_id: str,
    shard_path: Path,
    composite_payload: dict[str, Any] | list[Any],
    game_folder: Path,
    options: dict[str, Any],
    playthrough_shards: tuple[Path, ...],
) -> str:
    """Identify the exact inputs of all derived SQLite products."""
    return stable_hash(
        {
            "run_id": run_id,
            "evidence": {
                "introspection": shard_identity(shard_path),
                "playthrough": [
                    shard_identity(path)
                    for path in sorted(playthrough_shards, key=lambda item: str(item))
                ],
            },
            "composite_payload": composite_payload,
            "game_folder": str(game_folder.resolve()),
            "schema_version": SCHEMA_VERSION,
            "integrity_validator": INTEGRITY_VALIDATOR_VERSION,
            "storage_pipeline": STORAGE_PIPELINE_VERSION,
            "options": options,
        }
    )


def _load_derived_checkpoint(conn, run_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT metrics_json FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None:
        return {}
    try:
        metrics = json.loads(row["metrics_json"] or "{}")
    except json.JSONDecodeError:
        return {}
    checkpoint = metrics.get("derived_checkpoint")
    if not isinstance(checkpoint, dict) or not checkpoint.get("complete"):
        return {}
    return checkpoint


def _no_op_result(
    *,
    database: Path,
    run_id: str,
    checkpoint: dict[str, Any],
    started: float,
) -> dict[str, Any]:
    """Rebuild the public result from the completed derived-run marker."""
    storage = checkpoint.get("storage") or {}
    lifecycle = str(checkpoint.get("lifecycle") or storage.get("finalize", {}).get("lifecycle") or "partial")
    return {
        "run_id": run_id,
        "database": str(database),
        "lifecycle": lifecycle,
        "apply_ready": bool(checkpoint.get("apply_ready")),
        "blockers": list(storage.get("finalize", {}).get("blockers") or []),
        "ingest": storage.get("ingest") or {},
        "playthrough": storage.get("playthrough") or {
            "shards": 0,
            "records_read": 0,
            "states": 0,
        },
        "manifest": storage.get("manifest") or {},
        "matrix": storage.get("matrix") or {},
        "integrity": str(storage.get("integrity") or "unknown"),
        "foreign_key_violations": list(storage.get("foreign_key_violations") or []),
        "database_bytes": database.stat().st_size,
        "timings": storage.get("timings") or {},
        "elapsed_s": round(time.perf_counter() - started, 2),
        "no_op": True,
    }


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
    checkpoint_key = _checkpoint_key(
        run_id=run_id,
        shard_path=shard_path,
        composite_payload=composite_payload,
        game_folder=game_folder,
        options=options,
        playthrough_shards=playthrough_shards,
    )
    stage_timings: dict[str, float] = {}
    conn = connect(database)
    try:
        checkpoint = _load_derived_checkpoint(conn, run_id)
        if checkpoint.get("key") == checkpoint_key:
            return _no_op_result(
                database=database,
                run_id=run_id,
                checkpoint=checkpoint,
                started=started,
            )
        existing = conn.execute(
            "SELECT 1 FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if existing is None:
            create_run(conn, provider="runtime", run_id=run_id, options=options)
        else:
            # Same run ID, changed derived inputs (the checkpoint key
            # covers the manifest payload, so a payload change lands here):
            # prior manifest findings describe the PREVIOUS payload and are
            # deterministically re-created by this run's manifest ingest
            # below. Frontiers/errors are shard-created and the shard is
            # already recorded under this run, so they are neither stale
            # nor re-created — leave them.
            with transaction(conn):
                conn.execute(
                    "DELETE FROM integrity_findings WHERE run_id = ?", (run_id,)
                )
        ingest_context = IngestContext(conn, run_id, game_folder)
        stage_started = time.perf_counter()
        with loading("Ingesting introspection evidence into SQLite"):
            shard_stats = ingest_shard(
                conn,
                run_id,
                shard_path,
                source_root=game_folder,
                context=ingest_context,
            )
        stage_timings["ingest_s"] = round(time.perf_counter() - stage_started, 2)
        stage_started = time.perf_counter()
        playthrough_stats = []
        for witness_path in progress_bar(
            playthrough_shards,
            desc="Ingesting witnesses",
            unit="shard",
        ):
            playthrough_stats.append(
                ingest_shard(
                    conn,
                    run_id,
                    witness_path,
                    source_root=game_folder,
                    context=ingest_context,
                )
            )
        stage_timings["witness_ingest_s"] = round(time.perf_counter() - stage_started, 2)
        stage_started = time.perf_counter()
        with loading("Ingesting composite manifest into SQLite"):
            manifest_stats = ingest_composites_payload(
                conn, run_id, composite_payload, game_folder=game_folder
            )
        stage_timings["manifest_ingest_s"] = round(time.perf_counter() - stage_started, 2)
        stage_started = time.perf_counter()
        with loading("Refreshing substitution matrix"):
            matrix = refresh_substitution_matrix(conn, run_id, game_folder=game_folder)
        stage_timings["matrix_s"] = round(time.perf_counter() - stage_started, 2)
        stage_started = time.perf_counter()
        with loading("Finalizing run and compacting SQLite"):
            finalized = finalize_run(conn, run_id)
        stage_timings["finalize_s"] = round(time.perf_counter() - stage_started, 2)
        stage_started = time.perf_counter()
        with loading("Compacting SQLite database"):
            # A VACUUM with nothing to reclaim is a full read+write of the
            # database (2.7s at 139MB, at the post-finalize synchronous=FULL
            # level). Cold runs never deleted anything — skip it unless free
            # pages actually exist.
            free_pages = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            if free_pages:
                conn.execute("ANALYZE")
                conn.execute("VACUUM")
        stage_timings["compact_s"] = round(time.perf_counter() - stage_started, 2)
        stage_started = time.perf_counter()
        checks = database_checks(conn)
        stage_timings["checks_s"] = round(time.perf_counter() - stage_started, 2)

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
            "integrity": checks.integrity,
            "foreign_key_violations": list(checks.foreign_key_violations),
            "timings": stage_timings,
        }
        metrics["derived_checkpoint"] = {
            "complete": True,
            "key": checkpoint_key,
            "lifecycle": finalized.lifecycle,
            "apply_ready": finalized.apply_ready,
            "storage": metrics["storage"],
        }
        with transaction(conn):
            conn.execute(
                "UPDATE runs SET options_json = ?, metrics_json = ? WHERE run_id = ?",
                (canonical_json(options), canonical_json(metrics), run_id),
            )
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
        "timings": stage_timings,
        "elapsed_s": round(time.perf_counter() - started, 2),
        "no_op": False,
    }
