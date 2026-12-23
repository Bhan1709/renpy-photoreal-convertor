# Testing Patterns

## 1) Test Stack and Commands

| Area | Value | Evidence |
|------|-------|----------|
| Framework | pytest **9.2.0** | `pyproject.toml`, `uv.lock` |
| Host runtime | Python **3.14+** | `pyproject.toml`, `.python-version` |
| Test discovery | `tests/`, files named `test_*.py` | `pyproject.toml` `[tool.pytest.ini_options]` |
| Additional options | `addopts = "-ra"`, `pythonpath = ["src"]` | `pyproject.toml` |

Common commands:

```bash
mise run test                 # uv run pytest
mise run test-integration     # opt-in Ren'Py engine-backed selection
mise run check                # pytest -q, ruff check, mypy src/
uv run pytest tests/test_composite_storage.py
uv run pytest tests/test_composite_main.py
```

`tests/test_composite_main.py` isolates every composite CLI flag and interactive action with a fake generator, including all GUI modes and invalid combinations. Real CLI verification used separate gitignored output roots for cold introspection, cleanup, resume/benchmark, and full resume with JSON export; production outputs were not cleaned or rewritten. The full benchmark path also has a regression ensuring `runtime-bench` never enters the runtime-failure log path.

CI runs Ruff, mypy, and the normal pytest suite on Ubuntu. It does **not** set `RUN_ENGINE_SMOKE` or invoke `mise run test-integration`, so engine-backed tests are skipped in CI. Evidence: `.github/workflows/ci.yml`.

The integration task sets `RUN_ENGINE_SMOKE=1` and selects seven files explicitly. There is currently no `engine` pytest marker and no working `-m engine` selection. Evidence: `mise.toml`, composite test files, and the planned marker in `src/converter/composite/plan.md`.

## 2) Test Layout

All current tests are flat under `tests/`; there is no shared current `conftest.py`, no `tests/__init__.py`, and no `Test*` classes. Helpers are local, usually underscore-prefixed functions.

Static source inventory:

| Group | Files | Test functions | Inferred collected cases |
|-------|------:|---------------:|-------------------------:|
| Composite | 23 | 401 | 417 |
| Core/decompile/CLI | 7 | 30 | 49 |
| **Total** | **30** | **431** | **466** |

The current suite contains **466 tests**. A normal host run passed **448** and skipped **18** engine-gated tests; engine tests remain collected but do not execute without `RUN_ENGINE_SMOKE`.

### Composite test groups

| Group | Representative files | What they cover |
|-------|----------------------|-----------------|
| Storage and lifecycle | `test_composite_storage.py` | Schema, foreign keys, resumable ingest, finalization, matrix refresh, storage CLI |
| Planning and integrity | `test_composite_merge.py`, `test_composite_integrity.py`, `test_composite_integrity_pipeline.py` | State planning, usage mapping, integrity/standalone policy, regression packs |
| Rendering and identity | `test_composite_fingerprint.py`, `test_composite_renderer.py`, `test_composite_parity.py` | Ordered visual identity, transforms, z-order, structural negative controls |
| Generation and caches | `test_composite_generator.py`, `test_composite_runtime_export.py`, `test_composite_workflow.py` | Synthetic generation, shard reuse, hook contracts, cache isolation, replay staging, cleanup, and review classification |
| Application | `test_composite_apply.py`, `test_composite_apply_cli.py`, `test_composite_game_apply.py` | Matrix application, dry-run default, per-file replacement/backup, idempotence, blockers |
| Dispatch and screens | `test_composite_dispatch.py`, `test_composite_attributes.py`, `test_composite_screens.py` | Exact dispatch, aliases, frontiers, screen wrappers, native fallback, real compile |
| Exploration | `test_composite_explorer_spike.py`, `test_composite_explorer_vertical_slice.py`, `test_composite_playthrough_smoke.py` | Checkpoint protocol, bounded real route, witness records, explicit non-coverage claims |
| Parsing/GUI/association | `test_composite_parser.py`, `test_composite_gui_filter.py`, `test_composite_association.py` | Script parsing, GUI classification/filter modes, character/scene/dialogue association |

Core/decompile files remain focused on CLI behavior, discovery, configuration, staging, extraction safety, and module-state policy: `test_cli.py`, `test_decompile_config.py`, `test_decompile_flow.py`, `test_discovery.py`, `test_extract.py`, `test_module_state_guards.py`, and `test_staging.py`.

## 3) Test Scope Matrix

| Scope | Status | Typical target | Notes |
|-------|--------|----------------|-------|
| Host unit | Yes | Parsers, fingerprints, integrity policy, SQLite ingestion, GUI filtering, application planning | Synthetic files, temporary SQLite databases, monkeypatched boundaries |
| Host integration | Yes | Merge-to-generator integrity flow, synthetic application flows, generator manifests | Multi-module but no real Ren'Py engine |
| Engine-backed integration | Opt-in | Real Ren'Py 8.x compile/execution, playthroughs, explorer routes, screen interactions | Requires local runtime/game; skipped in normal CI |
| Full-game E2E | No | Complete real-game decompile, generation, and application | The explorer route is bounded and explicitly does not claim full-game coverage |
| Python code coverage | No configured metric | Not measured | No pytest-cov/coverage config or threshold |

`RUN_ENGINE_SMOKE` gates real-engine work. Most files treat any non-empty value as enabled, while several require exactly `"1"`; the supported task value is `RUN_ENGINE_SMOKE=1`. A collection-only run confirmed the seven integration files select **88 tests**; source inspection shows only 14 functions actually launch or compile against the real engine, while the rest are host/static tests selected by file. Those 14 engine functions were not rerun during documentation validation.

## 4) Mocking and Isolation Strategy

- There is no mocking plugin and no `unittest.mock` usage.
- Built-in `tmp_path` is the main isolation mechanism.
- `monkeypatch.setattr` replaces archive extraction, discovery, decompilation, engine/runtime calls, config writes, hard-link behavior, and merge boundaries.
- Small handwritten fakes and `SimpleNamespace` objects stand in for archives, configs, and results.
- Synthetic data includes NDJSON shards, SQLite databases, `.rpy` scripts, and Pillow-generated images.
- Typer `CliRunner` is used for CLI exit codes and option propagation.
- Real-engine tests use disposable projects, isolated saves, and the helper in `src/converter/composite/apply/verify.py` refuses to compile into the runtime's own game.
- The shared behavioral integrity fixture is `src/converter/composite/validation/regression_cases.json`; it is intentionally engine-free.

Host tests generally avoid real game assets, but not every test avoids `src/renpy_game/`: one runtime-export cache test writes under the configured `composite-cache` location, and opt-in engine tests read the staged game/runtime. Do not assume host tests are safe to point at an irreplaceable game.

## 5) Coverage and Quality Signals

- No Python coverage plugin, configuration, report, or numeric threshold is configured.
- Required quality gates are pytest, Ruff, and mypy (`mise run check`, `CONTRIBUTING.md`, CI).
- Runtime words such as `coverage` and `coverage_partial` describe explored game/visual states, not Python code coverage.
- Three schema-v6 regressions cover normalized dispatch deduplication/public export parity, legacy-v5 fallback/refresh, and compact application loading. Two workflow regressions cover replay staging/cleanup scope and review classification. The integration task still selects 88 cases as described above.
- Known gaps: no real archive/decompile E2E, no full-game E2E, no CI engine execution, no full real-game application-plus-compile test, and no Python coverage metric. [ASK USER: should Python coverage reporting and a threshold be added?]

## 6) Testing Conventions and Safety Rules

- Add regression cases with both positive controls and invalid controls: valid siblings, valid resets, native fallbacks, and unsupported/incomplete states.
- Never assert that an invalid, incomplete, or unreachable state is rendered or restored from cache.
- Preserve native behavior in tests for conflicts, missing art, ambiguous layouts, and animation.
- Application tests must prove dry-run safety first: no write is acceptable when a blocker exists.
- Keep engine-backed tests opt-in and disposable; never require a user's live game folder to be modified.
- Add evidence-backed cases before changing integrity rules or cache identity.

## 7) Evidence

- `pyproject.toml`
- `uv.lock`
- `mise.toml`
- `.github/workflows/ci.yml`
- `CONTRIBUTING.md`
- `tests/`
- `src/converter/composite/validation/regression_cases.json`
- `src/converter/composite/apply/verify.py`
- `src/converter/composite/plan.md`
- `src/converter/composite/README.md`
