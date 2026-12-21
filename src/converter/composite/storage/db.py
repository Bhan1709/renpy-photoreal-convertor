"""SQLite lifecycle for composite run storage.

Only the host writes this database. Workers continue to emit append-only
NDJSON journals; :mod:`converter.composite.storage.ingest` batches them here.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .evidence import execution_witness_aliases
from .schema import SCHEMA_SQL, SCHEMA_VERSION

_JSON_SCALAR_TYPES = frozenset({str, int, float, bool, type(None)})
_JSON_SEQUENCE_TYPES = frozenset({list, tuple})


@dataclass(frozen=True)
class RunInfo:
    run_id: str
    provider: str
    lifecycle: str
    apply_ready: bool = False


@dataclass(frozen=True)
class DatabaseCheck:
    integrity: str
    foreign_key_violations: tuple[str, ...]


@dataclass(frozen=True)
class FinalizeResult:
    lifecycle: str
    apply_ready: bool
    blockers: tuple[str, ...]


def _jsonable(value: Any) -> Any:
    value_type = type(value)
    if value_type in _JSON_SCALAR_TYPES:
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if value_type in _JSON_SEQUENCE_TYPES:
        return [_jsonable(v) for v in value]
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((_jsonable(v) for v in value), key=repr)
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def canonical_json(value: Any) -> str:
    """Stable JSON for content keys and nested state payloads."""
    return json.dumps(
        _jsonable(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def stable_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def connect(path: Path, *, readonly: bool = False, initialize: bool = True) -> sqlite3.Connection:
    """Open a configured run database; optionally initialize/migrate it."""
    if readonly:
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    # 64 MiB page cache + in-memory temp tables: state payloads average
    # ~3KB, so the 2MB default cache thrashed during bulk ingest (measured
    # 16.5s -> 14.7s on the real introspection shard).
    conn.execute("PRAGMA cache_size = -65536")
    conn.execute("PRAGMA temp_store = MEMORY")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    if initialize:
        initialize_schema(conn)
    return conn


def initialize_schema(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema {version} is newer than supported schema {SCHEMA_VERSION}"
        )
    if version == 0:
        conn.executescript(SCHEMA_SQL)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
        return
    if version < 2:
        # v2 adds exact usage -> state/output links used by the public
        # substitution matrix. Existing rows remain pending until refreshed.
        conn.execute("ALTER TABLE definition_usages ADD COLUMN state_id TEXT REFERENCES states(state_id)")
        conn.execute("ALTER TABLE definition_usages ADD COLUMN output_path TEXT")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        version = 2
    if version < 3:
        # v3 preserves Ren'Py placement and dynamic-expression metadata needed
        # by statement-specific emitters.
        conn.execute("ALTER TABLE definition_usages ADD COLUMN layer TEXT")
        conn.execute("ALTER TABLE definition_usages ADD COLUMN zorder REAL")
        conn.execute("ALTER TABLE definition_usages ADD COLUMN behind_json TEXT NOT NULL DEFAULT '[]'")
        conn.execute("ALTER TABLE definition_usages ADD COLUMN at_list_json TEXT NOT NULL DEFAULT '[]'")
        conn.execute("ALTER TABLE definition_usages ADD COLUMN dynamic_expression TEXT")
        conn.execute("ALTER TABLE definition_usages ADD COLUMN transition_expr TEXT")
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
        version = 3
    if version < 4:
        # v4 adds atomic dry-run/written application reports and generated
        # source provenance. Existing run/source tables remain unchanged.
        conn.executescript(SCHEMA_SQL)
        conn.execute("PRAGMA user_version = 4")
        conn.commit()
        version = 4
    if version < 5:
        # v5 adds deterministic multi-definition scene-group membership.
        conn.executescript(SCHEMA_SQL)
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
    if version < 6:
        # v6 normalizes repeated definition dispatch/alias evidence. Legacy
        # reason_json payloads remain readable until the next matrix refresh.
        conn.executescript(SCHEMA_SQL)
        conn.execute("PRAGMA user_version = 6")
        conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Commit an ingestion batch atomically or roll it back unchanged.

    Nested callers use a savepoint so matrix refreshes can share one outer
    transaction without implicit BEGIN failures.
    """
    if conn.in_transaction:
        savepoint = "composite_" + uuid.uuid4().hex
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        else:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        return
    try:
        conn.execute("BEGIN")
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def create_run(
    conn: sqlite3.Connection,
    *,
    provider: str,
    run_id: str | None = None,
    model_hash: str | None = None,
    hook_hash: str | None = None,
    options: Mapping[str, Any] | None = None,
) -> RunInfo:
    run_id = run_id or uuid.uuid4().hex
    now = datetime.now(UTC).isoformat()
    with transaction(conn):
        conn.execute(
            "INSERT INTO runs(run_id, provider, model_hash, hook_hash, options_json, lifecycle, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'running', ?)",
            (run_id, provider, model_hash, hook_hash, canonical_json(dict(options or {})), now),
        )
        # Reserved identity for genuinely speaker-less dialogue. Unknown or
        # dynamic speakers must remain review items instead of using this row.
        conn.execute(
            "INSERT INTO characters(character_id, run_id, variable, display_name, image_tag, is_system, metadata_json) "
            "VALUES ('narrator', ?, NULL, 'Narrator', NULL, 1, ?)",
            (run_id, canonical_json({"reserved": True})),
        )
    return RunInfo(run_id=run_id, provider=provider, lifecycle="running")


def database_checks(conn: sqlite3.Connection) -> DatabaseCheck:
    integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    violations = tuple(
        "|".join(str(value) for value in row)
        for row in conn.execute("PRAGMA foreign_key_check").fetchall()
    )
    return DatabaseCheck(integrity=integrity, foreign_key_violations=violations)


def open_frontiers(conn: sqlite3.Connection, run_id: str) -> int:
    """Count genuinely open exploration frontiers for application dispatch.

    The carried-total-cap checkpoint is closed only when every recorded target
    has its own exhausted witness frontier.
    """
    frontier_rows = conn.execute(
        "SELECT checkpoint_id FROM frontiers WHERE run_id = ? AND status != 'exhausted'",
        (run_id,),
    ).fetchall()
    count = 0
    for frontier in frontier_rows:
        checkpoint_id = str(frontier["checkpoint_id"])
        if checkpoint_id != "meta:carried_total_cap_exceeded":
            count += 1
            continue
        metrics_row = conn.execute(
            "SELECT metrics_json FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        try:
            metrics = json.loads((metrics_row or {})["metrics_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            metrics = {}
        targets = (metrics.get("coverage") or {}).get("carried_cap_targets") or []
        missing = 0
        for target in targets:
            label = target.get("target") if isinstance(target, dict) else None
            if not label:
                continue
            exhausted = conn.execute(
                """
                SELECT 1 FROM frontiers
                WHERE run_id = ? AND checkpoint_id = ? AND status = 'exhausted'
                """,
                (run_id, "target:" + str(label)),
            ).fetchone()
            if exhausted is None:
                missing += 1
        # Without target metadata the old conservative behavior remains: a
        # bare total-cap flag is still an open frontier.
        if missing or not targets:
            count += 1
    return count


def finalize_run(conn: sqlite3.Connection, run_id: str, *, require_apply_ready: bool = False) -> FinalizeResult:
    """Finalize only after coverage/integrity checks; otherwise remain partial."""
    blockers: list[str] = []
    checks = database_checks(conn)
    if checks.integrity != "ok":
        blockers.append(f"sqlite integrity_check: {checks.integrity}")
    if checks.foreign_key_violations:
        blockers.append("foreign key violations present")

    open_frontiers_count = open_frontiers(conn, run_id)
    if open_frontiers_count:
        blockers.append(f"{open_frontiers_count} open/unsupported frontier(s)")
    error_count = conn.execute("SELECT COUNT(*) FROM errors WHERE run_id = ?", (run_id,)).fetchone()[0]
    if error_count:
        blockers.append(f"{error_count} worker error record(s)")
    unresolved_rows = conn.execute(
        """
        SELECT s.state_id, s.definition_id, s.metadata_json FROM states s
        JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.run_id = ? AND s.integrity IN ('unknown', 'unresolved', 'unsupported')
          AND NOT EXISTS (
              SELECT 1 FROM states twin
              WHERE twin.definition_id = s.definition_id
                AND twin.visual_key = s.visual_key
                AND twin.status IN ('rendered', 'cached')
                AND twin.integrity IN ('valid', 'game-missing')
                AND twin.output_path IS NOT NULL
          )
        """,
        (run_id,),
    ).fetchall()
    witness_aliases: dict[str, dict[str, tuple[str, str]]] = {}
    unresolved_states = 0
    for row in unresolved_rows:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        if metadata.get("grounded_by"):
            # Symbolic widget-action expansion is a search hint, not an
            # execution state. It stays visible in audit output but cannot
            # veto an otherwise witnessed definition dispatch.
            continue
        definition_id = str(row["definition_id"])
        if definition_id not in witness_aliases:
            witness_aliases[definition_id] = execution_witness_aliases(
                conn, definition_id
            )
        if str(row["state_id"]) not in witness_aliases[definition_id]:
            unresolved_states += 1
    if unresolved_states:
        blockers.append(f"{unresolved_states} unresolved/unsupported state(s)")

    accepted_usage = (
        "covered",
        "definition-dispatch",
        "direct-file",
        "game-missing",
        "nested-parent",
        "non-visual-noop",
        "native-retained",
        "gui-filtered",
    )
    placeholders = ",".join("?" for _ in accepted_usage)
    unmapped = conn.execute(
        f"SELECT COUNT(*) FROM definition_usages WHERE run_id = ? AND status NOT IN ({placeholders})",
        (run_id, *accepted_usage),
    ).fetchone()[0]
    apply_ready = unmapped == 0
    if require_apply_ready and unmapped:
        blockers.append(f"{unmapped} non-GUI usage(s) without an eligible substitution")
    lifecycle = "partial" if blockers else "complete"
    # A partially explored run is never ready to rewrite the game, even when
    # the usages ingested so far happen to be mapped. Empty run stores also do
    # not provide evidence that a substitution matrix was built.
    total_usages = conn.execute(
        "SELECT COUNT(*) FROM definition_usages WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    apply_ready = apply_ready and lifecycle == "complete" and total_usages > 0
    finalized_at = datetime.now(UTC).isoformat() if lifecycle == "complete" else None
    with transaction(conn):
        conn.execute(
            "UPDATE runs SET lifecycle = ?, apply_ready = ?, finalized_at = ? WHERE run_id = ?",
            (lifecycle, int(apply_ready), finalized_at, run_id),
        )
    # PRAGMA changes are not transactional: set the durable finalization level
    # only after the lifecycle update commits successfully.
    conn.execute("PRAGMA synchronous = FULL")
    return FinalizeResult(lifecycle=lifecycle, apply_ready=apply_ready, blockers=tuple(blockers))
