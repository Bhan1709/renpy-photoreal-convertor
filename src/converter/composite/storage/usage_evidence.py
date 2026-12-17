"""Normalized SQLite storage for usage and definition evidence.

Large dispatch lists and output-alias maps belong to a definition, not to every
usage of that definition. This module keeps those payloads normalized while
allowing the public matrix/debug exports to reconstruct their legacy shape.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .db import canonical_json

_SMALL_REASON_KEYS = ("reason", "integrity_verdicts", "render_origin")


def decode_reason(value: str | None) -> dict[str, Any]:
    """Decode one legacy or compact reason payload without trusting its shape."""
    try:
        reason = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return reason if isinstance(reason, dict) else {}


def compact_reason(reason: dict[str, Any]) -> dict[str, Any]:
    """Keep only small, genuinely per-usage reason fields."""
    return {key: reason[key] for key in _SMALL_REASON_KEYS if key in reason}


def compact_reason_json(reason: dict[str, Any]) -> str:
    return canonical_json(compact_reason(reason))


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def clear_run_evidence(conn: sqlite3.Connection, run_id: str) -> None:
    """Remove derived evidence before one matrix refresh rebuilds it."""
    conn.execute(
        """
        DELETE FROM usage_state_evidence
        WHERE usage_id IN (
            SELECT usage_id FROM definition_usages WHERE run_id = ?
        )
        """,
        (run_id,),
    )
    conn.execute(
        """
        DELETE FROM definition_dispatch_states
        WHERE definition_id IN (
            SELECT definition_id FROM definitions WHERE run_id = ?
        )
        """,
        (run_id,),
    )


def clear_run_output_aliases(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute(
        """
        DELETE FROM state_output_aliases
        WHERE state_id IN (
            SELECT s.state_id
            FROM states s JOIN definitions d ON d.definition_id = s.definition_id
            WHERE d.run_id = ?
        )
        """,
        (run_id,),
    )


def write_definition_dispatch_states(
    conn: sqlite3.Connection,
    definition_id: str,
    state_ids: list[str],
) -> None:
    """Store one ordered dispatch list for a definition."""
    conn.execute(
        "DELETE FROM definition_dispatch_states WHERE definition_id = ?",
        (definition_id,),
    )
    conn.executemany(
        """
        INSERT INTO definition_dispatch_states(definition_id, state_id, ordinal)
        VALUES (?, ?, ?)
        """,
        [
            (definition_id, state_id, ordinal)
            for ordinal, state_id in enumerate(state_ids)
        ],
    )


def write_output_aliases(
    conn: sqlite3.Connection,
    definition_id: str,
    aliases: dict[str, tuple[str, str]],
) -> None:
    """Store alias targets once per state; output paths remain on target states."""
    conn.execute(
        """
        DELETE FROM state_output_aliases
        WHERE state_id IN (SELECT state_id FROM states WHERE definition_id = ?)
        """,
        (definition_id,),
    )
    conn.executemany(
        """
        INSERT INTO state_output_aliases(state_id, target_state_id)
        VALUES (?, ?)
        """,
        [
            (state_id, target_state_id)
            for state_id, (_output_path, target_state_id) in sorted(aliases.items())
        ],
    )


def stored_output_aliases(
    conn: sqlite3.Connection,
    definition_id: str,
) -> dict[str, tuple[str, str]]:
    """Read normalized aliases, or return empty when v6 has no stored rows."""
    if not _table_exists(conn, "state_output_aliases"):
        return {}
    rows = conn.execute(
        """
        SELECT a.state_id, a.target_state_id, target.output_path
        FROM state_output_aliases a
        JOIN states source ON source.state_id = a.state_id
        JOIN states target ON target.state_id = a.target_state_id
        WHERE source.definition_id = ?
        ORDER BY a.state_id
        """,
        (definition_id,),
    ).fetchall()
    return {
        str(row["state_id"]): (str(row["output_path"]), str(row["target_state_id"]))
        for row in rows
        if row["output_path"]
    }


def write_usage_state_evidence(
    conn: sqlite3.Connection,
    usage_id: str,
    *,
    invalid_state_ids: list[str],
    same_site_state_ids: list[str],
) -> None:
    """Store the small amount of evidence that is genuinely usage-specific."""
    rows = [
        (usage_id, role, state_id, ordinal)
        for role, state_ids in (
            ("invalid", invalid_state_ids),
            ("same-site", same_site_state_ids),
        )
        for ordinal, state_id in enumerate(state_ids)
    ]
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO usage_state_evidence(usage_id, role, state_id, ordinal)
        VALUES (?, ?, ?, ?)
        """,
        rows,
    )


def empty_run_evidence() -> dict[str, dict[str, Any]]:
    return {
        "invalid_state_ids": {},
        "same_site_state_ids": {},
        "dispatch_state_ids": {},
        "output_aliases": {},
    }


def load_run_evidence(conn: sqlite3.Connection, run_id: str) -> dict[str, dict[str, Any]]:
    """Bulk-load normalized evidence for public matrix/debug reconstruction."""
    evidence = empty_run_evidence()
    if _table_exists(conn, "usage_state_evidence"):
        rows = conn.execute(
            """
            SELECT e.usage_id, e.role, e.state_id
            FROM usage_state_evidence e
            JOIN definition_usages u ON u.usage_id = e.usage_id
            WHERE u.run_id = ?
            ORDER BY e.usage_id, e.role, e.ordinal
            """,
            (run_id,),
        ).fetchall()
        key_by_role = {
            "invalid": "invalid_state_ids",
            "same-site": "same_site_state_ids",
        }
        for row in rows:
            key = key_by_role[str(row["role"])]
            evidence[key].setdefault(str(row["usage_id"]), []).append(
                str(row["state_id"])
            )
    if _table_exists(conn, "definition_dispatch_states"):
        rows = conn.execute(
            """
            SELECT e.definition_id, e.state_id
            FROM definition_dispatch_states e
            JOIN definitions d ON d.definition_id = e.definition_id
            WHERE d.run_id = ?
            ORDER BY e.definition_id, e.ordinal
            """,
            (run_id,),
        ).fetchall()
        for row in rows:
            evidence["dispatch_state_ids"].setdefault(
                str(row["definition_id"]), []
            ).append(str(row["state_id"]))
    if _table_exists(conn, "state_output_aliases"):
        rows = conn.execute(
            """
            SELECT s.definition_id, a.state_id, a.target_state_id
            FROM state_output_aliases a
            JOIN states s ON s.state_id = a.state_id
            JOIN definitions d ON d.definition_id = s.definition_id
            WHERE d.run_id = ?
            ORDER BY s.definition_id, a.state_id
            """,
            (run_id,),
        ).fetchall()
        for row in rows:
            evidence["output_aliases"].setdefault(
                str(row["definition_id"]), {}
            )[str(row["state_id"])] = str(row["target_state_id"])
    return evidence


def public_reason(
    raw_reason: dict[str, Any],
    *,
    usage_id: str,
    definition_id: str | None,
    status: str,
    evidence: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Reconstruct the established public reason shape without duplication.

    Legacy v5 arrays remain a fallback until the next matrix refresh. New
    compact rows contain only the small fields and use normalized tables.
    """
    reason = compact_reason(raw_reason)
    for key in ("invalid_state_ids", "same_site_state_ids"):
        stored = evidence[key].get(usage_id)
        reason[key] = stored if stored is not None else raw_reason.get(key, [])
    stored_dispatch = (
        evidence["dispatch_state_ids"].get(definition_id or "")
        if status == "definition-dispatch"
        else None
    )
    reason["dispatch_state_ids"] = (
        stored_dispatch
        if stored_dispatch is not None
        else raw_reason.get("dispatch_state_ids", [])
    )
    stored_aliases = evidence["output_aliases"].get(definition_id or "")
    reason["output_aliases"] = (
        stored_aliases
        if stored_aliases is not None
        else raw_reason.get("output_aliases", {})
    )
    return reason
