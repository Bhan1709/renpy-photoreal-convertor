# Coding Conventions

## Core Sections (Required)

### 1) Naming Rules

| Item | Rule | Example | Evidence |
|------|------|---------|----------|
| Files | snake_case, lowercase, `.py` | `runner.py`, `schema.py`, `orchestrate.py`, `applier.py`, `nvidia_proxy.py` | `src/converter/compose/`, `src/converter/decompile/`, `src/agent/` |
| Directories | lowercase, module/layer-based | `runtime_probe/`, `runtime_manifest/`, `reachability/`, `resolution/`, `render/`, `recipes/` | `src/converter/compose/` tree |
| Functions/methods | snake_case | `run_probe`, `harvest_show_scene`, `slice_conditions`, `dedupe_stacks`, `route_capability`, `composite_stack`, `compose`, `apply`, `restore_rpy_files` | `src/converter/compose/`; `src/converter/decompile/` |
| Types/dataclasses | PascalCase; frozen/immutable for config, manifest, domain, and report DTOs | `GameConfig`, `RuntimeManifest`, `StackRecord`, `CandidateRecord`, `ComposeError`, `RateLimiter`, `Profile` | `src/converter/compose/config.py`, `runtime_manifest/schema.py`, `errors.py`; `src/agent/config.py` |
| Constants/env vars | UPPER_SNAKE_CASE for module constants | `CHARACTER_MAP_PATH`, `PROBE_PROGRESS_TOTAL`, `PROXY_HOST`, `PROXY_PORT`, `MIN_INTERVAL_SECONDS`, `NVIDIA_API_KEY` | `src/converter/compose/character_map.py`, `runtime_probe/runner.py`; `src/agent/` |
| Modelfiles | lowercase names under `src/agent/Modelfiles/` | `qwen3vl128`, `qwen3vl16`, `qwen3vl32`, `qwen3vl64` | `src/agent/Modelfiles/` |

### 2) Formatting and Linting

- Formatter and linter: ruff (configured via `pyproject.toml` dev dependencies); type checker: mypy.
- Required pre-PR checks: `uv run ruff` and `uv run mypy src/`, both with zero errors/issues (`CONTRIBUTING.md` §7).
- Test command: `mise run test` (or `uv run pytest`).

### 3) Import and Module Conventions

- Relative imports within a package (`from .config import GameConfig`, `from .errors import ConfigError`); absolute package imports from the repo root for cross-package use (`from converter.compose.config import load_config`).
- `__all__` is used by package and module APIs; `converter.compose` and `converter.restore` export public APIs.
- Boundary data policy: config, runtime manifest, domain, and report values use frozen typed DTOs with immutable nested collections. Public constructors validate scalar/container types, reject unexpected fields, and copy nested inputs. Plain JSON dictionaries are transient parser/serializer representations only. The versionless manifest has no compatibility aliases, optional legacy sections, or field-presence bookkeeping; versionless config rejects obsolete fields and carries a single `capability` policy.
- Mutable-state policy: converter runtime state is instance-scoped or context-local. Module-level data containers are immutable tuples, frozensets, or mapping proxies; lock registries are created per operation and passed explicitly. Intentional framework singletons are allowlisted; unknown module-level factories and mutable module-level constants are rejected by regression scans.
- Publication policy: generated attribute-aware `DynamicDisplayable` lookup proxies and the adoption report are published from a verified runtime manifest through one expected-content compare-and-swap transaction. The proxies fall back to the original displayable so dynamic `show eileen sad` keeps working; live script lines stay untouched. Filesystem replacement is not a portable kernel-level atomic primitive, so a writer that ignores converter locks can still race after the final check; documentation must not overstate the boundary. `compose --dry-run` runs no probe, writes no configured outputs, and reports cached versus unrendered unique stacks.

### 4) Error and Logging Conventions

- Error strategy by layer:
  - Agent: `ConfigError` for missing/invalid profiles or project config; CLI logs errors and returns non-zero exit codes.
  - Compose: `ComposeError` base with `ConfigError`, `RuntimeProbeError`, `ManifestError`, `ResolutionError`, `RenderError`, `ApplyError`, and `VerificationError` (`src/converter/compose/errors.py`). Fail-closed diagnostics and unresolved stacks are reported rather than guessed pixels.
  - Restore: `RestoreError` in `src/converter/restore/errors.py`; functions return `dict[str, str]` status per affected path. Archive restoration uses one journaled content-CAS transaction; source restoration stages a sibling tree and rejects link traversal.
- Logging style: `logging.getLogger(__name__)` module loggers; CLI uses `logging.basicConfig(level=logging.INFO, format="%(message)s")`; httpx logger suppressed to WARNING.
- Sensitive data: `NVIDIA_API_KEY` is never written to `opencode.json` (proxy uses `apiKey: "local-proxy"`); real keys stay in the environment.

### 5) Testing Conventions

- Test files live under `tests/` with feature-based `test_<area>.py` naming.
- Tests use pytest assertions with `tmp_path`, `monkeypatch`, and Typer's `CliRunner`.
- Tests must remain isolated from real game assets under `src/renpy_game/`.
- Manifest, dedupe, routing, render, recipe, and apply tests use strict versionless runtime manifest fixtures; no test boots a full Ren'Py runtime because none is available in CI. Tests assert strict schema rejection, proof requirements, probe-free dry-run behavior, observed-change CAS detection, and fail-closed unresolved stacks. The residual final-check race is described as a limitation, not asserted impossible.
- Coverage thresholds are not configured; pytest, Ruff, and mypy are CI gates.

### 6) Evidence

- `src/converter/compose/README.md`
- `src/converter/compose/config.py`, `runtime_manifest/schema.py`, `errors.py`
- `src/converter/compose/runtime_probe/`, `resolution/`, `reachability/`, `render/`, `recipes/`, `apply_pass/applier.py`
- `src/converter/restore/errors.py`, `src/agent/nvidia_proxy.py`, `src/agent/constants.py`, `src/agent/cli.py`
- `CONTRIBUTING.md` §7; `tests/`; `docs/codebase/TESTING.md`
- `.gitignore`

## Extended Sections (Optional)

Add only for large or inconsistent codebases:
- Language-specific strictness options: `[TODO]` — no `pyproject.toml` `[tool.ruff]` section was found at root; ruff/mypy rely on defaults/inline config (`[tool.mypy]` excludes `src/renpy_game/`).
