# Composite verified-exploration implementation plan

Status: **Implementation started — checkpoint spike remains the migration gate**  
Updated: 2026-12-18
Target runtime: staged Ren'Py 8.3.2 / bundled Python 3.9  
Host runtime: Python 3.14

## 0. Implementation progress

Implemented and validated by host/engine tests plus a fresh full-game generation:

- Phase 0 integrity/standalone validator and the user regression pack; invalid/unreachable, incomplete, nested-only/dormant, and animation-role cases are enforced before rendering/cache/dedupe.
- `composites` merge/generator integration, review/summary reporting, status-safe substitution reporting, and integrity-versioned render-cache identity.
- Exact hook content hash in the introspection cache key (cache version 2).
- SQLite foundation: versioned schema, run lifecycle, stable definition/state keys, narrator seed, resumable batched NDJSON ingestion, invalid-state/part-only constraints, finalization blockers, atomic debug export, and a host-only ingest/export CLI.
- `mise run test-integration` and `mise run check` tasks.
- 2026-12-14 correctness/optimization slice: stable composite identities and duplicate-safe manifest routing; shared order-preserving planner/playthrough/SQLite visual semantics; missing-layer rejection; negative-origin preservation through rendering, cache, aliases, and Ren'Py emitters; `zoom 0`; path-stable render-cache identity; current-output PNG/WebP byte dedupe; shared-site cumulative-attribute dispatch; generic declared ATL/native animation handling; structural nested-part roles; configurable capture limits with explicit truncation metadata; unsupported independent-condition fallback instead of speculative combinations; and execution/dependency-closure pruning of unused render work. **No full-game regeneration or SQLite application-matrix rebuild has been performed after this slice, so earlier apply-ready/runtime artifact claims remain historical.**
- 2026-12-16 resume and coverage-closure slice: `--introspection-shard` adds explicitly trusted, content-staged introspection reuse; all replay/live witnesses are sealed into one global merge before parent partitioning; cross-volume cache restoration now hardlinks or copies correctly and records hit/miss/store counters. Canonical regeneration finished in **31.14 s** with **5,721/5,721 cache hits and zero misses**, rendered **5,721 states across 436 composites**, replayed **697 new states from 138 shards (6,019 total witness states)**, and produced **5,363 unique WebP files** with exact manifest closure, zero missing/unreferenced files, and zero duplicate-content groups. Execution-only aliases now reject known-dimension mismatches, while explicitly assumed dimensions may be grounded by the same atomic output/override target. Output-path slash aliases no longer create false conflicts. Complete exact dispatch is preferred over same-site subsets; conflicting attribute groups and art-only viewport conditions retain only their original native group/branch. The art-only `dndXS9` and `q1cg5Cor` paths are emitted without weakening mixed `vbox`/`hbox` layout protections. Eight formerly unresolved states were resolved through exact witnesses or grounded assumed dimensions. The final matrix is `complete` / `apply_ready=true` with zero blockers/findings. Application ID `f7e2c36635d77e9fb1bbd4cd4171969098ee63a78620aaea79913e3aa061be67` planned **144 source results and 174 generated dispatches**, left **17,698 usages unchanged**, and wrote nothing. The new output ledger classifies all 5,363 outputs: **4,994 emitted, 98 inventory-native, 162 native-missing-art, 14 native-incomplete, 18 native-animation, 75 native-conflict, 2 native-layout, and zero application gaps**. Validation passed **440 host tests** and **88 engine-backed integration tests**, Ruff, and mypy. Bounded exploration still reports `coverage_partial=true`; apply-readiness is not a full-game coverage claim.
- 2026-12-16 integrity-v4 `giXS1` reset/chimera repair: scene-scoped reachability now rejects every state combining `giXS1EmmaBody=0` with `PlayerBody`, `Frame2`, or `Frame3` layers that are enabled only after `giXS1EmmaBody=1`; the all-zero second-meeting reset is separately classified `invalid-incomplete` rather than standalone art. Missing dimensions are not treated as explicit reset evidence. This suppressed **53 new cross-branch states** (54 including the prior chimera), removed **46 unreferenced cross-branch files plus four superseded aliases**, and preserved **315 valid `giXS1` states**. Final canonical output is **5,317 WebP files / 5,668 rendered states across 436 composites**, with zero missing/unreferenced files and zero duplicates. The v4 matrix is `complete` / `apply_ready=true` with zero blockers/findings. Application ID `723c2b5aa4f3d8cf4ddddd624a02d9fa35c5424212dccf5e363213be42b168a7` planned **144 source results and 174 generated dispatches**, left **17,700 usages unchanged**, and wrote nothing. Its output ledger has **4,948 emitted outputs and zero application gaps**. `reports/integrity-v4-removed.json` preserves the removal list. Validation passed **441 host tests** and **88 engine-backed integration tests**, Ruff, and mypy. `coverage_partial=true` remains an exploration limitation.
- 2026-12-16 integrity-v5 dependent-parts audit: `ghXS2` now applies the reviewed required-body contract to **hand, penis, and cum layers as well as head/eyes/brow**, fixing the attached hand-only `ghXS2` fragment as `invalid-incomplete`. The broader manifest audit found 132 body-zero/dependent-layer candidates across five definitions; `peXS4`, `ghXS10`, `haXS2Blow`, and `loXS9` are documented in `reports/completeness-audit.json` as intentional photo-mode visibility toggles rather than automatically suppressed. Only the proven `ghXS2` file was removed. Final canonical output is **5,316 WebP files / 5,667 rendered states across 436 composites**, with exact closure and zero duplicates. Application ID `739f4d87944dc445dcd6ea92d32a2f864a100a1873e929a72870f22bd324c6c3` is `complete` / `apply_ready=true` with zero blockers/findings, **143 source results, 174 generated dispatches, 17,703 unchanged usages, and zero output gaps**. Validation passed **442 host tests** and **88 engine-backed integration tests**, Ruff, and mypy. `coverage_partial=true` remains an exploration limitation.
- 2026-12-16 integrity-v6 `giXS1` outfit/zoom crossover repair: new reachability rules reject second-meeting `giXS1EmmaOutfit=1` combined with later `PlayerBody`/`PlayerCock`/`PlayerCum`/`Frame3` layers, plus `gibblyZoom` combined with `Frame3`. This suppressed **119 additional cross-branch states**, removed **102 unreferenced files** (including the reported `giXS1Frame3_2~15` output), and preserved **196 valid `giXS1` states**. Valid second-meeting outfit and third-meeting threesome variants remain. Final canonical output is **5,214 WebP files / 5,548 rendered states across 436 composites**, with exact closure and zero duplicates. Application ID `d24dea541cfbd414c23dccbf76d0319e5d61a99d6dcc818a951beb9e53cd067b` is `complete` / `apply_ready=true` with zero blockers/findings, **143 source results, 174 generated dispatches, 17,704 unchanged usages, and zero output gaps**. `reports/integrity-v6-removed.json` preserves the removal list. Validation passed **443 host tests** and **88 engine-backed integration tests**, Ruff, and mypy. `coverage_partial=true` remains an exploration limitation.
- 2026-12-16 SQLite schema-v6 evidence normalization: `definition_dispatch_states`, `state_output_aliases`, and `usage_state_evidence` replace repeated dispatch/alias arrays in per-usage `reason_json`. Legacy v5 payloads remain readable until refresh; the public matrix/debug export shape is preserved, while application loading skips evidence expansion. On the real `integrity-v6-20261216` store, the before/after public-matrix digest was identical, normalized refresh took **28.19 s**, `reason_json` fell from **325,504,349 to 1,697,314 bytes**, and compaction reduced the database from **457,580,544 to about 121 MB** (roughly **73.5% smaller**). Normalized tables contain **5,452 dispatch states, 446 aliases, and 3,802 usage-evidence rows**. The same application ID `d24dea541cfbd414c23dccbf76d0319e5d61a99d6dcc818a951beb9e53cd067b` remains apply-ready with zero blockers/gaps, 143 source results, 174 generated dispatches, 17,704 unchanged usages, and `written=false`. Validation passed **446 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-16 fully cold composite regeneration: generated outputs/reports and both caches were removed after preserving the previous shards/database in a temporary backup. A fresh default `mise run composite` introspected **642 definitions / 26,995 usages**, rendered **5,008 states across 406 composites**, and wrote **4,822 actual/referenced WebP files** with zero missing, unreferenced, or duplicate-content files. It exited 1 on **15 missing-source-art states** (not a generator regression) and reported `coverage_partial=true`; no previous targeted witness shards were reused. Fresh normalized ingestion created run `cold-20261216`: **679 definitions, 7,279 states, 26,995 usages, 4,952 dispatch states, 379 aliases, and 3,549 usage-evidence rows**. The store is `partial`, not apply-ready, with one open/unsupported frontier and 58 unresolved/unsupported states; SQLite integrity/foreign keys are clean and the compact database is about **103 MB**. Total cold generation time was **1,473.45 s**, followed by **228.04 s** for ingestion/matrix/finalization/compaction.
- 2026-12-17 SQL-first runtime generation: `ingest_composites_payload` accepts the in-memory schema-2 manifest directly, and `storage.pipeline.persist_runtime_run` now creates/updates `matrix.sqlite`, ingests the shard and manifest, refreshes/finalizes the matrix, stores generation metrics in `runs.metrics_json`, and compacts the database as part of `generator.run`. The default CLI is `--no-export-json`: `characters.json`, `composites.json`, `scenes.json`, `unresolved_review.json`, `summary.json`, and `usage_index.json` are no longer generated unless explicitly requested with `--export-json`. Raw NDJSON shards remain replay/recovery evidence. The runtime regression test proves default-no-JSON behavior, stable run-ID reuse on the optional export run, and SQL persistence. Validation passed **446 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 warm SQL-first verification: `mise run composite` cleaned old outputs/reports while preserving caches and generated **only `matrix.sqlite` plus `shards/`**—none of the six legacy JSON reports. Run `composite-3afef0e2062d34cc` stored generation/finalization metrics in `runs.metrics_json`, rendered **4,986 states across 405 composites**, and produced **4,808 actual/referenced WebPs** with zero missing, unreferenced, or duplicate-content files. Normalized storage contains **679 definitions, 7,271 states, 27,003 usages, 4,944 dispatch states, 378 aliases, and 3,550 usage-evidence rows** in about **104 MB**. The run is partial with 11 blocked-output usages and exited 1 only because all 15 error states are confirmed `missing components` asset gaps. SQLite integrity/foreign keys are clean. Validation passed **446 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 targeted-witness replay restored apply-ready coverage: all **138 preserved shards** were replayed with the current introspection shard. Witness content hashes now participate in SQL-first run identity, and every witness is ingested into `ingest_sources`. Run `composite-ac54e725fa0fa728` is `complete` / `apply_ready=true` with zero blockers/findings, **139 evidence sources, 707 definitions, 7,853 states, 27,003 usages, 5,484 dispatch states, 446 aliases, and 3,835 usage-evidence rows** in about **112 MB**. It rendered **5,566 states across 436 composites** and produced **5,220 actual/referenced WebPs** with zero missing, unreferenced, or duplicate-content files. Application ID `abb91c56810675da8501751df353478c70083bc69e3ccce162b3623204eb8925` planned **143 source results, 174 generated dispatches, 17,704 unchanged usages**, with **4,838 emitted outputs and zero application gaps**, `written=false`. The replay command still exits 1 because all 16 error states are confirmed missing-art states. Validation passed **446 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 user-facing composite workflow: `workflow.py` adds fast resume/replay from preserved evidence, output/cache cleanup, and SQLite-backed review. `python -m converter.composite` now opens a decompile-style interactive menu for resume, warm generation, review, cold regeneration, output-only cleanup, and GUI filtering; `--resume`, `--review`, `--clean-only`, and `--cold` provide scriptable equivalents. Resume stages report-local witnesses before `--clean`, preventing evidence loss. Review reports composite errors, unmatched character image tags, dialogue coverage, and blocked/unresolved usage lines without legacy JSON. Validation passed **448 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 rich composite CLI presentation: shared Catppuccin-themed spinners now cover evidence planning, SQL ingestion/finalization, review loading, and cleanup; Rich progress bars cover witness staging, hashing, replay, and ingestion. Resume/warm/cold messages explain the active workflow and GUI filter, while non-TTY execution suppresses animation for script-friendly logs. Validation passed **448 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 1: removed unused/raw definition decoding, reused prepared raw definitions/states in manifest ingestion and validation, preserved empty alias maps without recomputation, bulk-loaded alias target metadata, and size-prefiltered byte dedupe. Added stage timings for introspection ingestion, witness ingestion, manifest ingestion, matrix refresh, finalization, and compaction. Fixed `replay_sources()` so a relocated database cannot ingest `introspect.ndjson` as an extra witness. A fair fresh replay with 138 witnesses improved storage from **129.84s to 96.39s (-25.8%)** and total replay time from **166.23s to 127.74s (-23.1%)**, with `complete/apply_ready=true` and the same **5,220 outputs / 4,838 emitted / zero application gaps**. Two controlled `PYTHONHASHSEED=0` runs were identical (7,853 states and 27,003 usages, zero differences); earlier variant differences are therefore existing hash-seed-sensitive replay tech debt, not an optimization regression. Validation passed **448 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 2: added a crash-safe derived-storage checkpoint keyed by the run ID, introspection/witness path and SHA-256 identities, in-memory manifest, game folder, generation options, schema version, integrity-validator version, and storage-pipeline version. Exact replays skip evidence/manifest ingestion, matrix refresh, finalization, integrity checks, analysis, and compaction; changed evidence or an incomplete/mismatched marker takes the full recovery path. The marker commits only after compaction and SQLite checks succeed. On the real 138-witness benchmark with evidence already ingested, a derived rebuild took **49.01s**, while the exact checkpoint replay took **1.35s (-97.2%)** and remained `complete/apply_ready=true` with the same rendered/output counts. Validation passed **452 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 3: added an `IngestContext` bound to one connection, run ID, and source root, shared by `persist_runtime_run` across introspection and witness shards. It caches computed usage-source hashes (including missing files), definition candidates with invalidation on every definition write, site hash/upsert state, and witness existence. Supplied hashes retain precedence; shard hashes, ordinals, batch offsets, and transaction boundaries are unchanged. Any exception invalidates the context so rolled-back lookups cannot be reused. On the real 27,682-record introspection shard, the in-memory cProfile run improved from **43.825s to 35.897s (-18.1%)**, source-hash work fell from **21.782s to 1.685s**, and definition matching fell from **2.541s to 0.361s**. Cached versus forced-uncached ingestion produced identical stats and digests for every non-`runs` table, with clean SQLite integrity/foreign keys. Rollback/resume matched uninterrupted table contents. Validation passed **456 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 4: buffered `state_sites` and `state_sources` parameters in `IngestContext` and flushed them with `executemany` inside each existing record-batch transaction before advancing `ingest_sources.byte_offset`. Parent states and sites are still written first; duplicate conflict rules are unchanged. Buffers clear after writes and on context invalidation, so failed batches cannot carry links into resume. The real introspection-shard profile improved from **35.897s to 19.503s (-45.7%)**, or **43.825s to 19.503s (-55.5%)** from the original uncached baseline; individual SQLite `execute` calls fell from **194,904 to 124,148**. Real ingestion at `batch_size=1` versus `100000` produced identical stats and every non-`runs` table digest matched, with clean SQLite integrity/foreign keys. Parametrized rollback tests cover both committed earlier batches and pending-link rollback, and duplicate-link tests preserve conflict behavior. Validation passed **458 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 5: fast-pathed exact JSON scalar types, dictionaries, and exact lists/tuples in storage `canonical_json`, while retaining the original `Mapping`, subclass, set, tuple, and `Path` fallback semantics. The real introspection-shard profile improved from **19.503s to 14.794s (-24.2%)**, bringing the cumulative improvement from the original **43.825s to 14.794s (-66.2%)**. `canonical_json` time fell from **7.631s to 3.228s** and total profiled function calls from about **41.5M to 17.7M**. A regression compares extended-value output against the previous recursive implementation; the full real shard also produced identical stats and every non-`runs` table digest under both implementations, with clean SQLite integrity/foreign keys. Validation passed **459 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 6: batched parent `states` and `definition_usages` rows with `executemany`, while keeping definitions and sites immediate for lookup/foreign-key semantics. Definition/usage ordinals now initialize from `COUNT(*)` once per record type per batch and advance in record order, rather than querying for every record; buffers remain transaction-local and rollback-invalidated. The real profile improved from **14.794s to 14.095s (-4.7%)**, bringing the cumulative improvement from **43.825s to 14.095s (-67.8%)**. Individual SQLite `execute` calls fell from **124,148 to 62,882** and their profiled time from **7.963s to 1.053s**. A trace regression proves one ordinal initialization per type per batch. Real batch-size-1 versus 100000 ingestion produced identical stats and every non-`runs` table digest matched, with clean SQLite integrity/foreign keys. Validation passed **460 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-17 optimization slice 7: prepared usage-independent matrix state collections once per definition instead of rebuilding `dispatch_state_rows`, `registry_base`, and `rendered` for every usage. Unreachable matches now reuse the already-filtered invalid matches. This removed about **52M profiled function calls**, including **8.84M** repeated GUI-empty checks, and improved the real production-run matrix profile from **44.385s to 22.043s (-50.3%)**. The before/after public-matrix digest, including dispatch and same-site evidence, was identical (`376a548ccb8a12ea8fbbc1c3d0de4bc3af979c9b419a80fba9c8cdd64382e12b`), with 10,501 covered, zero blocked, 281 GUI-filtered, 15,962 nonvisual, and clean SQLite checks. Validation passed **460 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-18 optimization slice 8: indexed invalid, rendered, and unknown matrix match candidates by source line once per definition. States with multiple provenance lines are indexed once per distinct line, original per-line ordering is preserved, and the full label/source `_matches_usage` predicate still runs on every candidate. This reduced the production matrix profile from **22.043s to 6.260s (-71.6%)**, or **44.385s to 6.260s (-85.9%)** from the original baseline. The before/after public-matrix digest remained exactly `376a548ccb8a12ea8fbbc1c3d0de4bc3af979c9b419a80fba9c8cdd64382e12b`, with unchanged coverage and clean SQLite checks. Validation passed **460 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-18 optimization slice 9: added a cached path-boundary suffix index for component resolution, preserving the original full-scan candidates and custom-index behavior. Replaced the `Path.rglob` file census with a symlink-compatible `os.scandir` walk that carries relative prefixes instead of calling `Path.relative_to()` per file. Three alternating comparisons produced exactly the same **19,199-file** index; in the final comparison `rglob` took **1.096s, 1.155s, 1.073s** versus **0.072s, 0.070s, 0.067s**. The production matrix profile improved from **6.260s to 3.137s (-49.9%)**, or **44.385s to 3.137s (-92.9%)** overall; direct path resolution fell from **3.569s to 0.456s**. The complete public-matrix digest remained `376a548ccb8a12ea8fbbc1c3d0de4bc3af979c9b419a80fba9c8cdd64382e12b`, with clean SQLite checks. Resolver parity covers exact, archive-suffixed, ambiguous, and missing paths. Validation passed **461 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-18 optimization slice 10: optimized cold introspection's existing static/repeated work without changing exploration semantics. Full-store carry serialization is now computed once per screen-record invocation, duplicate screen actions return before guard-inheritance scans, and persistent guard references are cached as immutable tuples. Hook version is `v11.7-static-hotspots`. Matched cold runs used `PYTHONHASHSEED=0`, `RENPY_EXPORT_PROFILE=1`, fresh isolated output/cache roots, and unchanged budgets/caps. Host duration improved from **639.41s to 605.49s (-5.3%)**, hook duration from **594.23s to 562.52s (-5.3%)**, walk from **488.07s to 464.28s (-4.9%)**, and screen resolution from **43.65s to 38.44s (-11.9%)**. Walk steps/enqueued/sites, carried seeds/caps/rejections, queue maxima, VM sizes, and all coverage flags matched exactly. Raw non-meta differences were only object addresses in `grounded_by.action` debug strings; the ordered address-normalized digest was identical (`57689b93302a2816fdf10c4d04897dc22bd8a9b25913aadced3154b1352de310`). Validation passed **462 host tests**, **88 engine-backed integration tests**, Ruff, and mypy; 18 engine-gated tests remained skipped in the host run.
- 2026-12-18 optimization slice 11: cached per-AST-node assignment plans and static trail atoms in hook `v11.8-static-assignment`. Only grammar-proven literals are pre-evaluated; aliases, compound/opaque assignments, and bounded random candidates still resolve per path. Nodes with no actionable assignments produce empty plans, and cache entries retain/check node identity. The matched candidate improved host duration from **605.49s to 600.43s (-0.8%)**, hook duration from **562.52s to 555.94s (-1.2%)**, and walk from **464.28s to 456.74s (-1.6%)**, while peak RSS fell from **9,234.1MB to 9,187.0MB**. All exploration/cap counters matched. The only semantic difference was the game's wall-clock `day` override changing from 17 to 18 between runs (`patReward.rpy` uses `time.localtime()`); after normalizing object addresses and that documented volatile field, the ordered non-meta digest was identical (`8e4c0c2a7a088d5293c41fb22943fb039c9d45412556cb689d60186ee914ef27`). Cumulative cold host improvement from the original 639.41s baseline is **6.1%**. Validation passed **464 host tests**, **88 engine-backed integration tests**, Ruff, and mypy; 18 engine-gated tests remained skipped in the host run.
- 2026-12-20 character-association derivation activated: the dormant association subsystem (`associate/`) is now wired into the runtime pipeline. After storage ingest, `derive_character_associations` walks the shard's executed usage records and populates `composite_characters` with an honest confidence cascade — **verified** (executed say site whose resolved speaker is the character and whose say tag equals the definition's tag: the speaker's own sprite), **execution-grounded** (say played while the definition was displayed; co-display context approximated from executed `show`/`scene`/`hide` sites in per-file script order, `role="supporting"`, never ownership), **inferred** (unique boundary-safe tag convention — `peXS6`→`pe`, `katB` matches `kat` never `ka` — for definitions without verified evidence), **manual** (`association_reviews` for ambiguous conventions such as the shared `sc` tag of Captain/Scarlet, and unresolvable speakers; narrator lines never associate). The derivation reads sites only — the linear `scene_instances`/`dialogues` timeline stays reserved for the explorer capture path (`apply_scene_events` demands true engine-ordered events the introspection shard does not carry). Failures degrade to `summary["association"]["ok"]=false` instead of failing the run; coverage is printed per run (`Character associations: N links / M definitions …`). Regression tests cover the full cascade, idempotent re-derivation, and end-to-end runtime wiring (verified own-sprite link + grounded co-occurrence link in one run). The first real-data run exposed a persistence bug the same-connection tests had missed: `resolve_speaker`'s bare review INSERTs opened an implicit outer transaction, turning every nested `transaction()` into a savepoint so `close()` rolled all derivation writes back — the derivation now runs as one atomic transaction and both persistence-sensitive tests verify from a fresh readonly connection. Say-tag disambiguation completed the cascade: ambiguous or unknown speaker aliases are resolved when the say site's hook-recorded image tag matches exactly one character (Captain's `ca` variable collision with Carmen resolves via his `sc` say tag), while tags shared by several candidates (Captain/Scarlet on `sc`) remain explicit reviews. On the real isolated-candidate shard (26,996 usages / 18,227 say sites) the derivation takes **0.4s** and persists **1,903 links across 333 definitions** (20 verified / 1,723 execution-grounded / 160 inferred) with 106 honest reviews, up from 0 stored links; Captain gains 59 evidence-backed links and Carmen 20, Scarlet stays review-bound. Validation passed **524 host tests**, Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-20 production association runs and the carried-cap cost curve: three live-game runs (all `--no-clean`, warm mode, engine re-run on the v11.9 hook) persisted character associations into the production DB while probing the exploration caps. Associations stayed stable across runs (**~2,087-2,094 links / 366 definitions**: 20 verified, ~1,907-1,914 execution-grounded, 160 inferred, 106 reviews), confirming the derivation is evidence-driven rather than budget-driven. The cap curve, however, is super-linear and does not converge by raising: SITE_CAP 12→64→192 with TOTAL_CAP 16k→64k→128k gave seeds 16,000→39,485→66,109, per-site cap hits 1,176→505→205, walk steps 3.38M→6.22M→8.01M, and introspection 783s→1,454s→4,010s — the tail keeps expanding with the budget. `giXS1` (the DnD interaction screen) absorbs whatever it is given: exactly at the 1,024 `SCREEN_STATE_CAP`, then exactly at 2,048 with 1 state over the 12,000 `STATE_BUDGET` — its combinatorial demand tracks the carried seeds. Conclusion: the carried/screen caps are functioning **design guards** against an effectively unbounded symbolic exploration, not tunables to zero; full frontier exhaustion needs a seeding/exploration design change (smarter carried-claim pruning), not larger caps. Production runs kept: the old `composite-ac54e725fa0fa728` remains the complete/apply-ready run (pre-v11.9 evidence), and three partial v11.9 runs carry the newer states, associations, and honest coverage verdicts. The CLI empty-`[ERROR]` line (deliberate `typer.Exit` swallowed and re-printed by the broad `except`) was fixed with a regression test; **525 host tests** passed, Ruff and mypy clean.
- 2026-12-19 unconsumed-definition skip made default-on with config override, then completed to full static closure: a consumption-closure scan over the parsed script corpus classified all **304 no-usage definitions** of the production run — **88** are displayed in source but the bounded walk never executed the site, **86** are referenced by screen `add` statements, **66** are components/aliases of used composites, and only **64** (one-shot minigame sprites, nav buttons, unused emote/background variants) have **no consumption path of any kind**; those 64 planned 65 states and rendered **0 outputs** in both runs, so the skip removes planning noise without changing any output. The existing execution/dependency pruner is now (1) flag-gated via the new `render_unused` config key (default `false` = prune; `true` renders unconsumed definitions anyway), (2) extended to the **static fallback pipeline**, which previously rendered every parsed image and could emit orphans, and (3) made tolerant of static records without `states`. The static path prunes before any render work, preserving gui-filter statuses. After review, the closure was completed: the new `converter.composite.consumption` scanner extracts display targets (`show`/`scene`/`show expression`, `renpy.show`/`renpy.scene`), screen statements (`show screen`/`call screen`/`use`), and screen `add` targets from the parsed corpus; the pruner treats them as consumption roots in BOTH pipelines, so statically displayed and screen-referenced definitions (the 88 + 86 buckets) now receive composites and script application can replace them at those sites too. The scanner is statement-shaped only — dialogue mentions and comments are never evidence. Reports: `definition_usage_closure.json/.csv`. Validation passed **520 host tests** (5 new: consumption scanner ×2, static-roots pruner unit, static default-skip + override, runtime prune gate + override), Ruff, and mypy; 18 engine-gated tests remained skipped.
- 2026-12-18 action-availability repair and asset-closure sweep: hook `v11.9-inventory-guards` now splits top-level guard conjunctions and ignores only nonvisual inventory thresholds such as `potionWhoreMakeup >= 1`; contradictory visual terms and thresholds over rendering dimensions still veto the action. Target-state exports project out nonrendering side effects, so a fresh-default potion click cannot export `potionWhoreMakeup=-1`. Two real cold runs matched the baseline's exploration counters exactly (3,448,810 enqueued, 3,379,652 steps, 89,164 walk sites, 6,493 screen sites) and planned **309 makeup, 149 condom, and 13 enhancement states** without losing any baseline visual state or changing any of the 26,996 usage records. Since symbolic action states still require live witnesses, 13 replay targets were captured with explicit `makeupPotionActive=true` preconditions; the witness-backed isolated render emitted **22 `makeupBasic.png` states as 16 unique WebPs across eight screens**, and 10 matched base/makeup pairs all had nonzero pixel-difference bounding boxes. A separate per-asset sweep of all **7,300 archive `bgs`/`chars`/`xxx` files** and **5,963 literal source-referenced assets** classified every referenced file with source/runtime evidence and ended at **zero unexplained assets**; 1,337 archive files had no literal nonarchive `.rpy` reference and are listed separately. The two missing-sibling errors remain the known `hazB` `eyesClosed.png` art gap. Validation passed **515 host tests**, **88 engine-backed integration tests**, Ruff, and mypy.
- Behavioral tests: **443 host tests passed, 18 opt-in engine tests skipped**; `mise run test-integration` passed **88 engine-backed tests**. `ruff check` and `mypy src/` clean.
- SQLite substitution matrix v2: exact usage/state links, manifest ingestion including host-planned base states, integrity validation before mapping, same-site evidence, definition dispatch, direct-file handling, native-text and attribute-free Say classification, and GUI filtering. The latest witness-grounded dry matrix has **2,080 blocked usages** after exact-visual output aliases, empty-definition classification, partial screen dimensions, complete Say-with-attributes dispatch, GUI-only/direct-file policies, and native incomplete-scene retention. Manifest ingestion now admits unmatched playthrough states, normalizes rendered paths to game sources, and skips playthrough states byte-deduped to a rendered raw state. Valid empty zero-states no longer veto a real playthrough dispatch. Grounded visual twins plus bounded same-site execution aliases reduce finalization's unresolved/unsupported states to **26** (from 69); invalid-incomplete states are down from 48 to 21, while explicitly invalid-unreachable branches remain nonvisual no-ops. No apply-ready claim.
- Reachability hardening: symbolic widget-action expansions (`grounded_by`) are search hints, not execution evidence. They are now `unsupported` and cannot enter rendering, cache/dedupe, or substitution unless an actual playthrough witness covers the state. The `arXS2` regression suppresses a speculative `arXS2Plr=False` composite while preserving its playthrough-witnessed twin; 1,269 previously rendered action-derived states are removed from eligibility on regeneration. This prevents speculative action/cartesian combinations from being treated as game-used composites.
- Downstream `apply` foundation: typed substitution records, matrix refresh/validation, output-existence checks, direct image/site emitters preserving placement and transitions, and idempotent single-line show/scene rewriting with atomic writes and backups.
- Execution-grounded finalization closure: witness aliases now use their recorded dispatch values without changing source-state integrity; GUI-empty, unresolved, and unreachable states no longer veto valid dispatch. Duplicate-name usages bind by statement-compatible kind; playthrough-only definitions are ingested from manifest evidence. Evidenced `__base` states are explicit fallbacks, conflicting global attribute dispatch and unsafe screen extraction become explicit native retention, and carried-cap frontier checks are shared with application dispatch. The final runtime run replayed **865 states from 114 shards** and rendered **7,539 states across 588 composites with zero errors** (introspection 719.76 s, render 126.00 s, total 866.60 s). The final SQLite matrix has **10,407 covered, 281 GUI-filtered, 15,959 native/nonvisual, and 0 blocked usages**; `finalize_run` returned `complete` / `apply_ready=true`. The application dry-run planned 160 source results and **160 generated dispatches**, left **20,711 usages unchanged**, and returned `apply_ready=true`, zero blockers, `written=false` (application ID `34e6be4591bce672a5e3e2c6c74f3c8a361813ec16b45ac2fba2b1daae99793f`).
- Manifest identity normalization treats missing assumptions, dimensions, and overrides as empty equivalents. GUI-only outcomes cover stripped components, nested GUI-filtered parts, and GUI navigation controls; proven direct files and art guards remain direct-file outputs rather than fabricated composites or missing-output blockers. Native scene-overlay animations use `scene-group` retention with representative frames as provenance only. Matrix analysis caches provenance and dispatch decisions, reducing a 205-second profiled refresh to about 20 seconds on the regenerated run.
- Variable-only definition dispatch emits exact Ren'Py `DynamicDisplayable` callbacks with no default fallback. It requires a complete run, exhausted frontiers, consistent symbolic dimensions, and valid rendered outputs for every discovered state. Attribute-bearing definitions remain explicit blockers until their dedicated adapter is implemented.
- Static and combined attribute dispatch canonicalizes attribute order/duplicates, retains Ren'Py's cumulative `_choose_attributes` resolution, and maps original or unknown outcomes to explicit errors instead of original/base fallbacks. Dimensions are exact per canonical attribute set, with no cross-product or default fallback. Real-runtime tests verify static and variable-driven selection plus unknown-state failures; sparse/inconsistent grounding and explicit non-master-layer usage remain blocked.
- Runtime export now records every condition variable's effective value during actual engine layer evaluation, including unassigned defaults, for default/attribute/site/unobserved states. Pixel-identical states retain distinct symbolic dispatch inputs. Playthrough capture snapshots at Say commit boundaries and resolved `ScreenDisplayable.update` boundaries, includes transient screens and ImageButton assets, applies per-target store preconditions at the target label, and records those preconditions in shard metadata. Sequential multi-label witnesses use independent shards, repeated `--target-label` flags, explicit `--target-set LABEL:NAME=JSON_VALUE` inputs, and `--playthrough-shard` replay without recapture. Real witnesses covered 20 targeted labels plus the `q21Skip1` 150-token precondition and transient D&D/mining screens; replay merged **505 states**, and the revived render produced **7,185 states across 550 composites with zero render errors**. Visual keys normalize semantic group/attribute, zorder numbers, redundant identical placements, repeated source separators, and platform-native path identity while retaining zorder ordering. Full playthrough component records preserve fractional placements and anchors; native frame sequences use scene-group retention, and duplicate dispatch is allowed only for distinct source-site evidence. A bounded same-file/same-attribute witness within 12 source lines can also ground an unresolved state without borrowing a distant sibling's output. All **28 unresolved-review states now have real playthrough links**; art gaps fell from 109 to 90.
- Interactive screen foundation: static/dynamic background wrappers retain the original public signature and a parameter-free internal screen inherits its scope through `use`. Conservative source-body extraction removes root/control-flow artwork while retaining buttons, text, timers, keymaps, and actions; mixed-layout artwork is an explicit blocker. Real-source extraction passed for `ghXS1`, `drag_sample`, and `interactUI`. Single-screen whole-source replacement is idempotent, leaves call/show sites unchanged, writes atomically with backups, and generated source passes a real Ren'Py compile in an isolated project. Real SDL tests verify imagebutton hover/click, call-screen return values, and timers. Non-uniform screen dimensions use non-empty conditions, most-specific-first evaluation, and explicit zero/multiple-match errors; a real `lakeShop`-style fixture verifies exact background selection. Full-game witness and interaction replay remain pending.
- Multi-file application coordinator: groups direct-site edits, emits each definition dispatch once with high-priority image replacement, applies each screen wrapper once, validates target outputs, and refuses every write when any blocker remains. Say-with-attributes keeps dialogue statements intact and uses the complete definition dispatcher through Ren'Py's native `renpy.show` path. Exact-visual aliases let valid output-less states use a rendered/cached target only within the same definition and visual key, with target provenance retained. Conflicting visuals remain blocked. Empty definitions with no assets, image references, guards, or state components are `non-visual-noop`, not GUI-filtered. Host tests cover atomic backups and idempotence; the real legacy-matrix dry run refused writes as required.
- Application reports (schema v4): stable dry-run/written identities, readiness/write status, blockers, unchanged usages, source hashes/edits, and generated source content are persisted atomically in SQLite. Repeated dry-runs upsert rather than duplicate. `python -m converter.composite.apply` defaults to dry-run, refuses writes to configured live folders, and optionally compiles a written clean copy. Ingestion and application both hash raw source bytes (including CRLF differences); any recorded hash mismatch refuses every application write. Final expanded-run dry-run contains only matrix/incomplete-exploration blockers and no unsupported applicator strategy.
- Character/alias registry: reserved narrator, conservative alias resolution, unresolved/ambiguous review records, and multi-character composite links. Real registry dry pass: **82 resolved aliases**, 0 unresolved/ambiguous aliases. Scene/dialogue model: execution-indexed scene instances, speaker resolution, narrator, deterministic maximum-three dialogue selection, and an execution-event timeline that does not carry scenes across changes. Explorer capture now emits actual scene/Say NDJSON with source sites and speakers; SQLite ingestion is idempotent and review-first. The real slice emitted 18 Say events. Schema v5 scene groups retain every evidenced definition; real ingestion produced 3 scenes/2 groups, associated all 18 dialogues, selected three representatives, and left only one unresolved-alias review.
- Real-shard dry check with the new validator: **22 supplied bad states** would now be non-rendered — `ghXS1` 4, `ghXS2` 16, `q1cg3` 1, and the cross-branch `giXS1` chimera 1. Full runtime introspection completed in **817.0 s** with 642 definitions, 26,770 usages, 35 characters, and 2 recorded errors. The first full render produced 3,676 states across 329 composites with zero render errors, but 50,212 states were truncated and walk/carry budgets were hit. The expanded 5,274.26 s introspection produced 9,060 states across 518 composites with zero render errors and zero worker errors, but still hit walk-step and 129 per-site carry caps. Additional states did not materially reduce the remaining 2,135 blockers, which are dominated by unresolved values and invalid/incomplete states rather than output-generation budgets. Application remains blocked.
- Real-shard SQLite dry ingest: 642 definitions, 6,810 states, 26,906 usages, 35 characters, 2 errors, and 1 coverage frontier in **39.5 s**; database/foreign-key checks passed. This is a foundation measurement, not an optimized ingestion benchmark.

Still in progress / gated:

- Ren'Py checkpoint spike verdict: **runtime GO for bounded scope** (§11).
- Phase 2 vertical slice verdict: **GO** — natural `start` → first `interactUI` → one hit-tested action → exact decision checkpoint restore → clean-start witness replay. Execution/visual keys match; replay verified. This remains a single-route proof, not a game-coverage claim.
- Explorer implementation details proven on the real game: 1.5× physical/virtual mouse-coordinate scaling, periodic-safe widget focus handling, explicit phase advancement before Jump/Call exceptions, and the differential-tested `renpy.run+sdl` fast path for control-transfer actions.
- Full engine execution of the rewritten pipeline to validate the 22 supplied-class states in real artifacts. The carried-total cap now records 20 target labels; all 20 have exhausted target-witness checkpoints, so finalization no longer reports an open frontier.
- SQLite dual-read parity against the real shard, public substitution matrix, and downstream applicator.
- Full-game multi-definition scene-group coverage and association review resolution.
- Engine provider implementation and any performance/parallelization work.

## 1. Executive decision

The current package is substantially better than the earlier audit baseline, but it is **not fully complete** and its cold exploration remains expensive. The latest artifact explicitly reports `coverage_partial: true`; the default CLI can still exit successfully with that status.

The recommended direction is a **hybrid architecture**:

- retain a cheap static/runtime index for definitions, labels, sites, assets, and action discovery;
- evaluate a new **engine-executed, checkpointed explorer** that treats Ren'Py—not our abstract interpreter—as the authority for conditions, store changes, screen actions, and displayable resolution;
- give every verified rendered state an execution **witness**;
- retain the existing abstract walker as an explicitly best-effort `survey` provider until the new provider passes correctness, completeness, performance, and memory gates;
- keep merge, GUI classification, rendering, caching, and manifests behind a shared provider boundary;
- target an **apply-ready SQLite substitution matrix** and verified `.rpy` rewrite, not merely a directory of images;
- provide many-to-many character/alias association and execution-grounded scene dialogue context, with unresolved cases isolated for manual review.

The local Ren'Py 8.3.2 source survey gives a **conditional GO for a bounded spike**, not a migration GO. The engine contains the required execution, rendering, action, and serialization machinery, but there is **no supported cheap, arbitrary in-process checkpoint/restore API**. `renpy.rollback` is destructive backward navigation, not a sibling-DFS facility. `renpy.loadsave` plus the rollback log can be adapted into in-memory snapshots, but restoration resets stores and restarts context by exception; its cost and game-specific fidelity remain unmeasured.

This is **not yet a claim that engine exploration is faster or that unbounded game coverage is possible**. A full rewrite should begin only after the gates in §9 pass. If the engine approach is exact but slower, it may still become an optional `verified` mode while the optimized abstract pipeline remains the fast `survey` mode.

### Absolute completeness is not a valid promise

Arbitrary Ren'Py games can execute arbitrary Python, read external state, accept unbounded input, use wall-clock time, or create unbounded states. The implementable guarantee is:

> Explore every enabled action and every declared random/input alternative under a versioned, finite exploration model; emit a witness for each exported state; and report `complete` only when no frontier, cap, unsupported action, capture error, or unresolved external dependency remains.

Anything outside that model must make the run explicitly partial. Continuous animation-frame enumeration is out of scope for static composites; the animation policy must be declared in the model.

---

## 2. Current measured baseline

### 2.1 Latest artifact facts

From `src/renpy_game/game/composites/reports/summary.json` and the current shards:

| Metric | Current value |
|---|---:|
| Total pipeline | 1,122.54 s |
| Introspection | 1,047.59 s |
| Program walk inside worker | 710.20 s |
| Screen phase | 116.55 s |
| Playthrough | 54.74 s |
| Render | 10.81 s |
| Merge / manifests | 1.59 / 0.28 s |
| Rendered states | 6,723 |
| Render errors | 0 |
| Raw unresolved states | 94 |
| Walk steps / enqueues | 3,380,632 / 3,449,937 |
| Peak worker RSS | about 9.2 GB |
| Carried seeds | 16,000 — global cap exhausted |
| Carried per-site cap hits | 1,176 |
| Coverage | **partial** |
| Playthrough | 34 captured states, 32 additions, 0 errors |

The playthrough shard contains 141 `screen_action` records; 88 hit the 24-candidate collection limit. This is additional evidence that capture health is not action-space completeness.

The 10.81-second render stage is **not a cold-render benchmark**: persistent render caching is active.

The project analysis also documents a fully warm run of **20.2 seconds**, including a 0.30-second introspection-cache hit and 6,191 render-cache hits. Any replacement must preserve equivalent warm-run behavior. “Faster than the old cold walk” is not sufficient.

### 2.2 Changes that have landed — do not reimplement them as new proposals

- Playthrough state initialization is fixed and an opt-in real-engine smoke test exists.
- All-unresolved worker results no longer fall through to fabricated registry-default renders.
- Say paths install their state before attribute mutation.
- Carried caps now contribute to shard/summary partial status.
- Parity has exact-dimension, silhouette, coverage, and negative-control checks.
- `zoom_y` reaches the runtime renderer.
- Trails are bounded to 14; processed queue prefixes are released.
- Condition evaluation projects condition-relevant variables.
- Carried discovery has label indexing and projection/guard caches.
- Incremental/Zobrist state fingerprinting replaced repeated full-store canonicalization.
- Introspection and render content caches exist.
- Playthrough ambient throttling occurs earlier and duplicate per-tick snapshots were removed.
- `validation/compare_shards.py` provides an ordered-state semantic diff.

### 2.3 Remaining shared issues to fix before using output as a migration oracle

1. **Cache identity can be stale.** `runtime_export.py` still uses manual `HOOK_VERSION = "v11.6-art-gaps"`; the introspection cache keys on that string rather than the actual hook content. Use a digest of the complete generated hook plus semantic inputs.
2. **Visual identity still diverges.** Runtime/merge fingerprints sort components despite significant equal-zorder order; screen dedupe omits transforms; playthrough drops anchors/`zoom_y` and omits fields from its fingerprint.
3. **Pre-render dedupe is not status-safe.** A failed canonical render can leave duplicates marked rendered against a missing output.
4. **Cumulative attributes are lost downstream.** Raw usages contain them, but `map_usages` and `usage_index` drop them.
5. **Coverage accounting still has holes.** Screen cap/budget conditions and walk-driver errors are not handled consistently; some global truncation counters do not read the per-image stats. The CLI lacks a general `--require-complete` failure mode.
6. **Playthrough health is not route completeness.** `ok` means “some states captured,” not “route exhausted.” Its final metadata also reports zero states because the counter is not incremented.
7. **Parity has bypasses.** `PROBE-CLIPPED` can bypass silhouette/coverage failure, and an empty engine directory can return success.
8. **Action-`If` simulation remains unfaithful in survey mode.** True/false alternatives are merged, and transition dedupe omits guard/action identity.
9. **Summary wording needs care.** `states_with_missing_components: 0` does not mean no missing references exist; skipped missing-component states remain in the review file.
10. **Confirmed incomplete outputs are still published.** Four `ghXS1` states render with `Body=1` and `Head=0`, including the user-supplied body-only image. Their source is `journalPhotoView`, which sets only `ghXS1Body`; the original scene sets `Head=1`, `Eyes=1`, and `Brow=1` (`camp.rpy:2299-2304`). All five head assets plus eyes/brow assets resolve and exist. The recent Body=1 validation was therefore too narrow, and the current `art_gaps` detector misses zero/out-of-domain dimensions. These are carried-state/integrity failures, not missing game art.
11. **Character/scene association needs a richer model.** Current ownership is largely one folder character per composite, while scene building sorts usages lexically and can carry scene state across labels/branches. Downstream needs multiple associated characters, explicit aliases/confidence/evidence, execution-grounded dialogue intervals, narrator handling, and review queues.

### 2.4 Checks run for this plan

- `mise run test`: **196 passed, 1 skipped** (the opt-in engine smoke test).
- `uv run ruff check`: passed.
- `uv run mypy src/`: passed.

These are useful host-level checks, not proof of runtime exploration correctness.

### 2.5 User-supplied regression pack

The six supplied cases (including the earlier `ghXS1` image) prove that visual defects need different remedies. None has missing required source art.

| Case | Verified classification | Required outcome |
|---|---|---|
| `ghXS1 Body=1 / Head=0` | Carried/default fragment from `journalPhotoView`; full scene initializes Head/Eyes/Brow | Suppress all four headless variants unless actual carry grounds a valid head; never guess one |
| `giXS1 EmmaOutfit=0 / Frame3=3` at `emGibblySex:1440` | **Cross-branch chimera**: second-meeting state carries PlayerBody/Cock/Frame3 from the incompatible third-meeting branch | Reject the state and correct branch provenance; preserve real third-meeting Frame3 and legitimate Frame2 states |
| `ghXS2 Body=0 / Head=1` | **Reachable default journal fragment**, not a chimera: the journal starts at Body=0 and the real head button changes Head 0→1 | Suppress as `invalid-incomplete` standalone character art; do not insert Body or call it unreachable |
| `giXS1Makeup` | **Legitimate nested, currently dormant overlay** with no direct usage; sparse alpha is intentional | Keep components/`part_of` for parents, but no main standalone output; dormancy is not corruption |
| `q1cg3 Legs/Eyes/Mouth/Brow=0` | **Script-faithful intermediate reset fragment** at `quests.rpy:6541`, not an invented state | Suppress as non-standalone partial character under the user's delivery policy; keep full-state substitution and audit provenance |
| `riverFX` | **Valid direct transparent animated overlay** with three frames at 0.55 s plus `repeat`; static first frame is not the full animation or full river scene | Preserve animated overlay or capture the full `bgRiver + riverFX + riverWiggleFX + bgRiverRocky` scene at synchronized engine timepoints; never stack frames, independently cross-product animations, or call one frame the complete scene |

Important distinctions:

- `giXS1` needs **reachability/provenance repair**, not merely visual filtering.
- `ghXS2` and `q1cg3` may be genuine game/replay states; suppressing them is a **delivery-integrity policy**, not a claim that the engine cannot show them.
- `giXS1Makeup` is an **output-role** problem, not bad pixels.
- `riverFX` is an **animation and scene-composition** problem, not a transparency problem.
- The current `usage_index` already selects full states for the flagged `ghXS2` and `q1cg3` sites, so standalone inventory and downstream substitution must be validated separately.

---

## 3. Feasibility survey and remaining unknowns

### 3.1 What is already proven by the current package

- The exact staged engine can be launched through its own launcher with a temporary hook.
- Statement/interaction callbacks can advance dialogue, select choices, invoke screen actions, and capture real showing tags.
- The engine can resolve displayables and `render_to_file` works, subject to the documented window-surface clipping limitation for oversized content.
- NDJSON streaming, archive isolation, worker lifecycle, and cache infrastructure work.
- A real playthrough recently captured 34 states, proving the live-capture path is viable.

### 3.2 Exact local-engine source findings

This was a static source survey of the bundled engine, not a runtime round-trip. `[R]` below means `src/renpy_game/CampMourningWood-0.25.0.1-pc`.

| Concern | Verified finding |
|---|---|
| Checkpoint payload | `renpy.game.log.freeze()` obtains store roots and `renpy.loadsave.dump((roots, renpy.game.log), buffer)` can create an in-memory payload. See `[R]/renpy/rollback.py:1063-1080` and `[R]/renpy/loadsave.py:380-417`. |
| Context/store coverage | Rollback roots plus `Context.rollback_copy` cover changed stores, current statement, call/dynamic stacks, and scene lists. See `rollback.py:598-670` and `execution.py:231-250`, `762-785`. This is a plausible semantic checkpoint basis. |
| Restore behavior | `loads` + `log.unfreeze(roots, label=...)` resets clean stores, restores roots, rolls back, then raises `RestartContext`/`RestartTopContext`; it does not return to the caller. See `rollback.py:1036-1061`, `1088-1135`. Restoration needs an explorer after-load label in the normal engine loop. |
| Why not `renpy.rollback` | It destructively pops log entries, is bounded by rollback configuration/barriers, and restarts context. It is backward user navigation, not arbitrary sibling restoration. See `rollback.py:558-565`, `903-955`, `984-996`. |
| Persistent/session | Persistent and `seen_session` are outside the `(roots, log)` payload. Persistent is pickleable, so an auxiliary snapshot is plausible but all aliases must be restored and tested. See `persistent.py:39-48`, `main.py:486-526`, `game.py:66-67`. |
| RNG | Ordinary rollback pushes back `DetRandom` values, but forced load resets its RNG and clears forward values. Snapshot `renpy.rollback.rng.getstate()` and its stack, plus ordinary Python `random.getstate()` where used. See `revertable.py:630-662` and `rollback.py:1014-1017`. |
| Screen/render state | `ScreenDisplayable` excludes widget trees/caches and DynamicDisplayable excludes its child from saving; screens re-evaluate after load. A checkpoint is not an exact GPU/frame/widget snapshot. See `display/screen.py:305-360` and `display/layout.py:1584-1593`. |
| Other omissions | `NoRollback` objects, module globals, files/sockets/OS state, focus/transient input, sound playback, and exact animation time are outside normal save fidelity. These require auxiliary handling or an explicit unsupported/partial result. |
| Statement/frame hooks | `config.statement_callbacks`, `line_log_callbacks`, interaction callbacks, and periodic callbacks exist. Interaction callbacks run before scene computation; authoritative action enumeration should occur after a new rendered frame. See `execution.py:95-104`, `547-599` and `display/core.py:2481-2545`, `2744-2767`, `3084-3102`. |
| Enabled actions | Post-draw `renpy.display.focus.focus_list` contains widget/argument/geometry/screen. Sensitive buttons receive `.clicked`; use `focus_at_point` for occlusion/topmost hit verification. See `display/focus.py:87-107`, `294-324`, `display/behavior.py:478-496`, `1042-1089`, and `test/testfocus.py:125-140`. |
| Action invocation | `renpy.run` handles lists and direct actions, but bypasses real hover, mouse position, masking, keymap, drag/drop, and custom-displayable behavior. Canonical edges should use real SDL mouse/key/input events through the normal loop; direct `renpy.run` is only a differential-tested fast path. See `display/behavior.py:374-401`, `display/core.py:3272-3286`, and `test/testmouse.py:47-99`. |
| Rendering | `renpy.render_to_file` requires display startup and an interaction. `renpy.game.interface.surftree` is the already-built frame candidate and avoids another dynamic update; runtime-test it before relying on it. See `exports/displayexports.py:1467-1506` and `display/core.py:1373-1404`. |
| Save isolation | Pass a unique `--savedir` at launch; `args.savedir` is applied before persistent initialization. The existing init-time `renpy.config.savedir` override is too late for initial persistent reads. See `main.py:486-498`. |
| Headless/workers | Dummy video has already failed for this game's live playthrough on the current Windows setup, so assume a real/virtual display until a new probe proves otherwise. Ren'Py is singleton/main-thread-oriented; use independent processes and worker runtime/save directories, not explorer threads. |

Real input fidelity is required by this game, not merely hypothetical: DnD reads mouse position (`src/renpy_game/game/dnd.rpy:1049-1055`), cleaning progression is hover-driven (`src/renpy_game/game/work.rpy:592-625`), and drag/drop callbacks mutate state (`src/renpy_game/game/cabins.rpy:1610-1696`). A design that only invokes `widget.action` is therefore not a complete explorer for the staged game.

### 3.3 Remaining runtime unknowns

The spike must still prove:

- A→B→A restoration produces identical continuation, store, scene/screen rendering, persistent state, and next random values;
- nested call/return and dynamic-variable stacks resume correctly;
- screen re-evaluation after load does not change game behavior;
- focus enumeration handles disabled, hidden, occluded, modal, and hotspot cases;
- real event replay covers a choice, mouse-position action, hover action, timer, and drag sequence;
- checkpoint size/time scaling with path depth is acceptable and restore is materially cheaper than witness replay;
- the source runtime and user's save/persistent data remain untouched.

### 3.4 Performance hypothesis, not fact

The current real playthrough took approximately 51 seconds for 424 interactions. Replaying every branch from `start` would therefore likely be slower than the abstract walk. In-memory snapshots remove disk I/O but still pay rollback completion/reachability analysis, pickling, unpickling, clean-store restoration, rollback, and context restart. Retaining the full rollback log can also make checkpoint cost grow with path depth.

The engine explorer is only a credible faster replacement if:

1. checkpoint restore avoids replaying long prefixes and is measurably cheaper than witness replay;
2. execution-state dedupe avoids repeated equivalent subtrees;
3. deterministic non-branching stretches can fast-forward without expensive image capture;
4. workers are long-lived, not one process per branch;
5. the new exploration cache provides the same warm-run benefits as the current cache.

### 3.5 Decision rule

| Spike result | Decision |
|---|---|
| Exact, repeatable, cheap checkpoints; witness replay passes; competitive vertical-slice benchmark | Continue to full verified provider |
| Exact checkpoints but slow exploration | Keep as opt-in verified mode; optimize abstract survey separately |
| Checkpoints omit state or diverge on real scenes | Do not replace survey; use engine only for validation/capture |
| Enabled actions cannot be enumerated reliably | Stop the completeness migration and report the unsupported action classes |

---

## 4. Required contracts

### 4.1 State faithfulness

Every `verified` rendered state must have:

- a stable definition ID, not just a display name;
- a shortest known witness from the declared new-game initial state;
- engine-resolved ordered components and all visual transform fields;
- an execution checkpoint/model identity;
- provenance for script sites and the final action;
- explicit component coverage if a custom displayable cannot be decomposed.

No `registry-default`, defaults-only, fresh-label, or guessed-carried state may be labelled verified. Unreached registry definitions may remain non-rendered `registry-only` records. Unobserved combinations remain a separate opt-in product.

### 4.1.1 Exportable-state integrity

**Reachability and engine resolution are not enough.** A witness can prove that a state occurs; it cannot prove that the state is a useful, structurally complete composite. The exporter must apply a separate integrity policy before a state is rendered, cached, or used as a dedupe canonical.

| Classification | Meaning | Output policy |
|---|---|---|
| `valid` | Every required visual group is satisfied and every selected source resolves | Render normally |
| `game-missing` | A required branch was selected, but its referenced source asset is genuinely absent from the shipped game | Partial render is allowed only with the missing source and group recorded; never call it fully complete |
| `invalid-unreachable` | Variable/layer provenance combines mutually exclusive paths or otherwise lacks a feasible execution witness, even if the resulting image looks complete | **Do not render.** Correct exploration/provenance rather than hiding the problem with a visual heuristic |
| `invalid-incomplete` | A required group has no selected component, its dimension is unresolved/default-guessed, or its value is outside the valid covered domain | **Do not render.** Preserve a suppressed manifest/review record with evidence |
| `unsupported` | The engine displayable cannot be faithfully decomposed or evaluated | Use a faithful engine-render fallback or suppress explicitly; never drop layers silently |
| `filtered` | An intentional GUI/policy filter removes the state or components | Keep the declared filter decision; filtering must not accidentally produce an incomplete valid render |

Rules:

- “No layer selected” is **not** the same as “asset missing.” `ghXS1Head == 0` selects no head branch; that does not justify a body-only output when a head is required.
- `invalid-unreachable` and `invalid-incomplete` are independent. The `giXS1` inset is a visually complete but cross-branch `invalid-unreachable` state; the `ghXS2` floating-head state is reachable but `invalid-incomplete` for standalone delivery. Do not mislabel one as the other.
- Required groups can be conditional. For `ghXS1`, `Body=1` requires one valid `Head` component. Do not turn this into a universal “every zero is invalid” rule; optional overlays and intentional blank states exist.
- Derive candidate group requirements from screen/layer structure and trustworthy scene-grounded states, with explicit per-composite overrides for ambiguous cases. Do not learn requirements solely from the current corpus, which already contains bad states.
- If a required source is missing, record the selected branch, resolved path, and asset-index evidence. This is the only partial-render exception in the user's policy.
- Never repair a fragment by borrowing `Head`, `Eyes`, clothing, or other values from a different state. Correct the execution/carry witness or suppress the state.
- Preserve suppressed states in `composites.json`/the review output as `suppressed-incomplete`, with required groups, actual dimensions, source sites, and asset evidence. Do not delete them silently.
- “Complete” henceforth means **all eligible valid states plus explicit records for suppressed/game-missing states**, not every visually broken frame an approximation or game bug can produce.
- Run integrity validation after runtime resolution and again after GUI component stripping. Include validator version and integrity verdict in render/introspection cache identity and dedupe eligibility.

### 4.1.2 Standalone eligibility and temporal role

State integrity and standalone eligibility are separate decisions. A valid overlay can be a bad standalone composite.

- Classify each definition/state as `full-composite`, `scene-overlay`, `screen-part`, `animation`, or `unknown` using direct show/scene/say usages, nested `part_of` evidence, screen/ATL structure, and explicit overrides.
- A nested-only makeup/effect/component with no direct standalone usage must not appear in the main composites output merely because the recent planner produced states for it. Keep its sources in parent component manifests and mark it `part-only`/`nested-only`.
- Before suppressing a part as consumed, verify parent inclusion whenever a reachable enabled parent state exists. If no path enables the part, mark it `dormant-part`/`unreached-part` and retain its definition without treating dormancy as corruption. Reserve `orphaned-part` for a part that should be included by an eligible parent but is absent from every valid parent output; never hide a needed part while also omitting it from every parent.
- Transparent pixels and sparse geometry are not evidence of corruption. A directly shown overlay or effect can be valid. Conversely, `part_of` metadata alone does not prove that standalone output is useful.
- Animations require a declared static-export policy: representative frame with frame metadata, an explicit frame set, an animated output, or parent-only treatment. Never stack temporal alternatives and never silently call one arbitrary frame the complete animation. When several animated overlays share a scene, capture them at shared engine timepoints; do not independently cross-product their frames into unsynchronized scenes.
- Apply standalone eligibility before render/cache/dedupe. A part-only output must not become a canonical for a full parent simply because its pixels match.
- If downstream substitution requires separate part assets, place them in a distinct typed parts namespace with `standalone: false`; do not mix them into the user-facing full-composite inventory.

### 4.2 Coverage completeness

A run is complete only when all are true:

- the exploration queue/frontier is empty;
- every enabled action at every visited checkpoint was executed or proved equivalent by a validated rule;
- every declared random and input alternative was explored;
- no step/action/state/time/RSS cap fired;
- no unsupported action, dynamic external dependency, capture error, worker error, or unclassified render dependency remains;
- every verified output has a witness;
- every non-GUI visual usage has an eligible composite/substitution mapping, or the run is explicitly not apply-ready;
- the exploration model hash matches the reported artifacts.

Exploration coverage, render completeness, and application readiness are reported separately. Publish explicit `exploration_status`, `witness_status`, `render_status`, `substitution_status`, and `overall_status` fields rather than overloading `walk_truncated`. A state whose source art is absent from the shipped game can still have complete exploration coverage, but it must be classified as a verified game-data gap with an explicit partial output and substitution consequence—not silently omitted and not conflated with converter failure.

**Only declared GUI items may be filtered out of composite creation.** Integrity suppression, unsupported rendering, missing provenance, or nested/dormant classification must never become a convenience filter for an in-scope usage. Nested parts are covered through their parent output rather than filtered. A suppressed invalid candidate blocks `apply_ready` if its usage has no other valid state mapping. A fully accounted run can contain GUI-filtered and verified game-missing records; it cannot contain unexplained or unmapped non-GUI usages.

`--playthrough-strict` is not a substitute for this contract. Add `--require-complete` to fail whenever the unified coverage status is partial, including cached results.

### 4.3 Execution identity versus visual identity

Never use one fingerprint for both purposes.

- **Execution key:** everything that can affect future execution: continuation/context, future-relevant store, screen stack, RNG, persistent state, and model inputs. Initially prefer exact serialized checkpoint identity. Do not use a lossy `repr` projection for verified dedupe.
- **Visual key:** the ordered resolved displayable stack, including source, order, z-order, position, anchors, crop, alpha, both zoom axes, flips, and other supported visual properties.

Identical visuals can lead to different futures. Different execution states can share one output image. Keep both mappings.

### 4.4 Witness contract

A witness contains the model ID and an ordered sequence of semantic actions **plus the canonical input-event stream** needed to reproduce them. Semantic actions are useful metadata; they are not sufficient for hover-, coordinate-, timer-, or drag-dependent behavior. For example:

```json
{
  "model_id": "sha256:...",
  "actions": [
    {"kind": "advance", "site": "script.rpy:120"},
    {"kind": "choice", "site": "script.rpy:240", "action": "ChoiceReturn(1)"},
    {"kind": "screen", "screen": "photoAlbum", "action": "SetVariable+Jump", "ordinal": 4}
  ],
  "events": [
    {"kind": "mouse_move", "x": 640, "y": 420, "frame": 81},
    {"kind": "wait_frames", "count": 3},
    {"kind": "mouse_down", "button": 1, "frame": 84},
    {"kind": "mouse_up", "button": 1, "frame": 85}
  ]
}
```

Requirements:

- semantic action identity must exclude object memory addresses;
- canonical replay records mouse movement, hover dwell, button down/up, keys, text, drag segments, and explicit frame/time waits;
- mouse coordinates must be applied to the renderer's actual mouse position and allowed a frame to take effect before clicking;
- replay starts from a clean sandbox with the same model;
- replay must reproduce the same execution key and visual key;
- every exported verified state has at least one replayable witness;
- equivalent execution states may retain only the shortest witness plus a dedupe count, but usage-site provenance is merged separately.

### 4.5 Rendering faithfulness

- Preserve an engine-rendered reference path for custom/unsupported displayables and validation.
- Retain pyvips as the measured fast backend where its ordered component semantics pass the strengthened parity gate.
- Compare structural output losslessly before judging lossy WebP quality.
- Require exact dimensions and explicit canvas/origin metadata.
- `PROBE-CLIPPED` is a distinct non-pass result for verified acceptance, not a silent success or an exemption for arbitrary extra pixels.
- Missing or skipped components stay attached to their state and participate in cache/dedupe identity.

---

## 5. Target architecture

```text
                    cheap registry / AST / action index
                                  │
              ┌───────────────────┴────────────────────┐
              │                                        │
   existing abstract provider                  engine checkpoint provider
   (`survey`, best effort)                     (`verified`, witness-backed)
              │                                        │
              └───────────────────┬────────────────────┘
                                  ▼
                    normalized versioned state shard
                 definition IDs + states + witnesses + coverage
                                  │
                 merge / GUI / ownership / unresolved review
                                  │
             status-safe dedupe + render cache + pyvips/engine render
                                  │
                    existing schema-compatible manifests
```

### Provider boundary

Both providers emit the same normalized image-definition/state records. Engine exploration adds optional witness/checkpoint metadata; downstream schema-2 consumers must continue to work. Keep exploration-specific details in a separate `exploration.ndjson`/`frontier.json` rather than breaking existing manifests.

### CLI direction

Keep existing `--mode` values and add independently:

- `--exploration abstract|engine` — default `abstract` until final cutover gate;
- `--exploration-workers N` — default 1 during correctness work;
- `--exploration-model PATH` — declares random/input/time/action policy;
- `--require-complete` — fails on any partial status, including cache hits.

`--workers` remains the render-pool setting. Engine exploration subsumes the old linear playthrough; do not run both by default in engine mode. Cache namespaces must include provider and model identity.

---

## 6. Exploration algorithm

Start single-process and depth-first so save/log snapshot restoration can be tested without distributed-checkpoint complexity. Do not call public `renpy.rollback` as the checkpoint mechanism.

```text
initial = clean_new_game_checkpoint(model)
stack = [initial]
seen_execution = {}

while stack:
    checkpoint = stack.pop()
    restore_exactly(checkpoint)

    if checkpoint.execution_key in seen_execution:
        merge_provenance(checkpoint)
        continue
    seen_execution[checkpoint.execution_key] = checkpoint

    capture states produced since the preceding decision
    wait_for_post_draw_frame()
    actions = enumerate_rendered_focus_entries_and_hit_test_them()

    if actions contain an unsupported class:
        record unsupported frontier; mark partial; continue

    for action in deterministic_semantic_order(actions):
        restore_exactly(checkpoint)  # loads/unfreeze -> explorer after-load label
        restore_auxiliary_rng_persistent_session_state()
        replay canonical SDL/input events for action
        advance deterministic statements to the next decision boundary
        child = checkpoint_current_execution(witness=checkpoint.witness + action.events)
        capture every newly committed visual state with child.witness
        stack.push(child)

    mark checkpoint exhausted

complete only if every checkpoint is exhausted and no partial condition exists
```

Rules:

- Script `if` conditions are not forked manually; Ren'Py evaluates them against the actual store.
- Menu choices and enabled screen actions are forked from checkpoints.
- Use normal SDL/input dispatch for canonical edges so action `If`, `Function`, `Jump`, `Call`, toggles, hover, mouse position, masks, timers, and custom behavior execute through Ren'Py. Do not simulate their assignment effects.
- `renpy.run` may optimize simple choice/return actions only after event-versus-direct equivalence tests on the representative corpus.
- `hovered`, alternate actions, mouse areas, drags, text input, and custom handlers require explicit event-model support or an unsupported-frontier record.
- Snapshot `(roots, log)` plus auxiliary RNG, persistent, `seen_session`, and explorer metadata. Explorer metadata must live outside the store that load resets.
- Restore through an explorer after-load label, restore auxiliary state before the saved script resumes, then wait for screen re-evaluation/a post-draw frame before enumerating or capturing.
- Capture after statement commit, not between assignments of one atomic Python statement.
- Capture must not silently mutate the measured state. If a DynamicDisplayable update has side effects, model that update as an execution transition and include its post-update state in the checkpoint.
- Use deterministic action ordering only for reproducibility; never let ordering decide coverage.
- Any budget stop leaves a serialized frontier and `complete: false`.

### Random, input, time, and persistent policy

- Random: snapshot/restore `renpy.rollback.rng.getstate()` and its pushback stack around checkpoints; use ordinary `random.getstate()` where applicable. Intercept bounded `renpy.random.randint`/`choice` domains used by the current game and fork all declared values. Arbitrary continuous/random external values are unsupported unless a finite seed/domain policy is declared. Seed after init and before gameplay for fresh-process witness replay.
- Input: enumerate only configured values. If unrestricted input is claimed irrelevant to composites, prove it through future visual dependency analysis; otherwise the model is partial.
- Time/ATL: declare a fixed interaction frame/time and representative animation policy. Do not claim all frames of a continuous animation. `RENPY_LESS_UPDATES=1` can suppress transitions for stable capture, but is not temporal completeness.
- Persistent: supply a unique `--savedir` on the command line before engine initialization; include pickled persistent and `seen_session` in execution identity/checkpoints and restore all game/store aliases. Never read or mutate the developer's real persistent file.
- External functions: sandbox file/network/OS effects where possible; otherwise mark the action unsupported for verified completeness.

---

## 7. Implementation work breakdown

**Execution order:** start the disposable Phase 1 API spike immediately. Phase 0 shared fixes may proceed in parallel because they are useful under either architecture, but Phases 2–5 are blocked on the Phase 1 verdict. Do not spend weeks polishing the abstract walker before learning whether exact checkpoints are viable.

### Phase 0 — shared correctness and benchmark foundation

**Goal:** make the current output a useful comparison oracle without investing more in abstract-walker semantics.

Tasks:

- [ ] **Add the state-integrity gate before further optimization.** Implement the classifications in §4.1.1 and make `invalid-incomplete`/`invalid-unreachable` states ineligible for rendering, cache reuse, and dedupe-canonical selection.
- [ ] Add the conditional `ghXS1 Body=1 ⇒ valid Head required` rule. Verify all four current Body=1/Head=0 outputs become `suppressed-incomplete`; verify valid Head=1..5 states remain renderable.
- [ ] Root-cause the `journalPhotoView` carry that produced Head/Eyes/Brow zero defaults. The original scene establishes these values at `camp.rpy:2299-2304`; fix provenance through actual execution/carry evidence or suppress the bad states. Do not substitute values from sibling composites.
- [ ] Add branch-assignment provenance checks for screen states. The `emGibblySex:1440` second-meeting state must not inherit `PlayerBody=1`, `PlayerCock=1`, or `Frame3!=0` from the mutually exclusive third-meeting branch. Unassigned values are unresolved unless a feasible predecessor chain proves them; preserve legitimate third-meeting Frame3 states and second/third-meeting Frame2 states as positive controls.
- [ ] Mark `giXS1Makeup` as nested-only (and dormant unless a valid parent enables it): preserve its four ordered source components and `part_of: ["giXS1"]`, but do not emit it standalone merely because it has a default-grounded state.
- [ ] Add the `ghXS2` dependent-parts-without-Body integrity case. The fresh journal Head 0→1 click is reachable but must remain non-standalone; preserve the initialized full scene and verify journal substitution selects it. Do not fabricate Body=1 for that exact state.
- [ ] Add the `q1cg3` UpperBody-without-lower-body/face integrity case at `quests.rpy:6541`. Suppress only the partial-character delivery, preserve background-only resets and full states, and verify the site never substitutes the two-component fragment.
- [ ] Treat `riverFX` as a direct scene-overlay animation, not a full static scene. Retain all three frame sources and 0.55/`repeat` metadata; emit either an animated overlay or synchronized scene captures with `bgRiver`, `riverWiggleFX`, and `bgRiverRocky` at shared engine timepoints under the declared animation policy—never an independent animation-frame cross-product.
- [ ] Extend art-gap/integrity analysis to zero and out-of-domain values, not only nonzero values whose art appears in another state.
- [ ] Audit the full manifest for other required-group fragments and publish `state_integrity.json` (or an equivalent review section) with valid/game-missing/suppressed counts and evidence. Quarantine bad outputs through status/reporting; do not delete existing user files without explicit approval.
- [ ] Encode all user-supplied examples in a versioned regression-case manifest with expected `valid`, `invalid-unreachable`, `suppressed-incomplete`, `part-only`, `dormant-part`, `game-missing`, or animation-policy outcomes, component/provenance evidence, and positive controls. Do not rely on screenshot review alone.
- [ ] Add standalone-role validation: nested-only parts/effects cannot enter the main composite inventory merely because they have planned states; verify parent inclusion and report orphaned parts. Do not use transparency as an invalidity heuristic.
- [ ] Declare and test the static animation policy for temporal displayables.
- [ ] Add validator versioning to cache identity so previously cached incomplete files cannot be resurrected after the policy is fixed.
- [ ] Replace manual hook-version cache identity with a digest of the actual generated hook and every semantic input. Include provider/model in cache namespaces.
- [ ] Define one canonical ordered `ComponentPlacement` schema and use it in runtime capture, playthrough, merge, dedupe, renderer, and `compare_shards`.
- [ ] Preserve significant equal-zorder order and all visual fields, including `zoom_y`, anchors, crop, alpha, and flips.
- [ ] Make pre-render dedupe status-aware: aliases are emitted only after canonical success and output existence; missing/skipped inputs remain per-state truth.
- [ ] Preserve `cumulative_attrs` through `map_usages` and `usage_index`.
- [ ] Fix playthrough's emitted state counter and distinguish capture health from route completion.
- [ ] Unify every partial condition and add `--require-complete`.
- [ ] Make empty parity input and unsupported/probe-clipped comparisons non-passes for verified mode.
- [ ] Add summary counters for exploration/render cache hits, misses, stores, and cache time so cold/warm claims are auditable.
- [ ] Record the controlled cold/warm benchmark baseline in fresh temporary output directories.
- [ ] Define the §12 canonical IDs/payload schemas and SQLite migration skeleton. Storage work must preserve current JSON exports and must not delay the integrity gate.

Tests:

- the supplied `ghXS1Body_1/.../Head_0` case is suppressed while a Head=1 case renders; all `head1.png`…`head5.png` are confirmed present so the suppression reason cannot be `game-missing`;
- a selected Head branch with a genuinely absent source is classified `game-missing`; an optional zero-valued overlay does not trigger suppression;
- `emGibblySex:1440` with third-meeting Player/Cock/Frame3 values is rejected, while the same values on the real third-meeting path remain; neither EmmaOutfit nor Frame2/Frame3 is globally suppressed;
- `giXS1Makeup` remains available for nested composition but has no main standalone output, including when it is dormant under current source paths;
- the reachable `ghXS2` fresh-journal Head 0→1 fragment is suppressed as incomplete without being mislabeled unreachable; its full Body=1 state remains selected downstream;
- `q1cg3:6541` preserves its script-faithful audit record but never emits/substitutes the UpperBody-only fragment; a Torso=0 reset and the full default are not rejected;
- `riverFX` retains river1/2/3 and timing metadata, never stacks them, and a lone static first frame cannot pass as either the full animation or full river scene;
- standalone inventory and `usage_index` are asserted independently—an invalid inventory file must not remain merely because the current index happened to choose a full sibling;
- integrity is checked before cache/dedupe, and a cached bad state cannot become a canonical output;
- action-`If` alternatives; equal-zorder reorder; playthrough anchors/`zoom_y`;
- failed-canonical and differing-missing-layer dedupe;
- cumulative-attribute preservation;
- every partial-status combination and cached partial result;
- changed hook body with unchanged manual version invalidates cache;
- empty/clipped/extra-alpha parity controls.

**Exit gate:** all new behavioral tests pass; no `invalid-incomplete` or `invalid-unreachable` state has `status: rendered` or a render-cache entry; the four `ghXS1` outputs and the chimeric `giXS1`, partial `ghXS2`, and partial `q1cg3` cases are suppressed with asset/provenance evidence; `giXS1Makeup` is no longer standalone; `riverFX` has explicit overlay/animation outputs rather than a static full-scene claim; valid positive controls remain; semantic comparison has a documented baseline; current survey still reports its existing caps honestly.

### Phase 1 — disposable Ren'Py API spike

**Goal:** prove or reject exact, cheap engine checkpoints before building production modules.

Use a temporary hook/fixture and `TemporaryDirectory`; do not alter live saves or leave hooks in the game. Build a tiny finite fixture containing:

- two menu branches with different stores;
- a screen with guarded buttons and an action `If`;
- a call/return and a click-only label;
- mid-scene store mutations;
- bounded random choice;
- persistent-gated action;
- a DynamicDisplayable with an update side effect;
- a conditional required visual group that is absent because of an uninitialized/default dimension, plus a sibling whose selected source file is genuinely missing;
- a nested-only sparse overlay, a directly shown transparent effect, an orphaned part, and a two-frame animation whose frames must not be stacked;
- transforms including equal-zorder ordering, anchors, alpha, crop, double flip, and non-uniform zoom.

Tasks:

- [ ] Reconfirm the §3.2 source references at implementation time and record the APIs actually used; the static survey alone is not a round-trip proof.
- [ ] Launch with a unique command-line `--savedir`, disable autosave/persistent writes where possible, seed RNG after init, and bypass the main menu.
- [ ] Capture `(roots, log)` with `freeze` + in-memory `dump`, plus RNG state/stack, persistent, `seen_session`, and explorer metadata outside the resettable store.
- [ ] Restore with `loads` + `unfreeze(..., label=<explorer-restore-label>)`; restore auxiliary state in that label before the saved script resumes. Treat context-restart exceptions as control flow, not errors.
- [ ] Do **not** build DFS on public `renpy.rollback`; it consumes bounded history. Test in-memory save/log restoration directly. Use public disk save/load only for sparse durable checkpoints.
- [ ] Restore checkpoint A, execute B then A repeatedly (at least 100 alternating cycles), comparing current node, call/dynamic stacks, store, showing screens, persistent state, next random values, and fixed-time rendered output.
- [ ] Verify restoration at a normal menu, nested `call screen`, random branch, persistent mutation, hover/timer minigame, and DynamicDisplayable update.
- [ ] Enumerate post-draw focus entries and verify candidates with `focus_at_point`; cover hidden, disabled, occluded, modal, and hotspot cases with no depth/24-action clamp.
- [ ] Drive canonical edges through real SDL/input events. Include one mouse-position-dependent action, hover-driven progress, a timer, and a drag segment. Compare direct `renpy.run` only as an optional fast path.
- [ ] Measure checkpoint bytes and capture/restore p50/p95 at increasing path depths, plus startup cost, capture cost, and peak RSS. Reject unexplained quadratic history growth.
- [ ] Verify headless operation; if a visible/virtual renderer is required on Windows, record that deployment constraint explicitly.
- [ ] Replay every fixture witness from a clean initial state and compare final execution/visual keys.

**Go gate:** exact restoration and witness replay for the entire fixture, with no cross-branch leakage.  
**No-go:** any unexplained store/RNG/screen/context divergence. Stop production migration; retain engine capture only as a validation aid.

### Phase 2 — minimal vertical slice on the real game

**Goal:** one real route end-to-end, without full-corpus migration.

Suggested route: natural `start` through the first `interactUI` decision, then one click-only replay route (`ghSlaveReplay` or `emGropeReplay`) once the basic route works.

Tasks:

- [ ] Implement `explorer/models.py`, `explorer/protocol.py`, the real `.rpy` hook, and a single-worker host runner.
- [ ] Emit normalized image states, witnesses, execution/visual keys, action records, errors, and frontier status.
- [ ] Normalize engine states into the existing merge/render provider boundary.
- [ ] Render each state through the engine reference backend and the shared pyvips backend; compare structure losslessly.
- [ ] Replay every exported route witness independently.
- [ ] Run the supplied `ghXS1` Body=1/Head=0 example as a mandatory negative control and a fully initialized Head/Eyes/Brow state as its positive control. A reachable but `invalid-incomplete` frame remains suppressed and documented rather than becoming a verified output.
- [ ] Compare against survey on the same route with `compare_shards`, classifying additions, removals, survey fabrications, and integrity suppressions.
- [ ] Benchmark three cold and three warm repetitions; record median/p95 wall time, total RSS, states, checkpoints, actions, and cache hits.

**Correctness gate:** 100% of vertical-slice verified states replay; no unresolved enabled action is silently skipped; no missing manifest provenance.

**Performance gate for a speed-based replacement:** target at least a 25% median cold-time improvement over the controlled survey baseline on equivalent verified work, without exceeding baseline peak total RSS by more than 20%. If exact but slower, continue only as optional verified mode unless the user explicitly accepts the tradeoff.

### Phase 3 — complete finite-model explorer

**Goal:** cover all in-scope current-game actions and state classes.

Tasks:

- [ ] Add bounded random and declared input alternatives with model hashing.
- [ ] Add sandboxed persistent progression and transitive click-only/replay chains.
- [ ] Add mid-scene and side-image capture at statement commit.
- [ ] Add dynamic `renpy.show`/expression names from actual execution.
- [ ] Handle screen arguments under the live site store, not a default scope.
- [ ] Add explicit support or unsupported-frontier reporting for every action class encountered.
- [ ] Add engine-render fallback for custom displayables whose source tree cannot be fully decomposed.
- [ ] Store exhausted checkpoints and remaining frontier in the transactional SQLite run store so interrupted runs resume without claiming completeness; retain raw worker NDJSON for replay/debugging.
- [ ] Add content-addressed exploration caching; cache partial results only with their frontier/model intact.
- [ ] Run the full current game serially before enabling parallel exploration.

**Completeness gate:** queue empty, no cap, no unsupported in-scope frontier, every state witness-backed, and two identical runs produce the same semantic state/coverage digest. Any remaining unsupported feature produces an explicit partial result, not an exception to the definition.

### Phase 4 — performance and parallel workers

Only after Phases 1–3 are correct:

- [ ] Profile checkpoint restore, store serialization, execution hashing, action discovery, capture, and rendering separately.
- [ ] Avoid repeated capture over deterministic non-visual statement runs using measured, semantics-preserving rules.
- [ ] Consider future-read store projections only after differential tests prove they preserve every execution state; otherwise retain exact checkpoint identity.
- [ ] Add persistent workers with portable checkpoints and independent runtime copies, command-line save directories, persistent/MultiPersistent namespaces, outputs, logs, and render targets.
- [ ] Default to independent worker runtime copies. A shared runtime is permissible only if archive isolation and hook/bytecode preparation finish before spawning and every worker is read-only afterward; workers must never race moving archives or writing hooks.
- [ ] Add bounded backpressure and measure aggregate RSS, not only per-worker throughput.
- [ ] Preserve the existing render cache and add exploration-cache reuse across unchanged models.

Do not use one-process-per-action, unbounded global image caches, blind DynamicDisplayable memoization, or higher render-worker counts as substitutes for profiling.

### Phase 5 — cutover

- [ ] Add `--exploration engine` and `--require-complete` integration tests.
- [ ] Run full current-game verified export with no remaining frontier.
- [ ] Run strengthened parity and semantic comparisons; explain every changed state.
- [ ] Meet the agreed cold-performance/RSS gate and preserve warm-cache performance within 10% of the current controlled warm baseline.
- [ ] Update README, summary schema documentation, and migration notes.
- [ ] Only then propose changing the default exploration provider.

The old abstract implementation remains available as `survey`. Removing it, old hooks, or compatibility code requires a separate explicit user request; this plan does not authorize deletion.

---

## 8. Proposed file map

New production files, introduced incrementally:

| File | Responsibility |
|---|---|
| `composite/explorer/models.py` | Typed checkpoint/action/witness/coverage records shared with host |
| `composite/explorer/protocol.py` | Versioned NDJSON reader/writer and schema validation |
| `composite/explorer/runner.py` | Worker lifecycle, sandbox, archive isolation, resume |
| `composite/explorer/normalize.py` | Engine records → existing image/state provider records |
| `composite/explorer/coverage.py` | Single complete/partial verdict and frontier accounting |
| `composite/integrity.py` | Required-group/state-integrity classification shared by both providers before render/cache/dedupe |
| `composite/explorer/cache.py` | Provider/model/hook-content-addressed exploration cache |
| `composite/explorer/renpy/hook.rpy` | Real Ren'Py 8.x engine adapter, kept Python-3.9-compatible |
| `composite/explorer/renpy/capture.rpy` | Shared live displayable/action/canvas capture semantics |
| `composite/explorer/model.json` | Documented default finite exploration policy |
| `composite/storage/schema.sql` | Versioned normalized run/state/witness/frontier/cache schema |
| `composite/storage/db.py` | Single-writer connection, transactions, migrations, integrity checks |
| `composite/storage/ingest.py` | Batched NDJSON → SQLite ingestion and resume bookkeeping |
| `composite/storage/export.py` | Atomic backward-compatible JSON/usage/report exports |
| `composite/apply/model.py` | Typed public substitution/application records |
| `composite/apply/matrix.py` | Versioned SQLite substitution-matrix views and queries |
| `composite/apply/renpy_emit.py` | Statement-specific image/dispatch/screen/scene emitters |
| `composite/apply/rewrite.py` | AST-guided idempotent source-span application on a game copy |
| `composite/apply/verify.py` | Matrix, compile, witness, interaction, and output verification |
| `composite/associate/characters.py` | Character/alias registry, narrator, ownership evidence |
| `composite/associate/scenes.py` | Execution-grounded scene intervals and multi-character association |
| `composite/associate/dialogues.py` | Speaker resolution and deterministic maximum-three scene dialogue |
| `composite/associate/review.py` | Manual-review queues, evidence, decisions, and coverage metrics |

Existing files:

| File | Planned role |
|---|---|
| `runtime_export.py` | Existing survey provider and reusable process/archive helpers; not the verified semantic model |
| `playthrough.py` | Supplemental survey capture and API reference; superseded in engine mode |
| `models.py` | Canonical ordered placement/state types |
| `merge.py` | Shared planning, ownership, usages, unresolved review; preserve cumulative attrs |
| `generator.py` | Provider selection, status-safe dedupe, caching, rendering, manifests |
| `renderer.py` | Retained fast backend and path/decode reuse |
| `gui_filter.py`, `manifest.py` | Retained shared host behavior |
| `validation/compare_shards.py` | Extend for definition IDs, witnesses, execution/visual keys, frontier |
| `validation/parity_check.py` | Lossless structural gate and explicit probe-limit outcomes |
| `__main__.py` | Add exploration/model/completeness options without overloading render workers |
| `mise.toml` | Add integration/benchmark tasks promised by tests/docs |

Tests should be split into fast host tests and opt-in engine integration tests; register an `engine` pytest marker in `pyproject.toml`.

---

## 9. Required validation and benchmark protocol

### 9.1 Three benchmark arms

Do not compare only against the capped survey default:

1. **Survey:** current optimized/cached abstract provider, explicitly partial.
2. **Abstract strict:** best available uncapped/strict abstract configuration, if it terminates; report every remaining semantic limitation.
3. **Engine verified:** checkpoint explorer under the declared finite model.

A capped or timed-out arm is a data point, not a complete result.

### 9.2 Corpus

- Finite fixture with a hand-counted state oracle.
- Natural start → first `interactUI` route.
- One click-carried replay (`ghSlaveReplay` or `emGropeReplay`).
- `journalPhotoView`/photo-album persistent/store carry case.
- Bounded random tile case and a side-effecting DynamicDisplayable case.
- Full current game: 642 current image definitions, with engine/developer-only screens explicitly scoped.

### 9.3 Measurements

For at least three cold and three warm runs per arm, record:

- median and p95 wall time by phase;
- verified visual states, checkpoints, actions, and remaining frontier;
- cost per verified state, without using it to hide total-time regressions;
- peak per-worker and aggregate RSS;
- checkpoint count/bytes and restore p50/p95;
- cache hits/misses/stores and cache validation time;
- SQLite/NDJSON/JSON sizes, ingest/export time, indexed query latency, and peak ingestion RSS;
- semantic additions/removals and witness replay failures.

Use fresh temporary output/cache directories for cold runs. Do not delete the user's existing cache for a benchmark.

### 9.4 Acceptance commands

Existing gates:

```bash
mise run test
uv run ruff check
uv run mypy src/
```

Engine/integration gates after corresponding tasks exist:

```bash
RUN_ENGINE_SMOKE=1 uv run pytest -m engine
uv run python -m converter.composite.validation.compare_shards \
  --old <baseline-reports> --new <candidate-reports>
python -m converter.composite \
  --exploration engine --require-complete --exploration-model <model.json>
python -m converter.composite.apply \
  --run <run.sqlite> --game-copy <copy-of-game> --dry-run --require-complete
```

The last paths/options are planned interfaces, not current commands.

### 9.5 Final adoption gate

Replace the default only if all are true:

- fixture and current-game finite-model coverage complete;
- 100% witness replay for verified outputs;
- zero unexplained semantic removals and no fabricated registry-default states;
- zero `invalid-incomplete` or `invalid-unreachable` states rendered or restored from cache, including every supplied `ghXS1`, `ghXS2`, and `q1cg3` fragment; the cross-branch `giXS1` chimera is gone while valid sibling states remain; every suppression and genuine game-missing asset has structural/asset evidence;
- zero nested-only parts in the main composite inventory, zero orphaned-part suppressions, and no animation frames stacked as spatial layers; `riverFX` is represented according to its explicit overlay/animation policy;
- every regression-case site has a valid substitution-matrix mapping, independently of whether a bad standalone file was suppressed;
- every non-GUI usage is covered or explicitly game-missing; only declared GUI items are filtered, and a dry-run `.rpy` application on a clean copy parses/compiles with valid outputs and preserved interactions;
- every composite/scene has character evidence or a review record, every dialogue has a speaker/narrator/review classification, scene dialogue is execution-grounded and capped at three deterministic rows, and no alias/association is silently guessed;
- structural parity passes, with no unsupported parity bypass counted as success;
- agreed cold-time and RSS targets met;
- warm cache no more than 10% slower than controlled current warm behavior;
- two repeated runs have identical semantic/coverage digests;
- SQLite and legacy JSON contain the same canonical states/usages/integrity/output mappings, database integrity/foreign-key checks pass, and interrupted ingestion resumes without duplicate states;
- fast tests, engine integration tests, ruff, and mypy pass;
- a human reviews the diff and results.

If completeness passes but speed does not, ship only an explicit verified option. If exact checkpointing fails, stop the migration and improve the survey instead.

---

## 10. Agent execution rules

- Work milestone by milestone; stop and report at each go/no-go gate.
- Do not begin parallel workers before serial checkpoint correctness is proven.
- Do not weaken the completeness definition to make a benchmark pass.
- Do not render structurally incomplete states to improve state counts, and do not repair them by borrowing values from other variants. Suppress with evidence or correct the actual execution path.
- Do not memoize impure engine resolution or use visual dedupe for execution dedupe.
- Keep all runtime/persistent/save experiments in disposable sandboxes and use try/finally restoration.
- Do not commit game assets, generated shards, caches, real saves, secrets, or local configuration.
- Remove only agent-created temporary artifacts; no cleanup/deletion of existing modules or user files without explicit approval.
- Every git operation requires separate explicit user approval. No branch, commit, push, PR, merge, or deletion is implied by this plan.
- Before any authorized commit, run `uv run ruff check`, `uv run mypy src/`, and the relevant tests; keep each commit to one logical change.
- Update this file's status and record measured gate results rather than copying optimistic estimates into the documentation.

## 11. Spike result record

**Runtime verdict: GO for the bounded checkpoint scope.** It does **not** authorize unbounded coverage claims or production parallel workers. Fixture depth was shallow, and Phase 2 must verify scaling on a real route.

100 real-engine A→B→A cycles passed with 0 unexplained mismatches. Capture used `freeze` + in-memory `dump((roots, log))`; restore used `loads` + `unfreeze` through `_explorer_after_load`, with `_greedy_rollback = False` required to stop exactly at the capture-time entry. Public `renpy.rollback` was not used.

| Question | Evidence/result |
|---|---|
| Candidate checkpoint API | `freeze` + `dump((roots, log))`; `loads` + `unfreeze` through explorer after-load label |
| Store/context/call stack restored | ✅ exact across 100 cycles |
| Screens/attributes/scene lists restored | ✅ rendered output/focus identical; widget-cache identity still untested |
| Persistent/RNG restored | ✅ persistent values/aliases, `DetRandom` state/stack, Python RNG state, `seen_session` |
| 100 alternating restore cycles | ✅ 100/100; 97 real SDL cycles with focus hit-test verification |
| Enabled-action coverage | ✅ fixture menu/screen/action-If/post-draw focus; no 24-clamp |
| Witness replay | ✅ direct-run comparison only; canonical event replay remains Phase 2 |
| Headless or visible-display requirement | Visible window required on current setup; registered headless commands die before script hooks in this environment |
| Checkpoint size / restore p50 / p95 | 125,999 B; restore total p50 ≈16 ms / p95 ≈27 ms; capture ≈6.3 ms |
| Real-route cold/warm timing and RSS | fixture only: peak ≈521 MB; real-route scaling still pending |
| Decision | Continue to Phase 2 vertical slice; keep survey pipeline; no full migration/parallel worker authorization |

New engine constraints discovered:

- `--savedir` does **not** isolate game-local persistent writes. Shared `isolate_game_saves()`/`restore_game_saves()` now isolate `game/saves` in both introspection and playthrough; tests cover restore.
- Non-greedy rollback-load restore is the exact-restore knob; ordinary rollback is unsuitable.
- Registered headless commands fail before hooks in this environment; full `run` launches are the current deployment path.
- The spike's early un-isolated fixture wrote four `spike*` persistent entries to staged game saves. The agent repaired and verified zero remaining `spike*` entries, but unrelated engine-managed persistent fields could not be byte-verified against a pre-run backup. Treat staged game saves as disposable and never use them as source-of-truth user data.

---

## 12. Data storage and communication architecture

### 12.1 Decision: hybrid, not SQLite-versus-JSON everywhere

Use each representation for the job it performs best:

| Data/path | Recommended format | Reason |
|---|---|---|
| Live Ren'Py worker → host event stream | **Append-only NDJSON**, one file per worker | Streaming, crash-salvageable, easy to inspect, no SQLite dependency in bundled Python, no shared-writer lock |
| Active run state, normalized states/usages/witnesses, coverage, resume, cache metadata | **SQLite**, owned and written by the host | Transactions, indexes, constraints, incremental upserts, selective queries, resumability, concurrent readers |
| Ordered component/witness payloads | **Canonical JSON text inside SQLite**, with indexed scalar metadata | Preserves nested data without millions of over-normalized rows; schema remains explicit |
| Checkpoints and image bytes | **Filesystem content-addressed blobs**, hashed from the DB; compress checkpoints where useful | Keeps DB small and avoids duplicating large binary payloads |
| Existing reports/downstream `.rpy` substitution | **Versioned public SQLite schema**, with optional JSON debug exports | The substitution matrix is a first-class relational product; downstream consumes queries/transactions instead of scanning large JSON documents |
| Archived worker logs/shards | **NDJSON compressed after completion** (zstd preferred; gzip if avoiding a new dependency) | Smaller artifacts without compromising live append/crash recovery |
| Optional large-scale analytics | **Parquet/DuckDB export**, only if a measured analytics need appears | Columnar analysis is useful, but these are poor fits for the transactional run queue and add substantial dependencies |

SQLite is recommended because Python's standard library provides it, not because it is universally faster. The current merge and manifest stages total roughly two seconds; changing storage will not materially shorten the 700-second abstract walk. Its value is better integrity, indexed communication, selective loading, and cheap resume/caching.

### 12.2 Core rules

- **One writer:** only the host ingestion/run coordinator writes SQLite. Ren'Py workers never open a shared DB for writes. Readers may use WAL mode.
- **Batch transactions:** ingest each worker shard or a bounded batch in one transaction, never one commit per state/component. Preserve the raw shard for replay/debugging.
- **SQLite is the public downstream product:** the run DB and substitution matrix are versioned for direct downstream use. `composites.json`, `usage_index.json`, and other JSON files become optional reproducible debug/compatibility exports, not the required interchange or live coordination database.
- **No images in SQLite:** outputs and checkpoints stay on disk. DB rows carry relative paths, size, hash, and metadata. Absolute paths are derived at runtime.
- **Canonical nested payloads:** ordered components and witness events use versioned canonical JSON. SQLite must not become another loosely typed bag of inconsistent records.
- **Stable IDs:** definitions use source location plus definition ordinal, not display name alone. States have distinct semantic/state, execution, and visual keys. Witnesses have model/event-stream hashes.
- **Explicit lifecycle:** runs are `running`, `partial`, `complete`, or `failed`. A run cannot become complete while a frontier/error/integrity violation remains. Partial cache entries retain their limits.
- **Crash safety:** use foreign keys, WAL, appropriate busy timeout, and full sync at finalization. Run `integrity_check` and `foreign_key_check` before marking a run finalized. Write exported files atomically.
- **Security:** checkpoint pickle and SQL databases are trusted local artifacts only. Do not load them from untrusted sources.

### 12.3 Minimum schema

Use `PRAGMA user_version` and migrations. Initial tables should include:

- `runs`: run ID, provider, model/hook/schema hashes, options, lifecycle, timestamps, timing/memory metrics.
- `definitions`: stable definition ID, run ID, name, kind, source location, standalone role, metadata JSON.
- `states`: definition ID, state key, execution key, visual key, ordered components JSON, coverage, integrity, standalone eligibility, witness ID, output/status/error fields.
- `witnesses`: model ID, semantic actions JSON, canonical input events JSON, replay status and verification evidence.
- `sites`: source file, line, label, statement, raw and cumulative attributes.
- `state_sites` and `definition_usages`: many-to-many provenance and exact state/output substitution mappings.
- `state_sources`: state ID, source path, selected group, resolution/missing status for asset-gap queries; full transform payloads remain in `states.components_json`.
- `frontiers`: checkpoint/blob identity, reason, status, unsupported action/model details, resume metadata.
- `assets`: logical source, resolved path, size/mtime/content hash, presence and census evidence.
- `cache_entries`: provider/model/validator/renderer namespace, content key, blob path, integrity/completeness status.
- `errors` and `integrity_findings`: typed error/integrity records with definition/state/site links and evidence.
- `characters` and `character_aliases`: Character definitions, speaker variables/aliases, normalization, evidence, and the reserved `narrator` identity.
- `composite_characters`: many-to-many composite/scene character ownership with role, confidence, and evidence.
- `scenes`/`scene_instances`: definition/state identity plus actual execution start/end and parent scene-group relationships.
- `dialogues` and `scene_dialogues`: actual Say text/order/speaker, narrator flag, and deterministic selection of up to three context lines per scene.
- `association_reviews`: unresolved/ambiguous aliases, scene ownership, speaker expressions, and interval conflicts with candidates/evidence/review status.

Indexes should follow actual queries: definition/state keys, visual/execution hashes, source location, integrity/status, witness, and usage substitution. Do not index every JSON field or normalize every transform into a separate table without a measured query need.

### 12.4 Integrity as database constraints

Use constraints/triggers where practical:

- a state marked `invalid-incomplete` or `invalid-unreachable` cannot have `rendered`/`cached` output;
- a `part-only` or `dormant-part` definition cannot have a main-inventory output;
- `game-missing` requires at least one selected missing-source row;
- every rendered verified state references a witness whose replay status is verified;
- every output reference points to an existing canonical state/blob;
- `complete` requires no open frontier, cap, unsupported action, unresolved fatal error, or unaccounted output.

Application validation remains necessary for conditional required groups and parent inclusion. SQL constraints are a second line of defense, not a replacement for §4 integrity logic.

### 12.5 Worker/run lifecycle

```text
worker starts → append NDJSON events and flush each record
             → host tails and batch-ingests into SQLite
             → transaction updates states, provenance, frontier, and metrics
worker dies   → raw shard + last committed DB transaction identify exact resume point
host resumes  → requeue only unexhausted checkpoint/frontier records
run finalizes → verify constraints/frontier/witnesses/integrity
             → atomically export existing JSON reports and compressed raw shards
```

Keep active NDJSON uncompressed for simple crash recovery. Compress it after the run. Use temporary files and atomic replacement for database snapshots/exports; never let `--clean` destroy the only resumable run record.

### 12.6 Alternatives considered

- **JSON only:** keep for exports and small configuration/regression files, but weak for indexed provenance, transactional resume, and selective queries.
- **NDJSON only:** retain for worker streams, but it still requires full scans for most relationships and offers no constraints.
- **MessagePack/CBOR:** useful only if payload encoding becomes a measured bottleneck; it adds a dependency and reduces inspectability without adding queries.
- **Protobuf:** appropriate for a stable cross-language/high-throughput RPC protocol, but excessive for local Python/Ren'Py subprocesses and does not provide a run store.
- **Parquet/DuckDB:** optional analytics export, not the primary transactional store.
- **LMDB/Redis/NATS/RabbitMQ:** unnecessary operational/dependency complexity for the current local single-host workload.
- **SQLite BLOBs for everything:** rejected; images/checkpoints belong in content-addressed filesystem storage.

### 12.7 Incremental implementation sequence

1. Define the canonical IDs/payload schemas and SQLite migration framework.
2. Implement host ingestion while retaining NDJSON and existing JSON outputs.
3. Dual-read/compare SQLite and JSON for definitions, ordered states, usages, integrity findings, witnesses, and output mappings.
4. Move resume/frontier and cache metadata first—the highest-value transactional use cases.
5. Move selective consumers (substitution matrix, integrity review, inspect/debug commands) to indexed queries.
6. Consume the SQLite matrix in a dry-run `.rpy` applicator and validate its results before changing downstream code.
7. Only after parity and benchmark gates, make SQLite the internal and public downstream source of truth. Keep optional JSON export compatibility for debugging; removal of legacy inputs requires a separate explicit decision.

Add `storage/db.py`, `storage/schema.sql`, `storage/ingest.py`, `storage/export.py`, and an inspection CLI for “why was this state rendered/suppressed?” queries. Add tests for migration, rollback, interrupted ingestion, resume, foreign keys, invalid-state constraints, concurrent readers, and JSON parity. Benchmark DB size, ingest time, query latency, peak ingestion RSS, and export time against the current JSON path; do not claim a win without those measurements.

---

## 13. Downstream `.rpy` application and substitution matrix

### 13.1 Product goal

The final product is not only a composite library. It is a **runnable, source-preserving game copy whose non-GUI visual usages resolve to generated composites with explicit, queryable evidence**.

`apply_ready` is true only when every in-scope usage has a deterministic substitution strategy and all required output blobs exist. Only declared GUI items can be excluded for being GUI. A suppressed candidate, missing witness, invalid state, unsupported screen, or missing asset cannot be silently reclassified as a filter.

A run may be useful for inspection while not apply-ready, but `summary.overall_status` and the SQLite run row must say so. `--require-complete` covers application readiness as well as exploration.

### 13.2 Public substitution matrix

Expose a stable SQLite view/table such as `substitution_matrix` with at least:

- `usage_id`: stable source/AST identity, including source-file hash, node identity/ordinal, statement kind, and occurrence—not line number alone;
- source file, current line/column span, label, surrounding source anchor/hash, layer, tag, and dynamic-expression text where applicable;
- raw attributes **and cumulative attributes**, plus execution/context/witness identity for carried states;
- definition ID, state ID, parent/scene-group ID where applicable;
- strategy: `definition-dispatch`, `site-image`, `screen-wrapper`, `scene-group`, `nested-parent`, or `non-visual-noop`;
- output ID, game-relative path, content hash, format, dimensions, canvas/origin, and animation metadata;
- status: `covered`, `gui-filtered`, `game-missing`, `blocked-state`, `blocked-output`, `blocked-interaction`, `unsupported`, or `not-applicable`;
- reason/evidence JSON and source/output/model hashes for stale-matrix detection.

Every non-GUI usage resolves to one deterministic strategy. A dynamic definition can map to many states through a generated dispatch, but there must be no ambiguous first-output-wins behavior. `hide`, pause, and other non-visual operations use `non-visual-noop`; they are not GUI-filtered. Nested overlays use `nested-parent` or an explicitly supplied part asset, not a GUI exemption.

### 13.3 Substitution strategies

1. **Definition-level dispatch** for variable-driven layered images/ConditionSwitches. Generate a Ren'Py image/dynamic displayable that maps the exact finite dimension combinations to generated images. Preserve original show/scene statements and condition semantics. Unknown combinations must produce an explicit diagnostic in development, never silently select a default or incomplete image.
2. **Site-level images** for statically grounded show/scene/expression sites. Generate stable image definitions and replace only the visual reference while preserving layer, zorder, behind, transforms, transition, and control flow.
3. **Screen wrappers** for interactive screens. Separate the generated visual background/composite from buttons, hover behavior, timers, drag/drop, keymaps, screen arguments, call/return values, and actions. A `call screen` must keep its interaction and return behavior; it cannot be replaced by `show expression` merely because a composite exists.
4. **Scene groups** for directly shown overlays such as `riverFX`. Either retain a generated animated overlay or substitute synchronized full-scene states while preserving the other overlays and timing. Never cross-product independent animations.
5. **Nested-parent retention** for parts such as `giXS1Makeup`. The parent contains the part or its baked pixels. No standalone part is required, but the nested reference is still covered and must not be removed accidentally.

The emitter chooses the least invasive strategy that preserves behavior. Do not rewrite all usages with one textual pattern.

### 13.4 Safe rewrite workflow

- Work on a game copy, never the only staged/live copy. Keep original source hashes and backups.
- Use AST-guided source spans and statement-specific emitters, not global regex replacement. Map compiled `.rpyc` provenance back to the decompiled `.rpy` source explicitly.
- Generate stable short Ren'Py image names and game-relative output paths from definition/state IDs; avoid long attribute filenames as the semantic identity.
- Preserve dialogue, Python statements, menus, conditions, calls, transitions, layers, zorder, screen logic, and unrelated formatting. Say-with-attributes needs a dedicated adapter; do not alter dialogue interaction semantics.
- Reparse after generation and after every application batch. Detect stale source anchors and refuse to patch if the game changed.
- Make application idempotent: a second run does not duplicate generated definitions or wrap an already substituted statement.
- Emit an atomic patch/application report containing every changed source span and every unchanged usage with its reason. No silent no-ops.
- Compile the rewritten game with its real Ren'Py runtime before calling the application successful.

### 13.5 Application acceptance tests

- **Matrix completeness:** every non-GUI usage is `covered`, `game-missing` with a documented partial output, `nested-parent`, or `non-visual-noop`; only declared GUI usages are `gui-filtered`. No `blocked-*`/`unsupported` row remains in an apply-ready run.
- **Integrity:** no `invalid-incomplete`, `invalid-unreachable`, `part-only`, or `dormant-part` output is mapped as a full composite.
- **Outputs:** all mapped blobs exist, hashes/dimensions match, and no alias points to a failed/missing canonical.
- **Source:** generated `.rpy` parses/compiles, source hashes match the matrix, and repeated application is idempotent.
- **Witness replay:** replay every substituted usage/witness on the rewritten game and compare engine structure/pixels with the original game under the same model.
- **Interaction parity:** photo UI, buttons, hover, mouse position, timers, drag/drop, random branches, call-screen return values, and screen arguments still work.
- **Regression pack:** the supplied `ghXS1`, `giXS1`, `ghXS2`, `q1cg3`, `giXS1Makeup`, and `riverFX` usages select their approved full/parent/animated outcomes, never the flagged artifacts.
- **No hidden filtering:** an unmapped non-GUI usage fails the run even when a generated image directory otherwise looks complete.

### 13.6 Phase 6 — applicator implementation

- [ ] Add `apply/model.py` for typed substitution records and `apply/matrix.py` for the public SQLite view/query API.
- [ ] Add statement-specific Ren'Py emitters and source-span mapping in `apply/renpy_emit.py` and `apply/rewrite.py`.
- [ ] Implement definition dispatch, direct site substitution, interactive screen wrappers, nested-parent handling, and synchronized scene groups in that order, with tests at each step.
- [ ] Add `apply/verify.py` for matrix coverage, output hashes, parse/compile, idempotence, witness replay, and interaction parity.
- [x] Provide dry-run and game-copy application commands; do not write original sources by default.
- [ ] Validate the complete user regression pack and every non-GUI usage before enabling application mode.
- [x] Publish machine-readable `apply_report` plus human-readable blocked-usage diagnostics in SQLite; optional JSON remains a debug export only.

**Application gate:** a clean copy of the rewritten game compiles and passes the complete substitution/witness/interaction suite with zero unmapped non-GUI usages. Only then is the conversion both complete and ready for downstream photorealistic replacements.

---

## 14. Character, alias, scene, and dialogue association

### 14.1 Deliverables

Provide three related SQLite products:

1. **Character/alias registry** — known Character definitions, variables, display names, image tags, aliases, speaker variables, evidence, and resolution status.
2. **Composite/scene character association** — zero or more associated characters per composite, with primary/supporting roles, confidence, and provenance. A single folder owner is only a storage decision and must not erase other associations.
3. **Scene dialogue context** — at most three representative dialogue rows per scene, linked to actual speakers and execution-grounded scene intervals. Transparent character sprites/parts do not need dialogue context; full scenes and scene groups do.

Publish `association_status` separately from visual `apply_ready`: `complete`, `review-required`, or `not-applicable`. Unresolved associations go to manual review with evidence rather than being guessed or silently dropped. Final project completion requires those reviews to be resolved or explicitly accepted (for example, `confirmed-background-only`).

### 14.2 Character and alias resolution

Reuse the existing evidence but return all credible associations, not only one owner:

1. exact Character `image_tag`/definition ownership;
2. speaker Character objects and their `image_tag` at actual Say/show sites;
3. asset-folder ownership and nested-parent inheritance, including mixed composites with multiple contributors;
4. leading camel-case/prefix mappings already used by `resolve_character_owner`;
5. execution-grounded scene speakers;
6. explicit versioned manual overrides.

Each association records method, confidence (`verified`, `execution-grounded`, `inferred`, `manual`), source sites, and candidate set. `composite_characters` supports many characters; `primary_character_id` may still determine the output directory but does not hide the rest.

Alias resolution uses Character variables, `CharacterDef.aliases`, speaker variables, store objects, and declared aliases. Normalize case/whitespace conservatively, but do not fuzzy-merge similar names. Dynamic names/who expressions are evaluated by the engine where possible.

- A genuinely absent speaker (`who is None` or an explicitly empty speaker) is `character_id = "narrator"`, display name **Narrator**, system-reserved identity, no image tag required.
- An unresolved dynamic expression, unknown speaker variable, or alias collision is **not** narrator; create `unresolved-alias`/`ambiguous-alias` review records with raw expression, source site, and candidates.
- Narrator is valid for dialogue attribution but does not count as a visible character owning a scene. Narrator-only scenes still need visual ownership evidence or a review/confirmed-background-only decision.

### 14.3 Execution-grounded scene intervals

Replace lexical scene carry-forward with an event timeline:

- `scene-open`/`scene-change` records definition, state, layer, witness, and execution position;
- direct `show`/`hide`/screen statements update the active visual/scene stack;
- Say events join only the scene instance active at that execution position;
- labels/calls/jumps do not implicitly clear or create a scene; actual engine scene lists determine persistence;
- mutually exclusive branches produce separate scene instances even when they share a background;
- overlays such as `riverFX` inherit their scene-group/background dialogue context rather than receiving unrelated dialogue;
- nested parts inherit the parent's associations and do not create independent scene instances.

A scene definition may aggregate multiple instances. Keep instance-level evidence even when the public scene row merges them. Static survey associations that lack execution evidence are marked `inferred`/`review-required`, never upgraded to verified merely because they look plausible.

### 14.4 Dialogue selection

Capture all relevant dialogue, but publish **at most three per scene**. Do not discard source data to meet the presentation cap.

Deterministic selection:

1. deduplicate identical `(speaker, normalized text)` rows while preserving all source sites;
2. prefer one line per distinct speaker to preserve character diversity;
3. fill remaining slots in actual execution order, preferring scene-relevant substantive lines over system/UI text;
4. retain `selection_rank`, selection reason, full text, excerpt if needed, speaker/alias, source site, and scene-instance ID;
5. repeated runs with the same trace produce the same selection.

Narration is included with the reserved narrator character. No-dialogue scenes are valid when ownership is otherwise known; lack of dialogue alone is not an error. Character sprites/character parts with transparent backgrounds are `not-applicable` for dialogue context. Scene overlays/full scene composites still inherit scene dialogue even when their own image has alpha.

### 14.5 Manual-review queues

Use `association_reviews` with subject type/ID, reason, candidates, evidence, status, and resolution:

- `unresolved-alias` and `ambiguous-alias`;
- `unresolved-dynamic-speaker`;
- `scene-no-character-candidates`;
- `conflicting-character-owners`;
- `ambiguous-scene-interval`;
- `orphaned-dialogue` (no active scene can be proven);
- `scene-needs-background-only-confirmation`.

Review queues must be queryable by composite, scene, alias, character, source site, and run. Never silently assign a likely name just to improve coverage.

### 14.6 Coverage metrics and tests

Publish per-run counts for:

- resolved/ambiguous/unresolved aliases;
- composites with verified/inferred/no character association;
- scenes with full, partial, review-required, and confirmed-background-only association;
- scenes with 0/1/2/3 selected dialogue rows and narrator-attributed lines;
- associations inherited through parents/scene groups;
- review items resolved, accepted, and outstanding.

Required fixtures/tests:

- two aliases resolving to one Character; unknown and colliding aliases;
- absent speaker → narrator versus unresolved dynamic speaker → review;
- multi-character and mixed-asset composites;
- same background used by mutually exclusive scenes with different speakers;
- label/call boundaries, scene changes mid-label, and nested-parent/scene-overlay inheritance;
- narrator-only scene requiring visual review versus confirmed background-only scene;
- deterministic maximum-three selection with speaker diversity and repeated dialogue;
- transparent character sprite receiving no dialogue context while a transparent scene overlay inherits it.

### 14.7 Phase 7 — association implementation

- [ ] Add `associate/characters.py` for Character/alias ingestion, normalization, narrator identity, and review generation.
- [ ] Add `associate/scenes.py` for execution-grounded scene intervals and multi-character ownership.
- [ ] Add `associate/dialogues.py` for speaker resolution, narration, and deterministic maximum-three selection.
- [ ] Add `associate/review.py` and SQLite views for unresolved/ambiguous associations and reviewer decisions.
- [ ] Migrate existing character definitions/ownership evidence without losing the current single-folder placement behavior.
- [ ] Replace lexical scene association with execution traces; retain inferred survey associations only with lower confidence and explicit review.
- [ ] Add the fixtures, coverage metrics, and full current-game association report; sample-review every confidence class and all unresolved alias types.

**Association gate:** every composite/scene has verified/inferred character evidence or an explicit review record; every dialogue has a resolved speaker or narrator/review classification; scene context is capped at three deterministic rows; no unresolved case is silently assigned.
