"""SQLite run storage for composite outputs and downstream substitution."""

from __future__ import annotations

from .db import (
    DatabaseCheck,
    FinalizeResult,
    RunInfo,
    canonical_json,
    connect,
    create_run,
    database_checks,
    finalize_run,
    initialize_schema,
    open_frontiers,
    stable_hash,
    transaction,
)
from .export import export_run, write_run_export
from .ingest import IngestStats, ingest_shard
from .manifest import (
    ManifestIngestStats,
    ingest_composites_manifest,
    ingest_composites_payload,
    validate_run_integrity,
)
from .matrix import SubstitutionResult, refresh_substitution_matrix, substitution_matrix
from .schema import SCHEMA_VERSION

__all__ = [
    "SCHEMA_VERSION",
    "DatabaseCheck",
    "FinalizeResult",
    "IngestStats",
    "ManifestIngestStats",
    "RunInfo",
    "SubstitutionResult",
    "canonical_json",
    "connect",
    "create_run",
    "database_checks",
    "export_run",
    "finalize_run",
    "ingest_composites_manifest",
    "ingest_composites_payload",
    "ingest_shard",
    "initialize_schema",
    "open_frontiers",
    "refresh_substitution_matrix",
    "stable_hash",
    "substitution_matrix",
    "transaction",
    "validate_run_integrity",
    "write_run_export",
]
