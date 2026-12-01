# Testing Patterns

## Core Sections (Required)

### 1) Test Stack and Commands

- Primary test framework: pytest (`pyproject.toml`).
- Assertion/mocking tools: pytest assertions, `tmp_path`, `monkeypatch`, and Typer's `CliRunner`.
- Commands:

```bash
mise run test                                   # run the complete suite
uv run pytest                                   # equivalent direct command
uv run pytest tests/test_decompile_config.py
```

CI runs the same suite together with Ruff and mypy.

### 2) Test Layout

- Tests live under `tests/`, named `test_<area>.py`.
- Feature-specific helpers stay local to their module; there is no shared `conftest.py`.
- Production code remains under `src/`.

| Test file | Coverage |
|-----------|----------|
| `tests/test_cli.py` | CLI exit codes and option propagation |
| `tests/test_decompile_config.py` | Config generation, preservation, and serialization |
| `tests/test_decompile_flow.py` | Staging, dry run, archive failures, and summaries |
| `tests/test_discovery.py` | Game-folder discovery, staged-output exclusion, context-local path caching |
| `tests/test_extract.py` | Extraction failures and path-traversal rejection |
| `tests/test_module_state_guards.py` | AST regression preventing mutable module-level runtime state |
| `tests/test_staging.py` | Supported-file staging and uppercase extensions |

### 3) Test Scope Matrix

| Scope | Covered? | Typical target | Notes |
|-------|----------|----------------|-------|
| Unit | Yes | Config normalization, path safety, archive extraction, staging, CLI helpers | Fast, isolated tests |
| Integration | Partial | Decompile flow with mocked archive/decompile boundaries, config flow | Staged output is asserted; the source game is never touched |
| E2E | No | Full decompile against a real bundled Ren'Py game | No game assets are available in CI |

### 4) Mocking and Isolation Strategy

- `tmp_path` provides isolated game and config directories.
- `monkeypatch` replaces archive extraction, decompilation, and discovery boundaries without touching real game assets.
- Typer commands run through `CliRunner`, including nonzero exit codes and option propagation.
- Dry-run assertions verify that no files or configuration are written.
- Tests must not read or write `src/renpy_game/` game assets.

### 5) Coverage and Quality Signals

- Coverage tooling and thresholds are not configured.
- CI quality gates: pytest, Ruff, and mypy.
- Known gaps: no real Ren'Py game is available in CI, so there is no end-to-end decompile fixture; obfuscated or unsupported scripts are treated as a failed preparation run rather than being asserted.

### 6) Evidence

- `pyproject.toml`: pytest dependency and configuration.
- `mise.toml`: `mise run test` task.
- `.github/workflows/ci.yml`: test step in CI.
- `tests/`: current automated test suite.
