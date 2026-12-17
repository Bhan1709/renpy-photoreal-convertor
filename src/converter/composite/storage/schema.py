"""Versioned SQLite schema for composite runs and downstream products."""

from __future__ import annotations

SCHEMA_VERSION = 6

SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    model_hash TEXT,
    hook_hash TEXT,
    options_json TEXT NOT NULL DEFAULT '{}',
    lifecycle TEXT NOT NULL CHECK (lifecycle IN ('running', 'partial', 'complete', 'failed')),
    apply_ready INTEGER NOT NULL DEFAULT 0 CHECK (apply_ready IN (0, 1)),
    created_at TEXT NOT NULL,
    finalized_at TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS ingest_sources (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_offset INTEGER NOT NULL DEFAULT 0,
    records_read INTEGER NOT NULL DEFAULT 0,
    complete INTEGER NOT NULL DEFAULT 0 CHECK (complete IN (0, 1)),
    PRIMARY KEY (run_id, path)
);

CREATE TABLE IF NOT EXISTS witnesses (
    witness_id TEXT PRIMARY KEY,
    model_hash TEXT NOT NULL,
    actions_json TEXT NOT NULL DEFAULT '[]',
    events_json TEXT NOT NULL DEFAULT '[]',
    replay_status TEXT NOT NULL CHECK (replay_status IN ('pending', 'verified', 'failed', 'not-applicable')),
    evidence_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS definitions (
    definition_id TEXT PRIMARY KEY,
    definition_key TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    tag TEXT,
    kind TEXT NOT NULL,
    source_file TEXT,
    source_line INTEGER,
    standalone_role TEXT NOT NULL DEFAULT 'unknown',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL,
    UNIQUE (run_id, definition_id),
    UNIQUE (run_id, definition_key)
);
CREATE INDEX IF NOT EXISTS definitions_run_name ON definitions(run_id, name);
CREATE INDEX IF NOT EXISTS definitions_run_tag ON definitions(run_id, tag);
CREATE INDEX IF NOT EXISTS definitions_source ON definitions(source_file, source_line);

CREATE TABLE IF NOT EXISTS states (
    state_id TEXT PRIMARY KEY,
    definition_id TEXT NOT NULL REFERENCES definitions(definition_id) ON DELETE CASCADE,
    state_key TEXT NOT NULL,
    execution_key TEXT,
    visual_key TEXT NOT NULL,
    attrs_json TEXT NOT NULL DEFAULT '[]',
    components_json TEXT NOT NULL DEFAULT '[]',
    coverage TEXT NOT NULL,
    integrity TEXT NOT NULL CHECK (integrity IN (
        'valid', 'game-missing', 'invalid-incomplete', 'invalid-unreachable',
        'unsupported', 'filtered', 'unresolved', 'unknown'
    )),
    standalone_eligibility TEXT NOT NULL DEFAULT 'unknown',
    witness_id TEXT REFERENCES witnesses(witness_id),
    output_path TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'pending', 'rendered', 'cached', 'skipped', 'error', 'filtered',
        'suppressed-incomplete', 'suppressed-unreachable'
    )),
    error TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (definition_id, state_key),
    CHECK (
        status NOT IN ('rendered', 'cached')
        OR integrity IN ('valid', 'game-missing')
    ),
    CHECK (
        status NOT IN ('rendered', 'cached')
        OR standalone_eligibility NOT IN ('part-only', 'dormant-part')
    )
);
CREATE INDEX IF NOT EXISTS states_definition ON states(definition_id);
CREATE INDEX IF NOT EXISTS states_visual ON states(visual_key);
CREATE INDEX IF NOT EXISTS states_execution ON states(execution_key);
CREATE INDEX IF NOT EXISTS states_integrity ON states(integrity, status);

CREATE TABLE IF NOT EXISTS sites (
    site_id TEXT PRIMARY KEY,
    source_file TEXT NOT NULL,
    source_line INTEGER NOT NULL,
    label TEXT,
    statement TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '[]',
    cumulative_attrs_json TEXT NOT NULL DEFAULT '[]',
    node_identity TEXT,
    source_hash TEXT,
    UNIQUE (source_file, source_line, statement, label)
);
CREATE INDEX IF NOT EXISTS sites_source ON sites(source_file, source_line);

CREATE TABLE IF NOT EXISTS definition_usages (
    usage_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    definition_id TEXT REFERENCES definitions(definition_id),
    site_id TEXT NOT NULL REFERENCES sites(site_id),
    raw_name TEXT,
    state_id TEXT REFERENCES states(state_id),
    output_path TEXT,
    layer TEXT,
    zorder REAL,
    behind_json TEXT NOT NULL DEFAULT '[]',
    at_list_json TEXT NOT NULL DEFAULT '[]',
    dynamic_expression TEXT,
    transition_expr TEXT,
    attributes_json TEXT NOT NULL DEFAULT '[]',
    cumulative_attrs_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    strategy TEXT,
    reason_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS usages_definition ON definition_usages(definition_id);
CREATE INDEX IF NOT EXISTS usages_status ON definition_usages(run_id, status);

CREATE TABLE IF NOT EXISTS definition_dispatch_states (
    definition_id TEXT NOT NULL REFERENCES definitions(definition_id) ON DELETE CASCADE,
    state_id TEXT NOT NULL REFERENCES states(state_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    PRIMARY KEY (definition_id, state_id),
    UNIQUE (definition_id, ordinal)
);
CREATE INDEX IF NOT EXISTS dispatch_states_state ON definition_dispatch_states(state_id, definition_id);

CREATE TABLE IF NOT EXISTS state_output_aliases (
    state_id TEXT PRIMARY KEY REFERENCES states(state_id) ON DELETE CASCADE,
    target_state_id TEXT NOT NULL REFERENCES states(state_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS output_aliases_target ON state_output_aliases(target_state_id, state_id);

CREATE TABLE IF NOT EXISTS usage_state_evidence (
    usage_id TEXT NOT NULL REFERENCES definition_usages(usage_id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('invalid', 'same-site')),
    state_id TEXT NOT NULL REFERENCES states(state_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    PRIMARY KEY (usage_id, role, state_id),
    UNIQUE (usage_id, role, ordinal)
);
CREATE INDEX IF NOT EXISTS usage_evidence_state ON usage_state_evidence(state_id, usage_id, role);

CREATE TABLE IF NOT EXISTS state_sites (
    state_id TEXT NOT NULL REFERENCES states(state_id) ON DELETE CASCADE,
    site_id TEXT NOT NULL REFERENCES sites(site_id),
    role TEXT NOT NULL DEFAULT 'produced_by',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (state_id, site_id, role)
);

CREATE TABLE IF NOT EXISTS state_sources (
    state_id TEXT NOT NULL REFERENCES states(state_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    source TEXT NOT NULL,
    group_name TEXT,
    resolution_status TEXT NOT NULL DEFAULT 'unknown',
    resolved_path TEXT,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (state_id, ordinal, source)
);
CREATE INDEX IF NOT EXISTS state_sources_source ON state_sources(source, resolution_status);

CREATE TABLE IF NOT EXISTS frontiers (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    checkpoint_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'exhausted', 'unsupported', 'failed')),
    reason TEXT NOT NULL,
    payload_path TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, checkpoint_id)
);
CREATE INDEX IF NOT EXISTS frontiers_status ON frontiers(run_id, status);

CREATE TABLE IF NOT EXISTS assets (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    resolved_path TEXT,
    size INTEGER,
    mtime_ns INTEGER,
    content_hash TEXT,
    presence TEXT NOT NULL CHECK (presence IN ('present', 'missing', 'unknown')),
    evidence_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, source)
);

CREATE TABLE IF NOT EXISTS cache_entries (
    namespace TEXT NOT NULL,
    content_key TEXT NOT NULL,
    blob_path TEXT NOT NULL,
    integrity_status TEXT NOT NULL,
    completeness_status TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (namespace, content_key)
);

CREATE TABLE IF NOT EXISTS errors (
    error_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    definition_id TEXT REFERENCES definitions(definition_id),
    state_id TEXT REFERENCES states(state_id),
    where_text TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS errors_run ON errors(run_id, where_text);

CREATE TABLE IF NOT EXISTS integrity_findings (
    finding_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    definition_id TEXT REFERENCES definitions(definition_id),
    state_id TEXT REFERENCES states(state_id),
    code TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
    message TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    review_status TEXT NOT NULL DEFAULT 'open'
);
CREATE INDEX IF NOT EXISTS integrity_findings_run ON integrity_findings(run_id, code, review_status);

CREATE TABLE IF NOT EXISTS characters (
    character_id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    variable TEXT,
    display_name TEXT NOT NULL,
    image_tag TEXT,
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0, 1)),
    source_file TEXT,
    source_line INTEGER,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (run_id, character_id)
);

CREATE TABLE IF NOT EXISTS character_aliases (
    alias_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    character_id TEXT,
    alias TEXT NOT NULL,
    normalized_alias TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('resolved', 'unresolved-alias', 'ambiguous-alias')),
    evidence_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (run_id, normalized_alias, alias_id),
    FOREIGN KEY (run_id, character_id) REFERENCES characters(run_id, character_id)
);
CREATE INDEX IF NOT EXISTS aliases_normalized ON character_aliases(run_id, normalized_alias, status);

CREATE TABLE IF NOT EXISTS composite_characters (
    run_id TEXT NOT NULL,
    definition_id TEXT NOT NULL REFERENCES definitions(definition_id) ON DELETE CASCADE,
    character_id TEXT NOT NULL,
    role TEXT NOT NULL,
    confidence TEXT NOT NULL CHECK (confidence IN ('verified', 'execution-grounded', 'inferred', 'manual')),
    evidence_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (definition_id, character_id, role),
    FOREIGN KEY (run_id, character_id) REFERENCES characters(run_id, character_id)
);

CREATE TABLE IF NOT EXISTS scenes (
    scene_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    definition_id TEXT REFERENCES definitions(definition_id),
    state_id TEXT REFERENCES states(state_id),
    association_status TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS scene_instances (
    scene_instance_id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE CASCADE,
    witness_id TEXT REFERENCES witnesses(witness_id),
    start_order INTEGER NOT NULL,
    end_order INTEGER,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS scene_members (
    scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE CASCADE,
    definition_id TEXT NOT NULL REFERENCES definitions(definition_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'constituent',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (scene_id, definition_id)
);
CREATE INDEX IF NOT EXISTS scene_members_definition ON scene_members(definition_id, scene_id);

CREATE TABLE IF NOT EXISTS dialogues (
    dialogue_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    scene_instance_id TEXT NOT NULL REFERENCES scene_instances(scene_instance_id) ON DELETE CASCADE,
    site_id TEXT REFERENCES sites(site_id),
    character_id TEXT,
    speaker_raw TEXT,
    text TEXT NOT NULL,
    execution_order INTEGER NOT NULL,
    is_narrator INTEGER NOT NULL CHECK (is_narrator IN (0, 1)),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (run_id, character_id) REFERENCES characters(run_id, character_id)
);
CREATE INDEX IF NOT EXISTS dialogues_scene_order ON dialogues(scene_instance_id, execution_order);

CREATE TABLE IF NOT EXISTS scene_dialogues (
    scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE CASCADE,
    dialogue_id TEXT NOT NULL REFERENCES dialogues(dialogue_id) ON DELETE CASCADE,
    selection_rank INTEGER NOT NULL CHECK (selection_rank BETWEEN 1 AND 3),
    selection_reason TEXT NOT NULL,
    PRIMARY KEY (scene_id, dialogue_id),
    UNIQUE (scene_id, selection_rank)
);

CREATE TABLE IF NOT EXISTS association_reviews (
    review_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    candidates_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',
    resolution_json TEXT
);
CREATE INDEX IF NOT EXISTS association_reviews_subject ON association_reviews(run_id, subject_type, subject_id, status);

CREATE TABLE IF NOT EXISTS application_reports (
    application_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    game_folder TEXT NOT NULL,
    apply_ready INTEGER NOT NULL CHECK (apply_ready IN (0, 1)),
    written INTEGER NOT NULL CHECK (written IN (0, 1)),
    matrix_json TEXT NOT NULL,
    blockers_json TEXT NOT NULL,
    unchanged_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS application_reports_run ON application_reports(run_id, created_at);

CREATE TABLE IF NOT EXISTS application_source_results (
    application_id TEXT NOT NULL REFERENCES application_reports(application_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    source_path TEXT NOT NULL,
    source_hash_before TEXT NOT NULL,
    source_hash_after TEXT NOT NULL,
    edits_json TEXT NOT NULL,
    blocked_json TEXT NOT NULL,
    image_definitions_json TEXT NOT NULL,
    PRIMARY KEY (application_id, ordinal)
);
CREATE INDEX IF NOT EXISTS application_sources_path ON application_source_results(source_path);

CREATE TABLE IF NOT EXISTS application_generated_sources (
    application_id TEXT NOT NULL REFERENCES application_reports(application_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    source_path TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    content TEXT NOT NULL,
    PRIMARY KEY (application_id, ordinal)
);
"""
