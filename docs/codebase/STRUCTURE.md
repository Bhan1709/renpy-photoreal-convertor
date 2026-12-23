# Codebase Structure

## 1) Top-Level Map

| Path | Purpose | Evidence |
|------|---------|----------|
| `src/agent/` | OpenCode launch profiles, model/proxy orchestration, conversation monitoring | `src/agent/cli.py`, `src/agent/README.md` |
| `src/cli/` | Shared CLI output and interaction helpers | `src/cli/` |
| `src/converter/decompile/` | Game discovery, staging, archive extraction, and `.rpyc` decompilation | `src/converter/decompile/README.md` |
| `src/converter/composite/` | Composite discovery, runtime capture, rendering, integrity, SQLite, and application | `src/converter/composite/README.md` |
| `src/converter/utility/` | Immutable JSON and safe-path helpers | `src/converter/utility/` |
| `src/renpy_game/` | User-provided games and generated composite data; mostly gitignored | `AGENTS.md`, `.gitignore` |
| `tests/` | Host and opt-in engine-backed tests | `pyproject.toml`, `tests/` |
| `docs/codebase/` | Junior-friendly architecture and maintenance guide | this directory |

### Composite package map

| Path | Responsibility |
|------|----------------|
| `__main__.py` | `python -m converter.composite` CLI and interactive task menu |
| `workflow.py` | Resume/replay, review, and cleanup workflows |
| `config.py`, `models.py` | Run configuration and shared dataclasses |
| `parser.py` | Staged Ren'Py image/displayable parsing |
| `generator.py` | End-to-end orchestration: introspection, replay, render, cache, manifests |
| `runtime_export.py` | Ren'Py introspection hook and shard cache |
| `playthrough.py` | Live targeted witness capture and shard reading |
| `merge.py` | Definition/state planning, witness merge, interaction partitioning, review |
| `fingerprint.py` | Ordered visual identity and stable composite identity |
| `renderer.py` | pyvips/Pillow compositing and encoding |
| `manifest.py` | Human-readable composite/character/scene report writing |
| `integrity.py`, `validation/integrity_rules.json` | Reachability/completeness policy |
| `gui_filter.py` | Declared GUI-only component/state filtering |
| `apply/` | Dispatch emitters, source rewriting, application report, output ledger |
| `storage/` | SQLite schema, ingestion, evidence, substitution matrix, path identity |
| `associate/` | Character/scene/dialogue association ingestion and review models |
| `explorer/` | Bounded engine-checkpoint exploration spike and vertical slice |
| `validation/` | Regression cases and semantic comparison tools |

## 2) Entry Points

- Main composite generation: `python -m converter.composite` → `src/converter/composite/__main__.py`.
- Decompile/stage: `python -m converter.decompile` → `src/converter/decompile/__main__.py`.
- Agent launcher: `python -m agent` → `src/agent/__main__.py`.
- SQLite/application helpers: `src/converter/composite/apply/`, `src/converter/composite/storage/`.
- Preferred task shortcuts: `mise run decompile`, `mise run composite`, `mise run test`, `mise run test-integration`.

Configuration selects the staged game; there is no required `--game` argument. `src/converter/config.json` supplies the paths.

## 3) Module Boundaries

| Boundary | What belongs here | What must not be here |
|----------|-------------------|------------------------|
| Runtime capture | NDJSON definitions/usages/witnesses, execution provenance | Image encoding, SQL application policy |
| Planner/merge | Ordered components, GUI ownership, interaction partition, state identity | Ren'Py source rewriting |
| Renderer | Pixel composition, transforms, output origins, WebP/PNG bytes | Execution reachability decisions |
| Integrity | Valid/incomplete/unreachable/unsupported/part classifications | Arbitrary image completion or borrowing layers |
| Storage | Run lifecycle, states/usages/evidence, substitution matrix | Direct pixel compositing |
| Apply | Ren'Py dispatch/source plans, native retention, output closure | Guessing defaults, writing during dry-run |

## 4) Naming and Organization Rules

- Python files/functions use `snake_case.py` / `snake_case()`.
- Private helpers conventionally begin with one underscore, for example `_load_states`, `_condition`, `_render_origin`.
- Data objects use `PascalCase` dataclasses such as `DispatchState` and `OutputResolution`.
- Subdirectories follow feature responsibility (`apply`, `storage`, `validation`, `explorer`), not web-controller conventions.
- Relative imports are used inside the composite package.
- Generated outputs live under `src/renpy_game/game/composites`; source code does not live there.

## 5) Evidence

- `src/converter/composite/__main__.py`
- `src/converter/composite/generator.py`
- `src/converter/composite/runtime_export.py`
- `src/converter/composite/playthrough.py`
- `src/converter/composite/merge.py`
- `src/converter/composite/apply/game.py`
- `src/converter/composite/storage/schema.py`
- `src/converter/decompile/README.md`
