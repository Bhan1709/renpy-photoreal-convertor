# External Integrations

## 1) Integration Inventory

| System | Type | Purpose | Auth model | Criticality | Evidence |
|--------|------|---------|------------|-------------|----------|
| Ren'Py runtime | Local game engine | Resolve definitions, execute labels/screens/actions, capture actual displayable state | Local files only; no credentials | High | `src/converter/config.json`, `runtime_export.py`, `playthrough.py` |
| NDJSON journals | Local append-only data | Introspection and witness evidence, crash recovery, replay | Filesystem paths and source hashes | High | `runtime_export.py`, `storage/ingest.py` |
| SQLite | Embedded database | Run/state/usage/evidence storage, substitution matrix, application reports | `PRAGMA foreign_keys=ON`; host writer only | High | `storage/schema.py`, `storage/db.py` |
| pyvips / libvips | Native image library | Fast layer compositing and WebP/PNG output | Local process pool | High | `renderer.py`, `generator.py` |
| Pillow | Image library | Inspection and fallback rendering | Local only | Medium | `renderer.py` |
| Ollama / NVIDIA models | Optional agent services | Agent launch profiles, not required by composite generation | Environment/local config; never committed | Optional | `src/agent/`, `AGENTS.md` |
| GitHub CLI | Optional contribution tooling | Issues/PRs, not needed by composite generation | `GH_TOKEN` environment/local config | Optional | `AGENTS.md`, `CONTRIBUTING.md` |

The composite pipeline does not require a web API, message queue, Docker service, or cloud database.

## 2) Data Stores

| Store | Role | Access layer | Key risk | Evidence |
|-------|------|--------------|----------|----------|
| `reports/matrix.sqlite` | Canonical run/state/usage/application store | `converter.composite.storage.connect` | Stale state if rebuilt incorrectly; use transactions and integrity checks | `storage/schema.py`, `storage/db.py` |
| `reports/shards/*.ndjson` | Introspection and witness journals | `runtime_export`, `playthrough`, `storage.ingest` | Partial/capped exploration can be reused accidentally; preserve metadata | `runtime_export.py`, `playthrough.py` |
| `composite-cache/introspect/` | Metadata-census-keyed introspection cache | `runtime_export._introspect_cache_key` | Hook/game/options changes must invalidate; in-place bytes changed without size/mtime may not | `runtime_export.py` |
| `composite-cache/render/` | Per-state render cache and origin sidecars | `generator._render_cache_key` | Renderer/profile/integrity changes must invalidate; in-place asset bytes changed without size/mtime may not; cross-volume links fail without copy fallback | `generator.py` |
| `composites/reports/*.json` | Optional `--export-json` manifests, summary, unresolved review, dry-run summary | `generator`, `apply.report` | JSON and SQLite can describe different stages; compare lifecycle carefully | `generator.py`, `apply/report.py` |

## 3) Secrets and Credentials Handling

- `NVIDIA_API_KEY` and `GH_TOKEN` may be supplied through environment variables or gitignored local config. Their values must never be committed or printed in this documentation.
- `mise.local.toml` is gitignored and must not carry real credentials into commits.
- `opencode.json` is auto-generated model config and should not contain profile secrets.
- No credential is required for local composite generation, Ren'Py execution, SQLite, pyvips, or NDJSON replay.

## 4) Reliability and Failure Behavior

- Runtime worker errors are captured in NDJSON and summarized; a failed runtime does not silently use the less faithful static parser unless `allow_static_fallback=True`.
- Introspection has configurable timeouts and internal budgets. A partial shard may be salvaged, but it remains explicitly partial.
- Explicit shard staging/reuse validates phase integrity and rejects fatal shards before cleaning output directories.
- Cache hits restore bytes by hardlink where possible and copy on link failure; a failed link/copy leaves the task renderable instead of silently missing output.
- Application is dry-run-first and blocker-gated, but actual multi-file writes are currently per-file atomic rather than one cross-file transaction.
- Known ingestion gap: malformed/truncated NDJSON records can be skipped and a source still marked complete; see `CONCERNS.md`.
- `coverage_partial=true` is not hidden by cache hits or by `apply_ready=true`.

## 5) Observability for Integrations

- NDJSON records carry source sites, execution values, components, errors, and capture limits.
- `summary.json` includes phase timings, cache counters, coverage caps, unresolved counts, and integrity census.
- `unresolved_review.json` explains unrendered candidates and art gaps.
- SQLite `integrity_findings`, `errors`, and `frontiers` expose failure/coverage conditions.
- `application_reports.matrix_json.output_closure` provides the final emitted/native/gap census.
- There is no centralized metrics server or tracing backend; evidence is local and file-based.

## 6) Evidence

- `src/converter/config.json`
- `src/converter/composite/runtime_export.py`
- `src/converter/composite/playthrough.py`
- `src/converter/composite/generator.py`
- `src/converter/composite/renderer.py`
- `src/converter/composite/storage/schema.py`
- `src/converter/composite/storage/db.py`
- `src/converter/composite/storage/ingest.py`
- `src/converter/composite/apply/report.py`
- `AGENTS.md`
