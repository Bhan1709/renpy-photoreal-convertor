# Codebase Concerns

## 1) Top Risks (Prioritized)

### High

| Concern | Evidence | Impact | Suggested action |
|---------|----------|--------|------------------|
| Parity can report success without comparing anything. The runner ignores the engine subprocess return code, and the checker returns success when the engine directory has zero PNGs because `failed` stays zero. | `validation/validate_parity.py`, `validation/parity_check.py` | An engine crash, timeout, hook failure, or empty probe can produce a false-green parity result. | Require subprocess success, a minimum sample count, and explicit engine/composite coverage. Treat zero samples as failure and add empty-directory/failure tests. |
| Partial, truncated, or failed-capture generation can still exit successfully. The CLI fails only on selected rendered/runtime/strict flags, and playthrough success can mean "some states, not timed out." | `composite/__main__.py`, `generator.py`, `playthrough.py` | CI and users can treat incomplete or failed evidence capture as a successful conversion. | Implement `--require-complete`; make strict mode require engine success, expected completion, zero capture errors, and non-partial coverage. |
| Generation JSON, SQLite, and application reports are separate stage snapshots with no shared run/application correlation. The current `summary.json` says `apply_ready=false`; the current SQLite and dry-run report say `apply_ready=true`. | `reports/summary.json`, `reports/usage_index.json`, `reports/application-dry-run.json`, `storage/db.py` | Operators or automation can read the wrong readiness verdict. | Publish an atomic `current.json` with `run_id`, `application_id`, stage, schema, timestamps, and artifact hashes. Keep shard metrics separate from aggregate metrics. |
| Malformed or truncated NDJSON records can be skipped, advance the resume offset, and still mark a source complete. | `storage/ingest.py`, `runtime_export.py`, `playthrough.py` | Lost definitions, states, or usages can be invisible while the run proceeds toward `complete`. | Count malformed lines, persist errors, fail ingestion, and leave the source incomplete until final metadata validates. |
| Cache identity is metadata-based, not content-based, and renderer semantics are not fingerprinted. | `runtime_export.py`, `generator.py` | An in-place asset change preserving size/mtime, or an unbumped renderer change, can reuse stale evidence or pixels. | Hash source bytes; include hook/renderer/encoder/runtime identities; persist output hashes. |
| Apply-readiness checks that an output exists, not that its content matches; emitted classification is substring-based. | `storage/schema.py`, `apply/game.py`, `apply/verify.py`, `apply/closure.py` | A truncated or replaced image can pass. A path in a comment or unrelated text can falsely count as emitted. | Persist expected output hashes, verify before dry-run/write, and use explicit emitter-generated reference sets. |
| The storage CLI advertises reusable run IDs, but `create_run` always inserts and raises on an existing ID. Resume counters/frontier accounting also has defects. | `storage/cli.py`, `storage/db.py`, `storage/ingest.py` | Multiple shards and interrupted/resumed ingestion cannot use the advertised CLI path safely. | Make `create_run` get-or-create with provider/options validation; persist/query per-source state and fix frontier resume logic. |

### Medium

| Concern | Evidence | Impact | Suggested action |
|---------|----------|--------|------------------|
| `lifecycle=complete` can mean "bounded exploration closed under a special rule," not full exploration. The current run has a carried-total cap fired and `coverage_partial=true`. | `reports/summary.json`, `storage/db.py`, `composite/plan.md` | Completeness and application readiness are easy to conflate. | Expose coverage status and application readiness as separate first-class fields. |
| Schema v6 normalized dispatch/alias evidence, but future writers could reintroduce duplicated `reason_json` payloads. | `storage/usage_evidence.py`, `storage/matrix.py`, `reports/matrix.sqlite` | Regression would restore matrix/export/backup costs. | Preserve normalized writers, compact application loading, and public-matrix parity/cardinality tests. |
| Multi-file application is per-file atomic, not application-atomic, and compilation is optional. | `apply/game.py`, `apply/cli.py` | Disk/process/compile failure can leave a partially modified clean copy or an applied project that does not compile. | Stage the complete application and publish/swap as a unit, or journal rollback. Require compilation for successful written applications. |
| Some validation/audit tools use name-only identities even though duplicate definition names exist. | `validation/compare_shards.py`, `validation/parity_check.py`, `integrity.py` | They can compare or report the wrong definition. | Use `definition_id`/`definition_key`; fail on ambiguous name matches and add duplicate fixtures. |
| The local NVIDIA proxy is unauthenticated, and `stop-proxy` trusts a PID reported by health. | `agent/nvidia_proxy.py`, `agent/constants.py`, `agent/cli.py` | A local process can consume paid quota or induce termination through PID reuse. | Require a random bearer token, restrict upstream paths, and verify process identity/start time before signaling. |
| The conversation monitor targets a legacy OpenCode JSON path and writes full plaintext transcripts to an unignored `logs/conversations` directory. | `agent/monitor.py`, `.gitignore` | The safeguard may not work with current OpenCode; where it works, sensitive content could be committed accidentally. | Use the supported OpenCode data source, ignore/redact/permission/retain backups, and add tests. |
| CI has important blind spots: no engine execution, no coverage metric, one OS, and little direct agent/proxy/monitor coverage. | `.github/workflows/ci.yml`, `mise.toml`, `tests/` | Security, malformed-input, Windows-path, and real-engine regressions can pass CI. | Add a Windows job, coverage policy, agent tests, corruption tests, and a portable engine-backed job. |
| High-risk behavior is concentrated in very large modules. `runtime_export.py` is about 7,400 LOC and embeds the Ren'Py hook; `generator.py` and `merge.py` are each over 2,100 LOC. | current source inventory | Large review surfaces and difficult hook testing increase regression risk. | Move the hook to a versioned resource and split orchestration/cache/planning/rendering responsibilities. |
| Replay can be hash-seed sensitive; controlled runs are stable with `PYTHONHASHSEED=0`, but an earlier replay produced different attribute variants. | `merge.py`, benchmark repeatability runs | Semantic variants can differ across processes even when output closure matches. | Make merge ordering explicit and add repeatability digests across hash seeds. |
| Large generation JSON artifacts are written directly rather than atomically. | `manifest.py`, `generator.py` | A crash can leave a truncated or mixed-generation manifest. | Use temp-file plus `os.replace`, artifact hashes, and a final completion marker. |

### Low / hardening

| Concern | Evidence | Impact | Suggested action |
|---------|----------|--------|------------------|
| Archive-isolation recovery trusts paths from marker JSON without proving both are under approved roots. | `runtime_export.py` | A corrupted marker could move unrelated directories. | Validate source/destination roots and marker identity. |
| The install path depends on a Git-pinned package, and CI does not explicitly assert lockfile freshness. | `pyproject.toml`, `.github/workflows/ci.yml` | Installation can break if the remote disappears; lock drift may be missed. | Vendor/publish where practical and use `uv sync --locked`. |

## 2) Technical Debt

| Debt item | Why it exists | Where | Risk if ignored | Suggested fix |
|-----------|---------------|-------|-----------------|---------------|
| Mixed stage snapshots in `reports/` | JSON generation reports, SQLite, and application reports evolved separately | `src/renpy_game/game/composites/reports/` | Wrong artifact can be treated as current | Add a correlated atomic current manifest |
| Manual cache versions | Cache keys initially tracked file metadata plus hand-bumped versions | `runtime_export.py`, `generator.py` | Semantic changes can reuse stale results | Content-hash inputs and implementation identities |
| Large embedded Ren'Py hook | Runtime export accumulated capture logic in one Python file | `runtime_export.py` | Hard to review, test, and version | Extract a versioned hook resource |
| Legacy roadmap and generated config assumptions | README roadmap still describes future work while composite exists | `README.md`, `opencode.json` | Intent/reality drift | Keep roadmap current and treat generated config as disposable |
| Legacy v5 reason payloads | Older databases may still carry repeated state-ID payloads until refreshed | `storage/matrix.py`, `storage/usage_evidence.py` | Old databases remain large until normalized | Run a matrix refresh and compaction; v6 preserves legacy reads during migration |

## 3) Security Concerns

| Risk | Category | Evidence | Current mitigation | Gap |
|------|----------|----------|--------------------|-----|
| Local proxy can use the injected NVIDIA key without authentication | Local access control | `src/agent/nvidia_proxy.py`, `src/agent/constants.py` | Binds to loopback | Loopback is not authentication |
| `stop-proxy` trusts health-reported PID | Local process safety | `src/agent/cli.py` | Service-name match | PID/start-time identity is not verified |
| Conversation backups may contain prompts/tool output | Sensitive data handling | `src/agent/monitor.py`, `.gitignore` | Feature is local | Legacy source path, plaintext output, unignored directory, no redaction/retention |
| Secrets in environment/local config | Secret management | `AGENTS.md`, `.gitignore` | `mise.local.toml` is ignored; no committed key found | No formal injection/rotation policy |
| Archive extraction paths | Untrusted path handling | `src/converter/utility/safe_paths.py`, `src/converter/decompile/extract.py` | Strong containment checks and traversal rejection | Current implementation is a safeguard, not a known gap |
| Game modification/legal handling | Licensing / data safety | `AGENTS.md`, `src/converter/decompile/flow.py` | Staged copy, dry-run application, no source-game modification by decompile | Users must still only process games they have rights to modify |

## 4) Performance and Scaling Concerns

| Concern | Evidence | Current symptom | Scaling risk | Suggested improvement |
|---------|----------|-----------------|--------------|----------------------|
| SQLite evidence growth | `storage/usage_evidence.py`, `reports/matrix.sqlite` | v6 reduced the previous database from about 458 MB to 121 MB; the current apply-ready store is about 112 MB | Larger games need cardinality and refresh-memory checks | Keep evidence normalized and benchmark refresh/export scaling |
| Large JSON reports | `generator.py`, `manifest.py`, `reports/composites.json` | About 47 MB `composites.json`, direct writes | Slow I/O and crash/truncation risk | Atomic writes, hashes, completion marker |
| Large game assets | `src/renpy_game/` | ~937 MB archive observed in scan | Staging/extraction I/O scales with game size | Keep staged output disposable and document disk requirements |
| Expensive cold exploration/render | `generator.py`, `runtime_export.py`, caches | Warm canonical regeneration is fast; cold runs are costly | Larger games increase cold-run cost | Preserve cache semantics and add cold/warm benchmarks |
| Evidence duplication across modules | `generator.py`, `merge.py`, `storage/matrix.py` | Planning, cache, and reporting logic overlap | More places to maintain the same rules | Extract typed interfaces and shared evidence models |

## 5) Fragile / Large Change Surfaces

| Area | Why fragile | Safe change strategy |
|------|-------------|----------------------|
| `src/converter/composite/runtime_export.py` | Very large module with embedded engine hook and cache/recovery logic | Test hook contracts, cache identity, malformed shards, and isolation before changes |
| `src/converter/composite/generator.py` | Combines planning, rendering, caching, manifests, and exit policy | Preserve strict/complete behavior and cache-version semantics; add regression tests |
| `src/converter/composite/merge.py` | Defines state identity, interaction ownership, and witness merge semantics | Use positive and invalid execution controls before changing merge rules |
| `src/converter/composite/storage/matrix.py` | Decides usage substitution and writes large evidence payloads | Test duplicate definitions, aliases, native retention, and matrix size behavior |
| `src/converter/composite/apply/closure.py` | Classifies emitted/native/application-gap outcomes | Add corrupt-output and comment-only-reference regression cases |
| `src/converter/composite/validation/parity_check.py` | Acceptance gate can be empty and name matching is ambiguous | Add zero-sample and duplicate-name failure tests |
| `src/agent/nvidia_proxy.py` | Rate limit and paid API boundary | Do not bypass limits; add auth and process-identity tests |
| `src/agent/monitor.py` | Session storage and sensitive transcript handling | Add source-path, redaction, retention, and ignore-rule tests |

## 6) Confirmed Safeguards and Non-Issues

Do not treat these as current high-severity defects:

- Archive path traversal is strongly mitigated by `src/converter/utility/safe_paths.py` and `src/converter/decompile/extract.py`.
- Decompile preparation works on a staged copy, not the source game.
- Application defaults to dry-run, rejects live configured folders for writes, and checks source/output containment.
- SQLite uses transactions, foreign keys, integrity checks, WAL, and resumable ingestion; the current database passes integrity and foreign-key checks.
- Explicit trusted-shard reuse is documented as a trust boundary, not a freshness guarantee.
- `converter:main` is a real common entry point in `pyproject.toml` and `src/converter/__init__.py`.

## 7) Operational Limitations

- Full-game coverage is not proven. The current generation summary reports `walk_truncated=true` and `coverage_partial=true`; application readiness is a bounded-model statement.
- Finite exploration cannot guarantee exhaustive coverage for arbitrary Ren'Py games.
- Engine-backed integration depends on the local staged sample/runtime and is not reproducible in ordinary CI.
- The current `composite-ac54e725fa0fa728` store is internally valid, complete, and apply-ready. Mixed-stage JSON/SQLite correlation remains a concern only when optional exports are enabled.

## 8) Evidence

- `src/converter/composite/validation/validate_parity.py`
- `src/converter/composite/validation/parity_check.py`
- `src/converter/composite/__main__.py`
- `src/converter/composite/generator.py`
- `src/converter/composite/playthrough.py`
- `src/converter/composite/storage/db.py`
- `src/converter/composite/storage/ingest.py`
- `src/converter/composite/storage/cli.py`
- `src/converter/composite/storage/matrix.py`
- `src/converter/composite/storage/schema.py`
- `src/converter/composite/apply/game.py`
- `src/converter/composite/apply/verify.py`
- `src/converter/composite/apply/closure.py`
- `src/converter/composite/manifest.py`
- `src/converter/composite/runtime_export.py`
- `src/converter/composite/validation/`
- `src/converter/composite/plan.md`
- `src/agent/nvidia_proxy.py`
- `src/agent/cli.py`
- `src/agent/monitor.py`
- `src/converter/utility/safe_paths.py`
- `src/converter/decompile/extract.py`
- `src/converter/decompile/flow.py`
- `src/renpy_game/game/composites/reports/`
- `.github/workflows/ci.yml`
- `.gitignore`
- `pyproject.toml`
