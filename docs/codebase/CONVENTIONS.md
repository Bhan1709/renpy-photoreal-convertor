# Coding Conventions

## 1) Naming Rules

| Item | Rule | Example | Evidence |
|------|------|---------|----------|
| Files | `snake_case.py` | `runtime_export.py`, `output_aliases` | `src/converter/composite/` |
| Functions/methods | `snake_case`; one leading underscore for private helpers | `_load_states`, `_condition`, `_render_origin` | `src/converter/composite/apply/dispatch.py` |
| Types/dataclasses | `PascalCase` | `DispatchState`, `OutputResolution`, `RunInfo` | `src/converter/composite/apply/`, `src/converter/composite/storage/db.py` |
| Constants/env vars | `UPPER_SNAKE_CASE` | `SCHEMA_VERSION`, `RENDER_CACHE_VERSION`, `RENPY_EXPORT_*` | `src/converter/composite/storage/schema.py`, `src/converter/composite/generator.py` |
| JSON fields | `snake_case`; semantic names over display names | `symbolic_overrides`, `produced_by`, `output_resolution` | `src/converter/composite/storage/schema.py` |

## 2) Formatting and Linting

- Formatter: no dedicated formatter configuration (such as Black) was found; do not reformat unrelated code.
- Linter: Ruff via `uv run ruff check`. No `[tool.ruff]` rule override was found, so Ruff's configured/default rule set applies.
- Type checker: `uv run mypy src/`; `src/renpy_game/` is excluded.
- Project policy requires zero Ruff errors and zero mypy issues before commit/PR.
- Prefer `pathlib.Path` over string path manipulation except at output/emission boundaries.
- Match existing line endings; do not normalize unrelated source bytes.

## 3) Import and Module Conventions

- Standard library imports first, third-party next, package-relative imports last.
- Within the composite package use explicit relative imports such as `from ..storage.db import stable_hash` and `from .dispatch import DispatchState`.
- Top-level packages are `agent`, `cli`, and `converter`; run from the repository root.
- Public helper functions used across modules should have clear contracts and docstrings; avoid circular dependencies between apply and storage where practical.

## 4) Error and Logging Conventions

- Do not silently substitute a default image, body, or store value. Unknown dispatch combinations must raise an explicit error or retain native behavior with a recorded reason.
- Runtime capture errors remain NDJSON `error` records; they are not converted into successful complete coverage.
- Host-side helpers raise `ValueError`/`TypeError` for malformed metadata, unsafe paths, or incompatible dispatch states.
- Application is dry-run first: blockers prevent all writes. Source hashes are verified before application.
- CLI messages should include the relevant composite/state/site and reason. Structured report fields should preserve evidence rather than only a boolean failure.
- Secrets are never logged or committed. `NVIDIA_API_KEY` and `GH_TOKEN` are environment/local-only values.

## 5) Data and Evidence Conventions

- `canonical_json` and `stable_hash` produce deterministic content identities.
- NDJSON is the raw worker journal; SQLite is derived state, not the only recovery source.
- Preserve raw evidence in `raw_json`/`metadata_json` even when normalized fields are added.
- Occurrence-level interaction ownership is preferred over filename matching.
- Native retention is an explicit strategy, not an error to hide.

## 6) Testing Conventions

- Tests live under `tests/` and are named `test_*.py`.
- Host tests use temporary directories and small synthetic NDJSON/SQLite fixtures; they do not require the real game.
- Engine-backed tests are opt-in with `RUN_ENGINE_SMOKE=1` and use disposable Ren'Py projects.
- Regression cases must include positive controls, not only invalid examples: valid siblings, valid resets, valid photo toggles, and native fallback behavior.
- Never assert an invalid/incomplete state is rendered or restored from cache.
- No coverage threshold was found in `pyproject.toml`; current gate is passing tests, Ruff, and mypy rather than a numeric coverage percentage. [ASK USER: should a coverage threshold be added?]

## 7) Evidence

- `pyproject.toml`
- `mise.toml`
- `src/converter/composite/storage/db.py`
- `src/converter/composite/apply/dispatch.py`
- `src/converter/composite/apply/game.py`
- `src/converter/composite/apply/report.py`
- `src/converter/composite/fingerprint.py`
- `src/converter/composite/integrity.py`
- `tests/test_composite_integrity.py`
- `tests/test_composite_storage.py`
