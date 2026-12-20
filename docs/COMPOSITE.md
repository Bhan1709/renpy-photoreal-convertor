# Composite Generation and SQLite Storage

This is the main entry point for the Ren'Py composite subsystem. For the full junior-friendly architecture and table-by-table SQL guide, see [`codebase/ARCHITECTURE.md`](codebase/ARCHITECTURE.md).

## What the subsystem does

The composite pipeline executes Ren'Py evidence, resolves layered displayables into execution states, renders valid static states, and records which original statements can safely use each output. It preserves native Ren'Py behavior for interactions, missing art, conflicts, unsupported layouts, incomplete states, and animation.

Important distinctions:

- A **definition** is a named image/screen.
- An **execution state** is that definition under specific attributes/store values.
- A **rendered output** is a WebP/PNG produced for a valid state.
- A **usage** is a game statement that may display an output.
- **Rendered** means pixels exist; **emitted** means the final application references them.

Unconsumed definitions are skipped by default: when a definition has no
execution usage, no dependency inclusion by a used composite, no playthrough
witness, and no static display/screen reference in the parsed script corpus
(`show`/`scene`/`show expression`, `show screen`/`call screen`/`use`, and
screen `add` statements — see `converter.composite.consumption`), its states
are marked `skipped` with reason "no execution usage or inclusion by a used
composite" and it never enters rendering. This keeps every emitted output
tied to a script consumption path — including sites the bounded walk never
executed, since script application replaces definitions at the image-registry
level. Set `"render_unused": true` in `config.json` to render them anyway
(for example when auditing the full image registry).

Character associations are derived automatically after each runtime run into
`composite_characters` (`converter.composite.associate.derive`), with an
honest confidence cascade: `verified` — an executed say site whose resolved
speaker is the character and whose say tag equals the definition's tag (the
speaker's own sprite); `execution-grounded` — the say played while the
definition was displayed (co-occurrence context is approximated from executed
`show`/`scene`/`hide` sites in per-file script order, recorded as
`role="supporting"`, never ownership); `inferred` — a unique, boundary-safe
tag convention (`peXS6` → `pe`; `katB` matches `kat`, never `ka`) for
definitions without verified evidence; `manual` — ambiguous conventions
(e.g. two characters sharing one image tag) and unresolvable speakers go to
`association_reviews` instead of guesses. Narrator lines never associate.
Ambiguous or unknown speaker aliases are disambiguated by the say site's
image tag — the hook records the speaking Character's own tag, so a tag
matching exactly one character resolves the say with evidence (e.g. Captain's
variable collides with Carmen, but a `sc` say can only be Captain); a tag
shared by several candidates (Captain/Scarlet on `sc`) stays an explicit
review. Coverage is printed per run and stored in `summary["association"]`.

## Commands

```bash
mise run composite
mise run test
mise run test-integration
uv run ruff check
uv run mypy src/
```

For a genuinely cold run, use `--cold` (or remove generated `composites/` and `composite-cache/` directories first). The CLI's ordinary `--clean` removes outputs/reports but deliberately preserves caches.

## Task-oriented CLI

Running `python -m converter.composite` or `mise run composite` without arguments opens an interactive menu modeled on the decompile CLI:

- **Resume/replay preserved evidence (fast):** reuse the current introspection and all preserved witness shards.
- **Generate with current caches:** warm generation without explicit shard replay.
- **Review latest run:** inspect lifecycle, emitted outputs, errors, character links, dialogue coverage, and usage gaps.
- **Clean outputs and caches, then cold regenerate:** full reset after interruption or stale evidence.
- **Clean generated outputs only:** preserve caches for a later resume.
- **GUI filtering:** choose `all`, `assets`, `standard`, `engine`, or `off` before generation.

Scriptable equivalents:

```bash
python -m converter.composite --resume
python -m converter.composite --review
python -m converter.composite --clean-only
python -m converter.composite --cold
```

Review output is read from SQLite, not legacy JSON. It distinguishes composite errors, unmatched character image tags, dialogue association coverage, and blocked/unresolved usage lines. Report-local witness shards are staged before cleanup so resume cannot delete its own evidence.

### Rich presentation

The shared Catppuccin CLI theme provides spinners for evidence planning, SQL ingestion/finalization, review loading, and cleanup. Bounded witness work uses Rich progress bars for staging, hashing, replay, and ingestion. Workflow messages identify resume, warm, and cold modes so the cost of each path is clear. Non-TTY execution suppresses animated output and keeps script-friendly logs.

## Normalized SQLite schema v6

The canonical run store is:

```text
src/renpy_game/game/composites/reports/matrix.sqlite
```

Schema v6 normalizes evidence that was previously repeated in every usage's `reason_json`:

| Table | Purpose |
|-------|---------|
| `definition_dispatch_states` | Ordered dispatch states stored once per definition |
| `state_output_aliases` | One alias target per state |
| `usage_state_evidence` | Small per-usage invalid/same-site evidence |

`definition_usages.reason_json` now retains only compact per-usage information: reason text, integrity-verdict summary, and optional render origin.

Compatibility is preserved:

- `substitution_matrix()` reconstructs the established public evidence shape.
- Debug exports retain `reason_json` with dispatch IDs and aliases.
- Legacy v5 payloads remain readable until the next matrix refresh.
- Application loading uses `include_evidence=False` to avoid expanding debug arrays.

On the previous `integrity-v6` store, normalization reduced `reason_json` from **325,504,349 to 1,697,314 bytes** and compacted the database from **457,580,544 to about 121 MB**. The before/after public-matrix digest was identical.

## Measured optimization

The first storage/render optimization slice removed redundant definition/state decoding, preserved empty alias maps without recomputation, bulk-loaded alias target metadata, and size-prefiltered byte dedupe. A fresh replay with 138 witnesses reduced storage from **129.84s to 96.39s (-25.8%)** and total replay time from **166.23s to 127.74s (-23.1%)**, with the same 5,220 outputs, 4,838 emitted outputs, and zero application gaps. Stage timings are stored in `runs.metrics_json.storage.timings`.

A crash-safe derived-storage checkpoint now recognizes exact evidence/manifest replays. It skips ingestion, matrix refresh, finalization, integrity checks, analysis, and compaction only when the evidence hashes, manifest, game folder, options, and storage/schema/integrity versions all match a completed marker. Changed evidence and incomplete markers use the full recovery path. On the real benchmark with evidence already ingested, this reduced the derived-storage pass from **49.01s to 1.35s (-97.2%)** while preserving `complete/apply_ready=true` and the same output counts.

A run-attempt `IngestContext` now shares source-hash, definition, site, and witness lookups across introspection and witness ingestion. Failed attempts invalidate the context to prevent stale rollback state. On the real 27,682-record introspection shard, the in-memory profile improved from **43.825s to 35.897s (-18.1%)**; cached and forced-uncached runs produced identical statistics and every non-`runs` table digest matched.

`state_sites` and `state_sources` now use transaction-local `executemany` batches flushed before each source-offset update. This reduced the same profile from **35.897s to 19.503s**, a **55.5% total improvement** over the original uncached baseline. Real ingestion at batch sizes 1 and 100,000 produced identical table digests, and rollback tests cover pending-link failures.

Canonical JSON serialization now fast-paths exact scalar and built-in container types while preserving extended-value fallbacks. A full real-shard comparison against the previous recursive serializer produced identical statistics and every non-`runs` table digest matched.

Parent `states` and `definition_usages` rows are also batched, with ordinal counters initialized once per record type per batch. Definitions and sites remain immediate for lookup and foreign-key correctness. The real profile is now **14.095s**, a **67.8% total improvement** over the original baseline, and individual SQLite `execute` calls fell to **62,882**. Batch-size-1 and 100,000 runs again produced identical table digests.

Matrix refresh now prepares usage-independent dispatch/base/rendered collections once per definition rather than once per usage. Invalid, rendered, and unknown match candidates are also indexed by source line while retaining original ordering and the full label/source predicate. Component resolution uses a cached path-suffix index, and the game-file census uses an exactly equivalent prefix-based `os.scandir` walk. The production matrix profile fell from **44.385s to 3.137s (-92.9%)** across these changes. The complete public-matrix digest, including dispatch, same-site evidence, selected paths, and native fallbacks, remained identical.

Cold introspection now avoids duplicate carry serialization, duplicate-action guard scans, and repeated persistent-reference regex scans. Per-node assignment plans pre-evaluate only grammar-proven literals, and static trail atoms are cached while all path-dependent assignment logic remains live. Matched seed-0 cold runs with fresh caches and unchanged exploration settings improved host duration from **639.41s to 600.43s (-6.1%)** across these slices. Walk steps, carried/cap counters, and coverage flags matched exactly. Non-meta comparisons normalized object addresses and, where applicable, the game's explicit `time.localtime()` day value.

## Current apply-ready snapshot

A replay of all 138 preserved targeted witness shards restored broader apply-ready coverage. The reports directory contains only `matrix.sqlite` and `shards/`; none of the six legacy JSON reports was generated.

- Run ID: `composite-ac54e725fa0fa728`
- Lifecycle: `complete`
- Apply-ready: `true`
- Evidence sources: 139 (introspection + 138 witnesses)
- Definitions: 707
- States: 7,853
- Usages: 27,003
- Rendered: 5,566 states across 436 composites
- Actual/referenced WebPs: 5,220
- Missing/unreferenced/duplicate files: 0
- Normalized dispatch states: 5,484
- Normalized aliases: 446
- Usage-evidence rows: 3,835
- Database size: about 112 MB

Application dry-run ID `abb91c56810675da8501751df353478c70083bc69e3ccce162b3623204eb8925` has 143 source results, 174 generated dispatches, 17,704 unchanged usages, 4,838 emitted outputs, zero application gaps, and `written=false`.

The replay command still exited 1 because 16 states reference missing source art. Those are explicit asset gaps, not generator or storage regressions.

## JSON versus SQLite

Runtime generation is SQL-first by default. It ingests the in-memory composite manifest directly into `matrix.sqlite` and stores generation/finalization metrics in `runs.metrics_json`. The six legacy JSON reports are **not** generated by default:

- `composites.json`
- `characters.json`
- `scenes.json`
- `unresolved_review.json`
- `summary.json`
- `usage_index.json`

Use `python -m converter.composite --export-json` when those inspection/compatibility reports are explicitly needed. Raw `shards/*.ndjson` files remain append-only execution journals for recovery and replay, not optional inspection exports.

Do not treat an older JSON readiness verdict as authoritative when it disagrees with the current SQLite run.

## Validation

- 515 host tests passed; 18 engine-gated tests skipped. The CLI matrix covers every flag and interactive action; real cold introspection, cleanup, resume/benchmark, and full resume/export paths were also verified. Action-grounded inventory variants now require a playthrough witness before rendering, and the archive asset-coverage sweep has a documented reason or rendered output for every referenced asset.
- Ruff and mypy pass.
- SQLite integrity and foreign-key checks pass.
- Application behavior was verified before the cold cleanup with the same application ID, zero blockers/gaps, and `written=false`.

## More documentation

- [`codebase/ARCHITECTURE.md`](codebase/ARCHITECTURE.md) — pipeline, identities, all SQLite tables, SQL recipes, troubleshooting.
- [`codebase/STRUCTURE.md`](codebase/STRUCTURE.md) — module layout and entry points.
- [`codebase/TESTING.md`](codebase/TESTING.md) — host/engine test layout and commands.
- [`codebase/CONCERNS.md`](codebase/CONCERNS.md) — current risks and operational limitations.
- [`../src/converter/composite/README.md`](../src/converter/composite/README.md) — generation/resume usage.
- [`../src/converter/composite/plan.md`](../src/converter/composite/plan.md) — implementation history and measured results.
