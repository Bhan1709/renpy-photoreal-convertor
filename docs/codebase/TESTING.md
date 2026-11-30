# Testing Patterns

## Core Sections (Required)

### 1) Test Stack and Commands

- Primary test framework: pytest (`pyproject.toml`).
- Assertion/mocking tools: pytest assertions, `tmp_path`, `monkeypatch`, and Typer's `CliRunner`.
- Commands:

```bash
mise run test                                   # run the complete suite
uv run pytest                                   # equivalent direct command
uv run pytest tests/test_runtime_manifest_contract.py
```

CI runs the same suite together with Ruff and mypy.

### 2) Test Layout

- Tests live under `tests/`, named `test_<area>.py`.
- `tests/conftest.py` provides shared schema-valid versionless runtime manifest fixtures; feature-specific helpers stay local to their module.
- Production code remains under `src/`.

| Test file | Coverage |
|-----------|----------|
| `tests/test_cli.py` | CLI exit codes and option propagation |
| `tests/test_decompile_config.py` | Config generation, preservation, and serialization |
| `tests/test_decompile_flow.py` | Staging, dry run, archive failures, and summaries |
| `tests/test_discovery.py` | Game-folder discovery, staged-output exclusion, context-local path caching |
| `tests/test_extract.py` | Extraction failures and path-traversal rejection |
| `tests/test_module_state_guards.py` | AST regression preventing mutable module-level runtime state |
| `tests/test_pipeline.py` | Pipeline delegation, config refresh, and dry run |
| `tests/test_restore_transaction.py` | Journaled archive/source restoration, nested publication, link rejection, rollback |
| `tests/test_runtime_manifest_contract.py` | Strict versionless manifest schema, immutability, character provenance, stack identity, routing decisions, and validation |
| `tests/test_runtime_pipeline_contract.py` | Stack dedupe, capability routing, Tier 1 host compositing, character output layout, generated declarations, apply, probe-free dry run |
| `tests/test_staging.py` | Supported-file staging and uppercase extensions |

### 3) Test Scope Matrix

| Scope | Covered? | Typical target | Notes |
|-------|----------|----------------|-------|
| Unit | Yes | Config normalization, manifest validation, path safety, stack dedupe, capability routing, CLI helpers | Fast, isolated tests |
| Integration | Partial | Compose contract with mocked probe/renderer boundaries, atomic publication, restore transaction, config flow | v2 manifest fixtures are strict but do not boot Ren'Py; observed-change CAS behavior is asserted |
| E2E | No | Full runtime introspection → routing → render → apply against a real bundled Ren'Py runtime | No real Ren'Py runtime is available in CI |

### 4) Mocking and Isolation Strategy

- `tmp_path` provides isolated game, config, and report directories.
- `monkeypatch` replaces probe execution, config loading, and publication boundaries without touching real game assets or launching a Ren'Py process.
- Schema-valid versionless runtime manifests drive resolution, dedupe, routing, compositing, character association, and apply assertions directly.
- Typer commands run through `CliRunner`, including nonzero exit codes and option propagation.
- Dry-run assertions verify that no probe is launched and no configured output is written.
- Tests must not read or write `src/renpy_game/` game assets.

### 5) Coverage and Quality Signals

- Coverage tooling and thresholds are not configured.
- CI quality gates: pytest, Ruff, and mypy.
- Known gaps: no real Ren'Py runtime in CI, so there is no bootable end-to-end probe, no real Tier 2 render (transforms/ATL/matrixcolor/movie/text/Live2D), and no interactive review session coverage. Multi-file replacement is sequential, and an uncooperating writer can still race after the final expected-content check; tests assert observed-change detection rather than kernel-level compare-and-swap semantics.

### 6) Evidence

- `pyproject.toml`: pytest dependency and configuration.
- `mise.toml`: `mise run test` task.
- `.github/workflows/ci.yml`: test step in CI.
- `tests/`: current automated test suite.
