# Composite Architecture and SQLite Guide

## 1) The idea in one paragraph

A Ren'Py scene is often assembled from many transparent images: a background, a body, a face, clothing, effects, and UI. A **composite** is the flattened image produced by drawing those layers in the correct order, position, and transforms. The difficult part is not the drawing itself; it is deciding **which execution states are real**, which are incomplete, which conflict, and which output each game statement should display.

Remember four different objects:

| Concept | Simple meaning | Main identity |
|---------|----------------|---------------|
| **Definition** | A named image/screen such as `giXS1` | `definition_id` |
| **Execution state** | The definition under one set of attributes/store values | `state_id` and `state_key` |
| **Rendered output** | A WebP/PNG produced for a valid state | `output_path`; `visual_key` links equivalent stacks |
| **Usage** | A `show`, `scene`, `say`, or `show_screen` statement in the game | `usage_id`, `site_id`, final `status`/`strategy` |

One definition has many states. Several states can share one output file when their pixels are identical. Many usages can point to one definition, but the correct output depends on the statement's conditions.

### Architectural style

The composite subsystem is a **staged, evidence-first local pipeline**:

- Captured execution evidence is append-only NDJSON.
- SQLite is the normalized, queryable downstream store.
- Rendering and application are separate planning phases; application is dry-run-first.
- Native Ren'Py behavior is retained whenever evidence is missing or conflicting.

Primary constraints are faithfulness to actual Ren'Py execution, no invented art or values, and resumability across long local runs.

### Module responsibilities

| Module | Owns | Must not own | Evidence |
|--------|------|--------------|----------|
| Runtime capture | Definitions, usages, witnesses, store values | Pixel rendering or application policy | `runtime_export.py`, `playthrough.py` |
| Planner/merge | State identity, ordered components, interaction ownership, integrity input | Source rewriting or image encoding | `merge.py`, `integrity.py` |
| Renderer | Deterministic compositing and output bytes | Deciding that a state is reachable | `fingerprint.py`, `renderer.py` |
| Storage | Run lifecycle, normalized evidence, substitution matrix | Making missing art valid | `storage/` |
| Apply | Dispatch/wrapper planning, native retention, output closure | Writing during dry-run or guessing defaults | `apply/` |

Repeated patterns include stable hashes for cache-key payloads, append-only journals with resumable ingestion, explicit status enums, and dry-run reports before any write. The cache inputs themselves are still metadata-census-based rather than full byte-content hashes.

## 2) End-to-end flow

```text
Decompile/stage game
        |
        v
Ren'Py introspection hook ------> introspect.ndjson
        |                           (definitions, usages, characters, meta)
        v
Targeted playthroughs --------> witness NDJSON shards
        |                           (actual execution evidence)
        v
Merge + GUI/interaction/integrity planning
        |
        v
Render valid ordered stacks with pyvips
        |
        v
In-memory manifest + generation metrics
        |
        v
Ingest into SQLite (schema v6; optional JSON exports)
        |
        v
Substitution matrix + application dry-run
        |
        v
Output-resolution ledger and apply_ready decision
```

### What happens at each stage

1. **Stage and decompile.** The game is staged separately from the original. `.rpa` archives and `.rpyc` scripts are made readable without modifying the original game.
2. **Introspection.** A temporary Ren'Py hook collects image definitions, usages, characters, screen metadata, and errors into NDJSON. Existing shards can be reused through the normal cache or the explicit trusted `--introspection-shard` option.
3. **Witness capture.** Target labels execute real Ren'Py paths and capture resolved displayable trees, store values, interaction ownership, and child controls. All replay and live witness states are read before one global merge.
4. **Planning.** The planner creates definitions and execution states, strips declared GUI-only items, separates interactive controls from static parent artwork, and evaluates integrity.
5. **Rendering.** Valid component stacks are composited with pyvips. Decode-once-per-sprite, process workers, content dedupe, and a persistent render cache reduce repeated work.
6. **Manifest production.** The in-memory manifest retains every state, including skipped, filtered, suppressed, and error states. The directory audit separately checks actual files versus referenced files. Legacy JSON manifests/review reports are written only with `--export-json`.
7. **SQLite ingestion.** NDJSON and the in-memory manifest become run/definition/state/usage tables with integrity and evidence. Ingestion is resumable using source hashes and byte offsets; generation metrics/finalization status are stored in `runs.metrics_json`.
8. **Application planning.** The substitution matrix chooses direct images, complete dispatchers, screen wrappers, native retention, or nonvisual no-ops. A dry-run plans source edits but writes nothing by default.
9. **Closure.** Every output is classified as emitted or one of several explicit native/inventory classes. `application-gap` means an unexplained valid output with no mapping and should be zero for a closed application.

### User-facing workflow

`python -m converter.composite` opens an interactive task menu when attached to a terminal. `workflow.py` keeps the user operations separate from the generator internals: fast resume/replay, warm generation, SQLite review, cold regeneration, and output-only cleanup. `--resume`, `--review`, `--clean-only`, and `--cold` provide the same operations for scripts. GUI filtering and optional JSON export remain explicit choices. Shared Rich helpers provide spinners for indeterminate stages and progress bars for bounded witness work; non-TTY logs suppress animation.

## 3) The important identities

### 3.1 Definition identity

`definitions.definition_id` identifies one image definition in one run. The name alone is not enough because duplicate names can exist; `definition_key` and source location disambiguate duplicates. The schema also has a per-run uniqueness constraint on `(run_id, definition_key)`.

### 3.2 Execution-state identity

`states.state_id` identifies one execution state of one definition. Useful related fields:

- `attrs_json`: Ren'Py attributes such as `yb1` or `ye3`.
- `metadata_json.symbolic_overrides`: effective store variables such as `giXS1EmmaOutfit=1`.
- `metadata_json.produced_by`: source file/line/label evidence for the state.
- `metadata_json.assumed_dims`: dimensions that were defaults/uncertain rather than proven values.
- `components_json`: ordered source layers and transforms.

`execution_key` is reserved for exact continuation identity. In the current abstract run it is nullable; it is not a generic visual fingerprint.

### 3.3 Visual identity

`visual_key` is computed from the **ordered visual component stack**: source, stacking order, x/y, z-order semantics, flips, alpha, zoom/zoom_y, crop, and anchors. Equal-zorder order is preserved. Two execution states with different conditions may share a `visual_key` and one output.

Path spelling is normalized separately for comparisons. Forward/backslash variants or Windows-case variants of the same full output path do not create false conflicts.

### 3.4 Output aliases

An output-less state may borrow an output only when evidence allows it:

- Prefer an exact-visual alias within the same definition.
- Otherwise use a bounded execution witness with compatible known dimensions and provenance.
- Known value mismatches are rejected.
- Explicitly assumed dimensions may be grounded by the witness.
- Output path, target state, symbolic overrides, render origin, and provenance come from the **same target**, never mixed across different targets.

## 4) Interaction-safe composition

Interactive `Drag` and `ImageButton` displayables remain native Ren'Py controls. Their pixels must not be baked into the static parent background or they would be drawn twice.

Ownership is occurrence-level, not filename-level:

- Fresh runtime captures mark `interactive` and `nested_image` provenance.
- Legacy `control_assets` is a fallback with an ambiguity guard.
- A source used by a control can also appear in legitimate static art, so ownership depends on the occurrence.
- All witness shards are pre-scanned so a hover source discovered later also affects earlier parents.
- Eligible nested children use exact captured dispatch with the original registered child as native fallback for unobserved conditions.
- Control-only states have no transparent placeholder; they use explicit no-background branches or native retention.

## 5) Integrity and state status

### Integrity values

| Value | Meaning | Output policy |
|-------|---------|---------------|
| `valid` | Structurally complete and resolved | Render normally |
| `game-missing` | A selected required source asset is missing | Record explicitly; do not invent it |
| `invalid-incomplete` | Required group/dimension is missing or unresolved | Suppress as standalone output |
| `invalid-unreachable` | Values contradict the execution branch | Suppress as impossible state |
| `unsupported` | Cannot safely decompose/evaluate or speculative widget-action expansion | Do not render |
| `filtered` | Declared GUI filter removed the state/components | Keep decision in report |
| `unresolved` | Real candidate lacks safe values/evidence | Keep for witness/alias review |
| `unknown` | Not yet classified | Must not silently become valid |

### Common state statuses

`pending`, `rendered`, `cached`, `skipped`, `error`, `filtered`, `suppressed-incomplete`, and `suppressed-unreachable`.

Examples from the current rules:

- `giXS1EmmaBody=0` with later Player/Frame layers is invalid-unreachable.
- `giXS1EmmaOutfit=1` with threesome layers is invalid-unreachable.
- `gibblyZoom` with `Frame3` is invalid-unreachable.
- `ghXS1Body=0` with dependent head/face/hand/genital/cum layers is invalid-incomplete.
- Intentional photo-mode visibility toggles are not automatically invalid; evidence is required before suppression.

The current validator is `phase0-integrity-v6`. Version changes invalidate stale render-cache entries so invalid outputs cannot be resurrected.

## 6) Substitution strategies

`definition_usages.status` and `strategy` describe the final mapping for a statement:

| Strategy/status | Meaning |
|-----------------|---------|
| `covered` / `site-image` | One exact output can replace this statement |
| `definition-dispatch` | A generated callback selects the correct state from store values/attributes |
| `covered` or `definition-dispatch` / `screen-wrapper` | Static background is dispatched while original screen interactions remain live |
| `direct-file` | Original direct file or native scene-group usage, not a generated composite |
| `nested-parent` | The captured statement is a parent/container; a nested child owns the visible output |
| `native-retained` / `scene-group` | Original definition/screen is safest because of conflicts, ambiguity, layout, or missing art |
| `gui-filtered` | Declared GUI-only content was intentionally excluded |
| `non-visual-noop` | Nothing visible needs substitution |
| `game-missing` | A selected required source is genuinely absent; native handling is explicit |

In the current `composite-ac54e725fa0fa728` apply-ready snapshot, `definition_usages` has 27,003 rows. The matrix reports 15,962 nonvisual usages, 10,501 covered usages, 281 GUI-filtered usages, and zero blocked usages. Treat these counts as a snapshot, not a schema guarantee.

Application is dry-run-first and blocker-gated: a blocker prevents any write. Individual files use temporary replacement/backup, but a multi-file write is currently per-file atomic rather than one all-or-nothing transaction across every source.

## 7) Output-resolution ledger

`application_reports.matrix_json.output_resolution` classifies every rendered output:

| Resolution | Meaning |
|------------|---------|
| `emitted` | Referenced by final generated sources or source edits |
| `inventory-native` | Nested, dynamic-file, GUI/nonvisual, or native witness inventory |
| `native-missing-art` | Missing source art; native retention avoids fabricated layers |
| `native-incomplete` | Incomplete or suppressed scene states |
| `native-animation` | Representative static frame, not a full animation replacement |
| `native-conflict` | Conflicting execution visuals; original displayable/viewport is retained |
| `native-layout` | Mixed or unproven screen layout is retained natively |
| `application-gap` | **Unexplained** valid output with no mapping or native classification |

Unreferenced does not automatically mean broken. **Rendered/cached means pixels exist; emitted means the final application actually points at the file.** `application-gap` is the only unexplained category and should be zero for a closed application.

The current apply-ready dry-run ledger has 5,220 unique outputs: 4,838 emitted, 98 inventory-native, 163 native-missing-art, 26 native-incomplete, 18 native-animation, 75 native-conflict, 2 native-layout, and 0 application gaps.

## 8) SQLite fundamentals

### Location and access

The canonical run store is:

```text
src/renpy_game/game/composites/reports/matrix.sqlite
```

The current schema is **v6**. Connections enable foreign keys, WAL for writers, row factories, and integrity checks. Raw NDJSON remains the crash-recovery journal; only the host writes SQLite in bounded transactions.

Current apply-ready example run: `composite-ac54e725fa0fa728`, `lifecycle=complete`, `apply_ready=1`, with zero integrity findings and zero application gaps.

The schema has 29 application tables. The core path is `definitions -> states -> definition_usages`; character/scene/dialogue tables and `witnesses` are normalized evidence/reserved structures and may be empty in a run even when the core path is complete. Schema v6 stores dispatch lists and aliases once per definition instead of repeating them in every usage.

JSON generation reports and SQLite are different stage snapshots. Use `runs.run_id`, `runs.finalized_at`, and `application_reports.application_id` together before comparing counts.

### Core relationships

```text
runs
  -> definitions
       -> states
            -> state_sites -> sites
            -> state_sources
       -> definition_usages -> sites
  -> ingest_sources
  -> frontiers

application_reports
  -> application_source_results
  -> application_generated_sources
```

### Table-by-table guide

#### `runs`

One pipeline run. Important fields: `run_id`, `provider`, `model_hash`, `hook_hash`, `options_json`, `lifecycle`, `apply_ready`, `created_at`, `finalized_at`, `metrics_json`.

`lifecycle=complete` is a storage/application status, not proof of full-game exploration coverage. The JSON summary can still say `coverage_partial=true`.

#### `ingest_sources`

Resumable NDJSON sources. `path`, `sha256`, `byte_offset`, `records_read`, `complete`. The current apply-ready run has 139 sources: one introspection shard and 138 witness shards.

#### `witnesses`

Reserved for replayable route witnesses: `model_hash`, `actions_json`, `events_json`, `replay_status`, `evidence_json`. Current run has zero rows; playthrough evidence is represented through state metadata instead.

#### `definitions`

Named image/screen definitions. `name`, `tag`, `kind`, source location, `standalone_role`, `metadata_json`, `raw_json`. Use `definition_id` to join states and usages. Current apply-ready run: 707 definitions.

#### `states`

Execution states of definitions. Important fields:

- `definition_id` and `state_key`
- `execution_key`, `visual_key`
- `attrs_json`, `components_json`
- `coverage`, `integrity`, `standalone_eligibility`
- `witness_id`, `output_path`, `status`, `error`, `metadata_json`

Current apply-ready run: 7,853 states. This includes valid, skipped, suppressed, filtered, and unresolved states—not just images.

#### `sites`

Statement locations in decompiled source: `source_file`, `source_line`, `label`, `statement`, attributes, cumulative attributes, `node_identity`, and `source_hash`. Sites are shared by usages and state provenance.

#### `definition_usages`

The substitution matrix. Joins `definition_id`, `site_id`, optional `state_id`/`output_path`, placement fields, and final `status`, `strategy`, `reason_json`.

Important fields include `layer`, `zorder`, `behind_json`, `at_list_json`, `dynamic_expression`, `transition_expr`, and cumulative attributes. `reason_json` is now compact: it keeps only the reason text, integrity-verdict summary, and optional render origin. Large state lists and alias maps live in the normalized tables below. The public matrix reconstructs the legacy evidence shape when requested; application loading skips that expansion.

#### `definition_dispatch_states`

One ordered row per dispatch state per definition: `definition_id`, `state_id`, `ordinal`. This replaces repeated `dispatch_state_ids` arrays in every usage. The current apply-ready run has 5,484 rows; the previous integrity-v6 store had 5,452 rows rather than 4.4 million repeated state-ID entries.

#### `state_output_aliases`

Normalized alias edges: `state_id` and `target_state_id`. The target state's row owns the output path. The current apply-ready run has 446 alias rows, replacing alias maps previously repeated across 12,618 usages.

#### `usage_state_evidence`

Small genuinely per-usage evidence: `usage_id`, `role` (`invalid` or `same-site`), `state_id`, and `ordinal`. Integrity verdicts remain in compact `reason_json`. The current apply-ready run has 3,835 rows.

#### `state_sites`

Many-to-many provenance from states to source sites. `role` normally `produced_by`; `provenance_json` contains site-specific evidence.

#### `state_sources`

Ordered source components for states: `ordinal`, `source`, `group_name`, `resolution_status`, `resolved_path`, `evidence_json`.

#### `frontiers`

Open/exhausted/unsupported exploration checkpoints. `checkpoint_id`, `status`, `reason`, `payload_path`, `metadata_json`. A cap can block finalization unless the corresponding target frontiers are exhausted.

#### `assets`

Asset presence/index evidence: `source`, `resolved_path`, `size`, `mtime_ns`, `content_hash`, `presence`, `evidence_json`. Currently empty in the example run; source existence is also checked during render planning.

#### `cache_entries`

Reserved normalized cache metadata: `namespace`, `content_key`, `blob_path`, `integrity_status`, `completeness_status`, `metadata_json`. The active render/introspection caches are filesystem-based under `src/renpy_game/game/composite-cache`, not rows in this table.

#### `errors`

Worker error records: `where_text`, `message`, `details_json`, optional definition/state links.

#### `integrity_findings`

Findings from manifest ingestion/integrity checks: `code`, `severity`, `message`, `evidence_json`, `review_status`. The current run has zero.

#### `characters`

Character registry: `character_id`, `variable`, `display_name`, `image_tag`, `is_system`, source location, `metadata_json`. Includes a reserved `narrator` row for speaker-less dialogue.

#### `character_aliases`

Alias resolution: `alias`, `normalized_alias`, `status` (`resolved`, `unresolved-alias`, `ambiguous-alias`), and evidence.

#### `composite_characters`

Many-to-many definition-to-character associations with `role` and `confidence`. Current run has zero rows; ownership is also available in definition metadata.

#### `scenes`

Scene-group identity with optional representative definition/state and `association_status`.

#### `scene_instances`

Execution-indexed scene instances: `scene_id`, `witness_id`, `start_order`, `end_order`, `metadata_json`.

#### `scene_members`

Definitions included in a scene group: `scene_id`, `definition_id`, `ordinal`, `role`, `evidence_json`.

#### `dialogues`

Execution dialogue events: `scene_instance_id`, `site_id`, `character_id`, `speaker_raw`, `text`, `execution_order`, `is_narrator`, `metadata_json`.

#### `scene_dialogues`

At most three representative dialogues per scene: `selection_rank` 1–3 and `selection_reason`.

#### `association_reviews`

Review queue for uncertain character/scene associations: `subject_type`, `subject_id`, `reason`, `candidates_json`, `evidence_json`, `status`, `resolution_json`.

#### `application_reports`

One application dry-run or written report: `application_id`, `run_id`, `game_folder`, `apply_ready`, `written`, `matrix_json`, `blockers_json`, `unchanged_json`, `created_at`.

`matrix_json` contains refresh statistics, `output_resolution`, and `output_closure` counts.

#### `application_source_results`

Per-source application results: `ordinal`, `source_path`, `source_hash_before`, `source_hash_after`, `edits_json`, `blocked_json`, `image_definitions_json`.

#### `application_generated_sources`

Generated Ren'Py dispatchers/wrappers: `ordinal`, `source_path`, `content_hash`, and full `content`.

### Where to look first

| Question | Start here |
|----------|------------|
| Why was this state not rendered? | `states.integrity`, `states.status`, `states.error`, `states.metadata_json` |
| Why does this statement not use a composite? | `definition_usages.status`, `strategy`, and `reason_json` |
| Why is this WebP unreferenced? | `application_reports.matrix_json.output_resolution` |
| Which source line produced this state? | `state_sites` joined to `sites` |
| Which layers were used? | `states.components_json` and `state_sources` |
| Which run/application am I inspecting? | `runs`, then `application_reports.run_id` |
| Is this a genuine coverage gap? | Only `resolution="application-gap"` |

## 9) Useful read-only SQL recipes

Use a SQLite client in read-only mode. Replace the example run ID if necessary.

### Current run

```sql
SELECT run_id, provider, lifecycle, apply_ready, created_at, finalized_at
FROM runs;
```

### Counts by integrity and status

```sql
SELECT integrity, status, COUNT(*) AS states
FROM states
GROUP BY integrity, status
ORDER BY states DESC;
```

### One definition and its states

If a name can resolve to more than one definition, filter by `definition_id`. This safer form shows every match:

```sql
SELECT d.name, d.definition_id, s.state_id, s.coverage, s.integrity,
       s.status, s.output_path, s.metadata_json
FROM definitions d
JOIN states s ON s.definition_id = d.definition_id
WHERE d.name = 'giXS1'
ORDER BY d.definition_id, s.state_key;
```

### Substitution statuses

```sql
SELECT status, strategy, COUNT(*) AS usages
FROM definition_usages
GROUP BY status, strategy
ORDER BY usages DESC;
```

### Latest application closure

```sql
SELECT application_id, apply_ready, written, matrix_json
FROM application_reports
ORDER BY created_at DESC
LIMIT 1;
```

### Output closure without reading the whole JSON in Python

```bash
uv run python - <<'PY'
import json
from pathlib import Path
from converter.composite.storage import connect
conn = connect(Path('src/renpy_game/game/composites/reports/matrix.sqlite'), readonly=True)
row = conn.execute(
    'SELECT matrix_json FROM application_reports ORDER BY created_at DESC LIMIT 1'
).fetchone()
print(json.loads(row['matrix_json'])['output_closure'])
conn.close()
PY
```

### Database health

```sql
PRAGMA integrity_check;
PRAGMA foreign_key_check;
```

Do not manually edit states to make them valid. Fix evidence/planning and rebuild the matrix instead.

## 10) Performance and resume model

- **Introspection cache:** its key is a SHA-256 digest of hook version/content, semantic options, timeout, engine identity, and a runtime game census of path/size/mtime. This is metadata-census keyed, **not** byte-content keyed. It preserves partial-coverage metadata.
- **Explicit trusted shard:** `--introspection-shard` is content-staged before `--clean`. It checks phase integrity, not semantic freshness. Use only when game and exploration model match.
- **Witness batching:** all replay/live states are merged once so later hover evidence affects all parents.
- **Render cache:** keyed by ordered placements, layer path/size/mtime identities, output profile, integrity validator/verdict, and a manually maintained render-cache version. It does not hash source bytes or the renderer implementation. A hit hardlinks where possible and copies on failure, including cross-volume targets.
- **Decode/dedupe:** layers decode once per sprite where possible; identical placements share output; a byte sweep handles occlusion-equivalent images.
- **No silent completeness:** cache hits never turn partial exploration into complete coverage.

The measured fully cached canonical regeneration was 31.14 seconds with 5,721/5,721 cache hits. Cold abstract introspection and cold rendering are still expensive, and full application/matrix rebuilds can take additional minutes.

Schema v6 normalization reduced the previous `integrity-v6` store's `reason_json` from **325,504,349 to 1,697,314 bytes** and compacted that database from **457,580,544 to about 121 MB** (roughly 73.5% smaller). The before/after public-matrix digest was identical, and the normalized refresh took 28.19 seconds. Application loading uses `include_evidence=False` to avoid reconstructing large debug arrays.

The first follow-up optimization slice reused prepared definition/state JSON, preserved empty alias maps, bulk-loaded alias target metadata, and size-prefiltered byte dedupe. A fresh 138-witness replay reduced storage from **129.84s to 96.39s (-25.8%)** and total replay time from **166.23s to 127.74s (-23.1%)**, with identical application closure. Stage timings are persisted in `runs.metrics_json.storage.timings`.

`runs.metrics_json.derived_checkpoint` is the crash-safe no-op boundary for derived storage. Its key covers the run, introspection and witness path/SHA-256 identities, in-memory manifest, game folder, options, schema, integrity validator, and storage-pipeline version. The completed marker is committed only after compaction and database checks. An exact match returns the recorded public storage result with `no_op=true`; changed evidence or an incomplete/mismatched marker performs the full recovery path. A real already-ingested derived rebuild took **49.01s**, versus **1.35s** for the exact checkpoint replay.

`IngestContext` is the transient lookup boundary for one persistence attempt. It is bound to the connection, run ID, and source root and shared across that attempt's introspection/witness shards. It caches source hashes (including negative results), definition candidates, site hash state, and witness existence. Definition writes invalidate candidates, and any exception invalidates the whole context so rolled-back state cannot leak into resume. Shard rehashing, stable ordinals, bounded batch commits, and source offsets remain unchanged.

The context also buffers `state_sites` and `state_sources` parameters only within the current record batch. `_flush_state_links` writes them with `executemany` after their parent rows and before the source-offset update, then clears them; failure invalidation discards any pending rows. Cached/uncached and batch-size-1/100000 comparisons both produced identical non-`runs` table digests.

Storage `canonical_json` returns exact scalar types immediately and bypasses abstract mapping checks for dictionaries and exact lists/tuples. Subclasses, general `Mapping` values, sets, and paths retain the original fallback behavior. A full real-shard comparison against the previous recursive serializer produced identical table digests.

Parent `states` and `definition_usages` rows are buffered in the same batch flush. Their ordinals initialize from table cardinality once per record type per batch and then advance in record order; definitions and sites remain immediate for matching and foreign keys. With all ingestion optimizations, the real introspection-shard profile improved from **43.825s to 14.095s (-67.8%)**. Batch-size-1/100000 and rollback/resume comparisons preserve complete table digests.

Matrix refresh hoists usage-independent work into `prepared_definition_states`: GUI-empty filtering, dispatch-row selection, registry-base selection, and rendered-output selection occur once per definition. Per-usage dispatch decisions still run in their original order, and unreachable matches reuse the invalid-match list. `match_candidates_by_definition` further indexes invalid, rendered, and unknown states by source line; `_matches_usage` still applies its full label/source predicate to each ordered candidate.

`cached_suffix_file_index` replaces full file-index scans for archive-backed assets with exact path-boundary suffix lookups; caller-supplied indexes retain the original scan. `build_file_index` uses `os.scandir` without following directory symlinks and carries relative prefixes, avoiding per-entry `Path.is_file()` and `Path.relative_to()` overhead. Repeated real-folder comparisons produced the identical 19,199-file index. The production matrix profile improved from **44.385s to 3.137s (-92.9%)**, with an identical full public-matrix digest.

Cold introspection retains its exploration model but avoids repeated static work: `_ce_record_screen_states` computes the full carry key once per invocation, `_ce_register_action` rejects an already-seen signature before guard inheritance, and `_ce_persistent_refs` caches immutable regex results by condition. `_ce_assignment_plan` caches actionable entries and literal values per AST node while leaving aliases, compound/opaque assignments, and random candidates path-dependent. `_ce_trail_atom` similarly reuses immutable filename/line/class tuples. Matched seed-0 cold runs reduced host duration from **639.41s to 600.43s (-6.1%)** with identical walk/cap counters and non-meta semantics after normalizing object addresses and the game's explicit wall-clock day value.

## 11) A safe debugging workflow

1. Find the definition in `composites.json`.
2. Inspect the state's `symbolic_overrides`, `produced_by`, `components`, `integrity`, and `output_path`.
3. Compare with the original Ren'Py screen and nearby assignments.
4. Check whether it is a real reset, a photo-mode toggle, or a cross-branch chimera.
5. Check `matrix.sqlite` state and usage rows for the chosen alias/strategy.
6. Check `application_reports.matrix_json.output_resolution` to see whether the file is emitted or intentionally native.
7. Add a source-backed regression before changing rules.
8. Regenerate, rebuild the matrix, and audit actual/referenced/missing/unreferenced/duplicate files.

Never repair a fragment by borrowing a body, head, outfit, or other layer from a different execution state.

## 12) Architectural risks

- The abstract survey walk can produce cross-branch combinations; integrity rules must remain evidence-driven and regression-tested.
- Full-game coverage is not proven; `coverage_partial=true` remains possible even with an apply-ready matrix.
- The engine-checkpoint explorer proves only a bounded vertical slice, not full-game replacement coverage.
- The trusted-shard option is a trust boundary, not a freshness guarantee.
- Some modules are large and high-churn, especially `runtime_export.py`, `merge.py`, `generator.py`, and `plan.md`.

## 13) Evidence

- `src/converter/composite/__main__.py`
- `src/converter/composite/generator.py`
- `src/converter/composite/runtime_export.py`
- `src/converter/composite/playthrough.py`
- `src/converter/composite/merge.py`
- `src/converter/composite/fingerprint.py`
- `src/converter/composite/renderer.py`
- `src/converter/composite/integrity.py`
- `src/converter/composite/validation/integrity_rules.json`
- `src/converter/composite/storage/schema.py`
- `src/converter/composite/storage/db.py`
- `src/converter/composite/storage/ingest.py`
- `src/converter/composite/storage/evidence.py`
- `src/converter/composite/storage/usage_evidence.py`
- `src/converter/composite/apply/game.py`
- `src/converter/composite/apply/closure.py`
- `src/converter/composite/apply/report.py`
- `src/renpy_game/game/composites/reports/summary.json`
- `src/renpy_game/game/composites/reports/application-dry-run.json`
