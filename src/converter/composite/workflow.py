"""User-facing workflows for composite generation, review, resume, and cleanup."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli import info, kv, loading, progress_bar, rule, success, warning

from .config import CompositeConfig
from .storage import connect


@dataclass(frozen=True)
class ReplaySources:
    introspection_shard: Path
    playthrough_shards: tuple[Path, ...]


def replay_sources(config: CompositeConfig) -> ReplaySources:
    """Prepare preserved evidence with a visible staging indicator."""
    with loading("Preparing preserved evidence for replay"):
        return _replay_sources(config)


def _replay_sources(config: CompositeConfig) -> ReplaySources:
    """Return the current run's preserved evidence for a fast replay."""
    database = config.report_dir / "matrix.sqlite"
    introspection = config.report_dir / "shards" / "introspect.ndjson"
    if not database.is_file() or not introspection.is_file():
        raise ValueError(
            "No preserved SQL run and introspection shard were found. "
            "Run a normal generation first."
        )
    conn = connect(database, readonly=True)
    try:
        paths = [
            Path(row[0])
            for row in conn.execute("SELECT path FROM ingest_sources ORDER BY path")
        ]
    finally:
        conn.close()
    resolved_introspection = introspection.resolve()
    witnesses: list[Path] = []
    missing: list[Path] = []
    for path in paths:
        if path.name == introspection.name:
            continue
        try:
            if path.resolve() == resolved_introspection:
                continue
        except OSError:
            pass
        if path.is_file():
            witnesses.append(path)
        else:
            missing.append(path)
    if missing:
        preview = ", ".join(str(path) for path in missing[:3])
        raise ValueError(
            f"{len(missing)} preserved witness shard(s) are missing: {preview}"
        )
    staging = config.output_dir.parent / "composite-cache" / "replay"
    report_root = config.report_dir.resolve()
    staged_witnesses: list[Path] = []
    for path in progress_bar(witnesses, desc="Staging witnesses", unit="shard"):
        try:
            path.resolve().relative_to(report_root)
        except (OSError, ValueError):
            staged_witnesses.append(path)
            continue
        staging.mkdir(parents=True, exist_ok=True)
        identity = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
        staged = staging / f"{identity}-{path.name}"
        shutil.copy2(path, staged)
        staged_witnesses.append(staged)
    return ReplaySources(introspection, tuple(staged_witnesses))


def clean_generated(config: CompositeConfig, *, include_cache: bool = False) -> list[Path]:
    """Remove generated outputs/reports, optionally including cold-run caches."""
    targets = {config.output_dir, config.report_dir}
    if include_cache:
        targets.add(config.output_dir.parent / "composite-cache")
    removed: list[Path] = []
    with loading("Cleaning generated composite outputs"):
        for target in sorted(targets, key=lambda path: len(path.parts), reverse=True):
            if target.exists():
                shutil.rmtree(target)
                removed.append(target)
    return removed


def _run_row(conn, run_id: str | None) -> dict[str, Any]:
    if run_id is None:
        row = conn.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    else:
        row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise ValueError("No composite run is available to review")
    return dict(row)


def review_run(database: Path, run_id: str | None = None) -> dict[str, Any]:
    """Build a compact, evidence-backed review of one composite run."""
    if not database.is_file():
        raise ValueError(f"No composite database found at {database}")
    conn = connect(database, readonly=True)
    try:
        run = _run_row(conn, run_id)
        selected_run_id = str(run["run_id"])
        errors = [
            dict(row)
            for row in conn.execute(
                """
                SELECT d.name, s.state_key, s.error
                FROM states s JOIN definitions d ON d.definition_id = s.definition_id
                WHERE d.run_id = ? AND s.status = 'error'
                ORDER BY d.name, s.state_key
                """,
                (selected_run_id,),
            )
        ]
        character_links = [
            dict(row)
            for row in conn.execute(
                """
                SELECT c.character_id, c.variable, c.display_name, c.image_tag,
                       COUNT(DISTINCT d.definition_id) AS definitions,
                       COUNT(DISTINCT CASE
                           WHEN s.status IN ('rendered', 'cached')
                            AND s.output_path IS NOT NULL THEN s.state_id
                       END) AS outputs
                FROM characters c
                LEFT JOIN definitions d
                  ON d.run_id = c.run_id AND d.tag = c.image_tag
                LEFT JOIN states s ON s.definition_id = d.definition_id
                WHERE c.run_id = ? AND c.image_tag IS NOT NULL
                GROUP BY c.character_id
                ORDER BY outputs, c.display_name
                """,
                (selected_run_id,),
            )
        ]
        missing_character_links = [
            row for row in character_links if int(row["outputs"]) == 0
        ]
        usage_gaps = [
            dict(row)
            for row in conn.execute(
                """
                SELECT u.usage_id, u.raw_name, u.status, u.strategy, u.reason_json,
                       s.source_file, s.source_line, s.label, s.statement
                FROM definition_usages u JOIN sites s ON s.site_id = u.site_id
                WHERE u.run_id = ? AND (
                    u.status LIKE 'blocked-%'
                    OR (
                        u.definition_id IS NULL
                        AND u.status NOT IN (
                            'non-visual-noop', 'gui-filtered', 'direct-file',
                            'native-retained'
                        )
                    )
                )
                ORDER BY s.source_file, s.source_line, u.usage_id
                """,
                (selected_run_id,),
            )
        ]
        counts = {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            for table in (
                "definitions",
                "states",
                "definition_usages",
                "scenes",
                "dialogues",
            )
        }
        counts["say_sites"] = conn.execute(
            """
            SELECT COUNT(*) FROM definition_usages u
            JOIN sites s ON s.site_id = u.site_id
            WHERE u.run_id = ? AND s.statement = 'say'
            """,
            (selected_run_id,),
        ).fetchone()[0]
        application = conn.execute(
            """
            SELECT application_id, apply_ready, written, matrix_json
            FROM application_reports WHERE run_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (selected_run_id,),
        ).fetchone()
        application_payload = None
        if application is not None:
            application_payload = dict(application)
            application_payload["output_closure"] = json.loads(
                application["matrix_json"]
            ).get("output_closure")
            application_payload.pop("matrix_json", None)
        return {
            "run": run,
            "counts": counts,
            "errors": errors,
            "character_links": character_links,
            "missing_character_links": missing_character_links,
            "usage_gaps": usage_gaps,
            "application": application_payload,
            "database_bytes": database.stat().st_size,
        }
    finally:
        conn.close()


def print_run_review(database: Path, run_id: str | None = None, *, limit: int = 12) -> dict[str, Any]:
    """Print a concise user-facing review and return its structured payload."""
    with loading("Reading composite run from SQLite"):
        review = review_run(database, run_id)
    run = review["run"]
    counts = review["counts"]
    rule("Composite review")
    kv("Run ID", str(run["run_id"]))
    kv("Lifecycle", str(run["lifecycle"]))
    kv("Apply ready", str(bool(run["apply_ready"])))
    kv("Definitions / states / usages", f"{counts['definitions']} / {counts['states']} / {counts['definition_usages']}")
    kv("Database size", f"{review['database_bytes'] / (1024 * 1024):.1f} MiB")
    application = review["application"]
    if application is not None:
        closure = application.get("output_closure") or {}
        kv("Application ID", str(application["application_id"]))
        kv("Emitted outputs", str(closure.get("referenced", 0)))
        kv("Application gaps", str(closure.get("coverage_gaps", 0)))

    errors = review["errors"]
    if errors:
        warning(f"{len(errors)} composite state(s) have errors")
        for row in errors[:limit]:
            info(f"{row['name']}: {row['error']}")
        if len(errors) > limit:
            info(f"… {len(errors) - limit} more error states")
    else:
        success("No composite state errors")

    missing_characters = review["missing_character_links"]
    if missing_characters:
        warning(f"{len(missing_characters)} character image tag(s) have no rendered matching definition")
        for row in missing_characters[:limit]:
            info(f"{row['display_name']} ({row['variable']}): image tag {row['image_tag']}")
    else:
        success("Every character image tag has a rendered matching definition")

    if counts["dialogues"]:
        success(f"{counts['dialogues']} dialogue(s) associated across {counts['scenes']} scenes")
    elif counts["say_sites"]:
        warning(f"Dialogue association is not ingested for {counts['say_sites']} Say sites")
    else:
        info("No dialogue association evidence")

    usage_gaps = review["usage_gaps"]
    if usage_gaps:
        warning(f"{len(usage_gaps)} usage(s) need review")
        for row in usage_gaps[:limit]:
            reason = ""
            try:
                reason = str(json.loads(row["reason_json"] or "{}").get("reason") or "")
            except json.JSONDecodeError:
                pass
            info(
                f"{row['source_file']}:{row['source_line']} "
                f"{row['statement']} {row['raw_name']} — {row['status']}"
                + (f" ({reason})" if reason else "")
            )
        if len(usage_gaps) > limit:
            info(f"… {len(usage_gaps) - limit} more usages")
    else:
        success("No blocked or unresolved usage associations")
    return review
