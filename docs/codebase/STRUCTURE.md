# Codebase Structure

## Core Sections (Required)

### 1) Top-Level Map

List only meaningful top-level directories and files.

| Path | Purpose | Evidence |
|------|---------|----------|
| `src/` | Source root; contains the `agent`, `cli`, `converter`, and `renpy_game` packages | `pyproject.toml` `[tool.uv.build-backend] module-name`; directory tree |
| `src/agent/` | OpenCode orchestration: profile launcher, NVIDIA proxy, context monitor, Modelfiles | `AGENTS.md` §4; `src/agent/README.md` |
| `src/cli/` | Shared CLI presentation, progress, theme, and interaction helpers | `src/cli/__init__.py`; `AGENTS.md` §4 |
| `src/converter/` | Ren'Py conversion toolkit: decompile, compose, restore, pipeline | `AGENTS.md` §4; `README.md` |
| `src/renpy_game/` | User-placed Ren'Py games (gitignored except `.gitkeep`) | `.gitignore`; `AGENTS.md` §5 |
| `AGENTS.md` | AI coding agent guidance (project purpose, env, layout, conventions, safety) | repository root |
| `README.md` | User-facing quick start, structure, pipeline overview, roadmap | repository root |
| `CHANGELOG.md` | Unreleased changes, including the v2 compose rewrite | repository root |
| `CONTRIBUTING.md` | Contribution guide: branch naming, conventional commits, required checks | repository root |
| `pyproject.toml` | Package config; production + dev dependencies; build backend | repository root |
| `uv.lock` | Locked dependency resolution | repository root |
| `mise.toml` | mise tool versions + task definitions (`agent`, `test`, `decompile`, `compose`) | repository root |
| `mise.local.toml` | Gitignored local env (e.g. `NVIDIA_API_KEY`, `GH_TOKEN`) — never commit | `.gitignore`; `AGENTS.md` §3 |
| `.python-version` | Python version pin (`3.14`) | repository root |
| `.gitignore` | Ignores caches, venv, `mise.local.toml`, `.vscode`, `src/renpy_game/*` | repository root |
| `opencode.json` | Auto-generated OpenCode project config (rewritten by agent CLI on profile launch) | `AGENTS.md` §3; `src/agent/cli.py` |
| `.agents/skills/` | OpenCode skill definitions (`context-map`, `conventional-branch`, `gh-attach`, `git-commit`, `make-repo-contribution`) | `AGENTS.md` §4; directory tree |
| `.githooks/pre-commit` | Pre-commit hook blocking commits on `main`/`master`/`develop` | `AGENTS.md` §5; `CONTRIBUTING.md` |
| `docs/codebase/` | Codebase-knowledge documentation (stack, structure, architecture, conventions, integrations, testing, concerns) | directory tree |

### 2) Entry Points

- Main agent entry: `src/agent/__main__.py` → `cli.app`, invoked as `python -m agent <profile>` or `mise run agent <profile>`; omit the profile for an interactive picker, or pass `stop-proxy` / `list-profiles` for maintenance.
- Compose CLI: `python -m converter.compose` exposes `compose`, `probe`, `verify`, `apply`, `review`, and `restore` commands; `mise run compose` runs the same entry point. `probe` is the in-Ren'Py introspection step (no rendering); `compose --dry-run` is probe-free and reports cached versus unrendered stacks.
- Other entry points: `src/converter/pipeline.py` → `python -m converter.pipeline`; `src/converter/decompile/` → `python -m converter.decompile`.
- `pyproject.toml` `[project.scripts]` defines `renpy-photoreal-vn-converter = "converter:main"`.

### 3) Module Boundaries

| Boundary | What belongs here | What must not be here |
|----------|-------------------|------------------------|
| `src/agent/` | Profile loading/validation (`config.py`), CLI launcher (`cli.py`), NVIDIA rate-limit proxy (`nvidia_proxy.py`), context monitor (`monitor.py`), constants, Modelfiles | Ren'Py asset processing, `.rpy`/`.rpa` handling, image compositing |
| `src/converter/` | Shared utilities (`utility/`: safe paths, immutability, atomic/CAS publication, manifest paths) plus `decompile`, `compose`, `restore` | OpenCode/profile/proxy logic |
| `src/converter/decompile/` | Discover game folders, stage files, extract `.rpa`, decompile `.rpyc`, scan image categories, write/load versionless `config.json` | Compositing, script rewriting, OpenCode launching |
| `src/converter/compose/` | Strict versionless config/domain models, editable curated character map, CLI, errors, two-phase orchestration, generated declarations, read-only review | Game discovery, `.rpa` extraction, `.rpyc` decompilation, OpenCode orchestration |
| `src/converter/compose/runtime_probe/` | Disposable workspace and injected probe that resolves displayables, harvests runtime-backed character evidence, and emits the authoritative versionless manifest; no pixel rendering | Rendering, apply, live script writes |
| `src/converter/compose/runtime_manifest/` | Strict versionless schema, reader, writer, validator | Rendering heuristics, apply, compatibility shims |
| `src/converter/compose/reachability/` | `Show`/`Scene` harvesting, condition dependency slicing, dedupe by `(canvas_size, normalized layer stack)` hash | Overriding runtime identity with static guesses |
| `src/converter/compose/resolution/` | `_duplicate` resolution, displayable-tree walking, expression and screen resolution | Approximate attribute or pixel decisions |
| `src/converter/compose/render/` | Deterministic capability router, Tier 1 numpy/Pillow compositor, Tier 2 targeted Ren'Py renderer, stack-hash cache, hashes | Manifest semantics, apply |
| `src/converter/compose/recipes/` | Canonical stack identity and generated `DynamicDisplayable` lookup-proxy declarations | Runtime probing, publication |
| `src/converter/compose/compose_pass/` | Introspection/routing/render orchestration, probe-free dry run, manifest verification | Live script rewrites |
| `src/converter/compose/apply_pass/` | Verified declaration/report publication | Editing existing live `.rpy` lines |
| `src/converter/compose/manifest/` | Runtime manifest loading | Manifest publication or compatibility shims |
| `src/converter/compose/review/` | Read-only provenance, diagnostics, and unresolved-stack summary | Mutating manifest or game files |
| `src/converter/restore/` | Journaled archive restoration and staged source-tree restoration | Composing new composites, decompiling |
| `src/renpy_game/` | User-placed game folders (e.g. `CampMourningWood-0.25.0.1-pc/`) | Committed game assets (`.gitignore` excludes `src/renpy_game/*`) |

### 4) Naming and Organization Rules

- File naming pattern: snake_case (e.g. `runner.py`, `schema.py`, `orchestrate.py`, `applier.py`, `nvidia_proxy.py`).
- Directory organization pattern: lowercase, module/layer-based (`agent/`, `cli/`, `converter/decompile/`, `converter/compose/`, `converter/restore/`, `converter/utility/`).
- Import conventions: relative imports within a package (`from .config import GameConfig`); absolute package imports from the repo root (`from converter.compose.config import load_config`).

### 5) Evidence

- `src/` directory tree
- `pyproject.toml` `[tool.uv.build-backend]`
- `mise.toml` `[tasks.*]`
- `src/converter/compose/README.md` (module responsibility division)
- `src/converter/decompile/README.md` (subpackage layout)

## Extended Sections (Optional)

None added — repository complexity does not justify optional sections.
