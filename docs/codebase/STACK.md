# Technology Stack

## 1) Runtime Summary

| Area | Value | Evidence |
|------|-------|----------|
| Primary language | Python | `pyproject.toml` |
| Host runtime | Python **3.14+** | `.python-version`, `pyproject.toml`, `mise.toml` |
| Game runtime | **Ren'Py 8.3.2**, bundled Python 3.9-compatible hook environment | `src/converter/config.json`, `src/converter/composite/runtime_export.py` |
| Package manager | **uv** (`uv sync`, `uv run`) | `pyproject.toml`, `uv.lock`, `mise.toml` |
| Task runner | **mise** | `mise.toml` |
| Build system | `uv_build`; top-level packages `agent`, `cli`, `converter` | `pyproject.toml` |

The composite subsystem is not a web service. It is a local pipeline launched through Python/Typer commands. Ren'Py is used as the semantic/runtime authority for resolving images and executing witnesses.

## 2) Production Frameworks and Dependencies

| Dependency | Version | Role in system | Evidence |
|------------|---------|----------------|----------|
| pyvips[binary] | `>=3.2.0` | Fast layer decoding, transform, compositing, and WebP/PNG writing | `pyproject.toml`, `src/converter/composite/renderer.py` |
| Pillow | `>=13.0.0` | Image inspection and fallback rendering | `pyproject.toml`, `src/converter/composite/renderer.py` |
| typer | `>=0.29.1` | Composite and agent command-line interfaces | `pyproject.toml`, `src/converter/composite/__main__.py` |
| rpa-toolkit | pinned Git commit `435f202e...` | Ren'Py archive/script decompilation | `pyproject.toml`, `src/converter/decompile/` |
| fastapi | `>=0.163.0` | Agent-side integration, not required by composite generation | `pyproject.toml`, `src/agent/` |
| uvicorn | `>=0.54.0` | Agent-side local server runtime, not required by composite generation | `pyproject.toml`, `src/agent/` |
| httpx | `>=0.28.1` | Agent-side model/proxy calls, not required by composite generation | `pyproject.toml`, `src/agent/` |
| numpy | `>=2.5.5` | Shared numerical support | `pyproject.toml` |
| tqdm | `>=4.70.1` | Progress display | `pyproject.toml`, `src/cli/`, `src/converter/utility/` |
| rich | `>=15.0.0` | CLI presentation | `pyproject.toml`, `src/cli/` |
| prompt-toolkit / questionary | `>=3.0.53` / `>=2.1.1` | Interactive command prompts | `pyproject.toml`, `src/cli/` |
| tiktoken | `>=0.14.0` | Agent context accounting | `pyproject.toml`, `src/agent/` |

SQLite is provided by Python's standard-library `sqlite3` module, not a separate server or ORM.

## 3) Development Toolchain

| Tool | Purpose | Evidence |
|------|---------|----------|
| pytest | Host unit/regression tests and opt-in Ren'Py integration tests | `pyproject.toml`, `tests/`, `mise.toml` |
| Ruff | Lint and import/style checks | `pyproject.toml`, `mise.toml` |
| mypy | Static type checking of `src/` | `pyproject.toml`, `mise.toml` |
| GitHub Actions | Runs tests, Ruff, and mypy | `.github/workflows/ci.yml` |

## 4) Key Commands

```bash
uv sync
mise run composite
mise run test
mise run test-integration
uv run ruff check
uv run mypy src/
```

Useful composite-specific commands:

```bash
python -m converter.composite --help
python -m converter.composite.apply --help
python -m converter.composite.storage --help
```

## 5) Environment and Config

- Main game config: `src/converter/config.json` (paths, Ren'Py executable/version, launcher, output/report directories).
- Tool/task config: `mise.toml`, `pyproject.toml`.
- Optional local secrets: `NVIDIA_API_KEY` for NVIDIA model profiles and `GH_TOKEN` for GitHub CLI. They belong in environment variables or gitignored local config, **never in committed files**.
- `opencode.json` is auto-generated model/profile config, not static composite schema documentation.
- Ren'Py 7.x is not supported by the Python-3 composite hooks; Ren'Py 8.x is required.

## 6) Evidence

- `pyproject.toml`
- `uv.lock`
- `mise.toml`
- `.python-version`
- `src/converter/config.json`
- `src/converter/composite/runtime_export.py`
- `src/converter/composite/renderer.py`
- `.github/workflows/ci.yml`
