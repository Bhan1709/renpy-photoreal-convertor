"""Atomic SQLite -> JSON debug exports.

These exports are optional. The SQLite run database is the transactional
source for downstream work; JSON remains for human/agent inspection.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .usage_evidence import decode_reason, load_run_evidence, public_reason


def _export_usage(
    row: sqlite3.Row,
    evidence: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    item: dict[str, Any] = {}
    for key in tuple(row.keys()):
        if key in ("run_id", "definition_id", "site_id"):
            continue
        if key == "reason_json":
            item[key] = public_reason(
                decode_reason(row[key]),
                usage_id=str(row["usage_id"]),
                definition_id=row["definition_id"],
                status=str(row["status"]),
                evidence=evidence,
            )
        else:
            item[key] = json.loads(row[key]) if key.endswith("_json") else row[key]
    item["source"] = {
        key: row[key]
        for key in ("source_file", "source_line", "label", "statement")
    }
    return item


@contextmanager
def _atomic_json(path: Path) -> Iterator[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        yield temporary
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def export_run(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """Return a compact, non-authoritative inspection payload for one run."""
    run = conn.execute(
        "SELECT * FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if run is None:
        raise ValueError(f"Unknown run_id: {run_id}")

    evidence = load_run_evidence(conn, run_id)
    definitions: list[dict[str, Any]] = []
    for definition in conn.execute(
        "SELECT * FROM definitions WHERE run_id = ? ORDER BY name, definition_id",
        (run_id,),
    ).fetchall():
        states = [
            {
                key: json.loads(row[key]) if key.endswith("_json") else row[key]
                for key in tuple(row.keys())
                if key not in ("definition_id",)
            }
            for row in conn.execute(
                "SELECT state_id, state_key, execution_key, visual_key, attrs_json, "
                "components_json, coverage, integrity, standalone_eligibility, "
                "witness_id, output_path, status, error, metadata_json "
                "FROM states WHERE definition_id = ? ORDER BY state_key",
                (definition["definition_id"],),
            ).fetchall()
        ]
        usages = [
            _export_usage(row, evidence)
            for row in conn.execute(
                """
                SELECT u.usage_id, u.run_id, u.definition_id, u.site_id, u.raw_name,
                       u.attributes_json, u.cumulative_attrs_json, u.status, u.strategy,
                       u.reason_json, s.source_file, s.source_line, s.label, s.statement
                FROM definition_usages u JOIN sites s ON s.site_id = u.site_id
                WHERE u.run_id = ? AND u.definition_id = ?
                ORDER BY s.source_file, s.source_line, u.usage_id
                """,
                (run_id, definition["definition_id"]),
            ).fetchall()
        ]
        definitions.append(
            {
                "definition_id": definition["definition_id"],
                "definition_key": definition["definition_key"],
                "name": definition["name"],
                "tag": definition["tag"],
                "kind": definition["kind"],
                "source_file": definition["source_file"],
                "source_line": definition["source_line"],
                "standalone_role": definition["standalone_role"],
                "metadata": json.loads(definition["metadata_json"]),
                "states": states,
                "usages": usages,
            }
        )

    counts = {
        "definitions": len(definitions),
        "states": sum(len(item["states"]) for item in definitions),
        "usages": sum(len(item["usages"]) for item in definitions),
        "errors": conn.execute(
            "SELECT COUNT(*) FROM errors WHERE run_id = ?", (run_id,)
        ).fetchone()[0],
        "frontiers": conn.execute(
            "SELECT COUNT(*) FROM frontiers WHERE run_id = ? AND status != 'exhausted'",
            (run_id,),
        ).fetchone()[0],
    }
    return {
        "schema": 1,
        "format": "composite-run-debug-export",
        "authoritative": False,
        "run": {
            key: json.loads(run[key]) if key.endswith("_json") else run[key]
            for key in tuple(run.keys())
        },
        "counts": counts,
        "definitions": definitions,
    }


def write_run_export(conn: sqlite3.Connection, run_id: str, path: Path) -> dict[str, Any]:
    """Write one atomically replaced debug export."""
    payload = export_run(conn, run_id)
    with _atomic_json(path) as temporary:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return payload
