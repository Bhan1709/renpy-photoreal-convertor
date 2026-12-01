# Coding Conventions

## Core Sections (Required)

### 1) Naming Rules

| Item | Rule | Example | Evidence |
|------|------|---------|----------|
| Files | snake_case, lowercase, `.py` | `decompile_files.py`, `staging.py`, `discovery.py`, `nvidia_proxy.py` | `src/converter/decompile/`, `src/agent/` |
| Directories | lowercase, module/layer-based | `decompile/`, `utility/` | `src/converter/` tree |
| Functions/methods | snake_case | `find_game_folder`, `copy_game_files`, `extract_rpa_file`, `decompile_rpyc_files`, `scan_source_files`, `write_config`, `restore_decompile` | `src/converter/decompile/` |
| Types/dataclasses | PascalCase; frozen/immutable for result DTOs | `DecompileRun`, `ArchiveExtraction`, `RateLimiter`, `Profile` | `src/converter/decompile/flow.py`, `extract.py`; `src/agent/config.py` |
| Constants/env vars | UPPER_SNAKE_CASE for module constants | `CONFIG_PATH`, `GAME_FOLDER`, `RENPY_GAMES`, `PROXY_HOST`, `PROXY_PORT`, `MIN_INTERVAL_SECONDS`, `NVIDIA_API_KEY` | `src/converter/decompile/constants.py`; `src/agent/` |
| Modelfiles | lowercase names under `src/agent/Modelfiles/` | `qwen3vl128`, `qwen3vl16`, `qwen3vl32`, `qwen3vl64` | `src/agent/Modelfiles/` |

### 2) Formatting and Linting

- Formatter and linter: ruff (configured via `pyproject.toml` dev dependencies); type checker: mypy.
- Required pre-PR checks: `uv run ruff` and `uv run mypy src/`, both with zero errors/issues (`CONTRIBUTING.md` §7).
- Test command: `mise run test` (or `uv run pytest`).

### 3) Import and Module Conventions

- Relative imports within a package (`from .config import write_config`); absolute package imports from the repo root for cross-package use (`from converter.utility.immutability import freeze_mapping`).
- `__all__` is used by package and module APIs; `converter` and `converter.utility` export public APIs.
- Boundary data policy: config, result, and report values use typed DTOs with immutable nested collections where the payload is shared. Plain JSON dictionaries are transient parser/serializer representations only.
- Mutable-state policy: converter runtime state is instance-scoped or context-local. Module-level data containers are immutable tuples, frozensets, or mapping proxies; unknown module-level factories and mutable module-level constants are rejected by regression scans.
- Publication policy: the generated `src/converter/config.json` is replaced atomically. It carries exactly the documented keys; user-controlled values (`runtime_version`, `launcher_name`, `output_dir`, `report_dir`) are preserved from the previous config.

### 4) Error and Logging Conventions

- Error strategy by layer:
  - Agent: `ConfigError` for missing/invalid profiles or project config; CLI logs errors and returns non-zero exit codes.
  - Decompile: failures are reported through the CLI layer with a non-zero exit code and a human-readable message; `restore_decompile` returns a `dict[str, str]` status per affected path.
  - Utility: `UnsafePathError` in `src/converter/utility/safe_paths.py` for untrusted archive paths that escape their approved root.
- Logging style: `logging.getLogger(__name__)` module loggers; CLI uses `logging.basicConfig(level=logging.INFO, format="%(message)s")`; httpx logger suppressed to WARNING.
- Sensitive data: `NVIDIA_API_KEY` is never written to `opencode.json` (proxy uses `apiKey: "local-proxy"`); real keys stay in the environment.

### 5) Testing Conventions

- Test files live under `tests/` with feature-based `test_<area>.py` naming.
- Tests use pytest assertions with `tmp_path`, `monkeypatch`, and Typer's `CliRunner`.
- Tests must remain isolated from real game assets under `src/renpy_game/`.
- Coverage thresholds are not configured; pytest, Ruff, and mypy are CI gates.

### 6) Evidence

- `src/converter/decompile/README.md`
- `src/converter/decompile/config.py`, `flow.py`, `constants.py`
- `src/converter/utility/immutability.py`, `safe_paths.py`
- `src/agent/nvidia_proxy.py`, `src/agent/constants.py`, `src/agent/cli.py`
- `CONTRIBUTING.md` §7; `tests/`; `docs/codebase/TESTING.md`
- `.gitignore`

## Extended Sections (Optional)

Add only for large or inconsistent codebases:
- Language-specific strictness options: `[TODO]` — no `pyproject.toml` `[tool.ruff]` section was found at root; ruff/mypy rely on defaults/inline config (`[tool.mypy]` excludes `src/renpy_game/`).
