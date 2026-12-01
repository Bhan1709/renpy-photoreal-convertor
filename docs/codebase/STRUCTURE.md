# Codebase Structure

## Core Sections (Required)

### 1) Top-Level Map

List only meaningful top-level directories and files.

| Path | Purpose | Evidence |
|------|---------|----------|
| `src/` | Source root; contains the `agent`, `cli`, `converter`, and `renpy_game` packages | `pyproject.toml` `[tool.uv.build-backend] module-name`; directory tree |
| `src/agent/` | OpenCode orchestration: profile launcher, NVIDIA proxy, context monitor, Modelfiles | `AGENTS.md` §4; `src/agent/README.md` |
| `src/cli/` | Shared CLI presentation, progress, theme, and interaction helpers | `src/cli/__init__.py`; `AGENTS.md` §4 |
| `src/converter/` | Ren'Py conversion toolkit: decompile stage plus shared utilities | `AGENTS.md` §4; `README.md` |
| `src/renpy_game/` | User-placed Ren'Py games (gitignored except `.gitkeep`) | `.gitignore`; `AGENTS.md` §5 |
| `AGENTS.md` | AI coding agent guidance (project purpose, env, layout, conventions, safety) | repository root |
| `README.md` | User-facing quick start, structure, pipeline overview, roadmap | repository root |
| `CHANGELOG.md` | Unreleased changes | repository root |
| `CONTRIBUTING.md` | Contribution guide: branch naming, conventional commits, required checks | repository root |
| `pyproject.toml` | Package config; production + dev dependencies; build backend | repository root |
| `uv.lock` | Locked dependency resolution | repository root |
| `mise.toml` | mise tool versions + task definitions (`agent`, `test`, `decompile`) | repository root |
| `mise.local.toml` | Gitignored local env (e.g. `NVIDIA_API_KEY`, `GH_TOKEN`) — never commit | `.gitignore`; `AGENTS.md` §3 |
| `.python-version` | Python version pin (`3.14`) | repository root |
| `.gitignore` | Ignores caches, venv, `mise.local.toml`, `.vscode`, `src/renpy_game/*` | repository root |
| `opencode.json` | Auto-generated OpenCode project config (rewritten by agent CLI on profile launch) | `AGENTS.md` §3; `src/agent/cli.py` |
| `.agents/skills/` | OpenCode skill definitions (`context-map`, `conventional-branch`, `gh-attach`, `git-commit`, `make-repo-contribution`) | `AGENTS.md` §4; directory tree |
| `.githooks/pre-commit` | Pre-commit hook blocking commits on `main`/`master`/`develop` | `AGENTS.md` §5; `CONTRIBUTING.md` |
| `docs/codebase/` | Codebase-knowledge documentation (stack, structure, architecture, conventions, integrations, testing, concerns) | directory tree |

### 2) Entry Points

- Main agent entry: `src/agent/__main__.py` → `cli.app`, invoked as `python -m agent <profile>` or `mise run agent <profile>`; omit the profile for an interactive picker, or pass `stop-proxy` / `list-profiles` for maintenance.
- Decompile entry: `src/converter/decompile/` → `python -m converter.decompile` or `mise run decompile`; the interactive menu offers `clean`, `decompile`, and `clean-decompile`.
- `pyproject.toml` `[project.scripts]` defines `renpy-photoreal-vn-converter = "converter:main"`.

### 3) Module Boundaries

| Boundary | What belongs here | What must not be here |
|----------|-------------------|------------------------|
| `src/agent/` | Profile loading/validation (`config.py`), CLI launcher (`cli.py`), NVIDIA rate-limit proxy (`nvidia_proxy.py`), context monitor (`monitor.py`), constants, Modelfiles | Ren'Py asset processing, `.rpy`/`.rpa` handling |
| `src/converter/` | Shared utilities (`utility/`: safe paths, immutability, tqdm) plus `decompile` | OpenCode/profile/proxy logic |
| `src/converter/decompile/` | Discover game folders, stage files, extract `.rpa`, decompile `.rpyc`, scan image categories, write/load `config.json`, undo a decompile run | Compositing, script rewriting, OpenCode launching |
| `src/converter/utility/` | Immutable JSON helpers, portable path containment rules, tqdm progress reporting | Game discovery, archive extraction, schema semantics |
| `src/renpy_game/` | User-placed game folders (e.g. `CampMourningWood-0.25.0.1-pc/`) | Committed game assets (`.gitignore` excludes `src/renpy_game/*`) |

### 4) Naming and Organization Rules

- File naming pattern: snake_case (e.g. `decompile_files.py`, `staging.py`, `nvidia_proxy.py`).
- Directory organization pattern: lowercase, module/layer-based (`agent/`, `cli/`, `converter/decompile/`, `converter/utility/`).
- Import conventions: relative imports within a package (`from .config import write_config`); absolute package imports from the repo root (`from converter.utility.immutability import freeze_mapping`).

### 5) Evidence

- `src/` directory tree
- `pyproject.toml` `[tool.uv.build-backend]`
- `mise.toml` `[tasks.*]`
- `src/converter/decompile/README.md` (subpackage layout)

## Extended Sections (Optional)

None added — repository complexity does not justify optional sections.
