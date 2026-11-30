# Technology Stack

## Core Sections (Required)

### 1) Runtime Summary

| Area | Value | Evidence |
|------|-------|----------|
| Primary language | Python 3.14+ | `.python-version` (`3.14`); `pyproject.toml` (`requires-python = ">=3.14"`) |
| Runtime + version | CPython via `uv`/`mise`; Python 3.14 | `.python-version`; `mise.toml` (`python = "3.14"`) |
| Package manager | `uv` for installs/locking; `mise` for tool versions + tasks | `pyproject.toml` `[build-system]` uses `uv_build`; `mise.toml` `[tools]` + `[tasks.*]` |
| Module/build system | `uv_build` backend; top-level packages (`agent`, `cli`, `converter`) under `src/` | `pyproject.toml` `[tool.uv.build-backend] module-name = ["agent", "cli", "converter"]` |
| Compose authority | Bundled Ren'Py runtime from the game config; injected probe performs introspection only, no pixel rendering | `src/converter/compose/config.py`; `src/converter/compose/runtime_probe/` |
| Compose contract | Versionless strict runtime manifest and config, policy `capability`, WebP output, runtime-backed character sections | `src/converter/compose/README.md`; `src/converter/compose/runtime_manifest/`; `src/converter/compose/character_map.json` |

### 2) Production Frameworks and Dependencies

List only high-impact production dependencies (frameworks, data, transport, auth).

| Dependency | Version | Role in system | Evidence |
|------------|---------|----------------|----------|
| fastapi | >=0.163.0 | Web framework for the local NVIDIA rate-limit reverse proxy | `pyproject.toml` dependencies |
| uvicorn | >=0.54.0 | ASGI server that runs the NVIDIA proxy (`uvicorn.run`) | `pyproject.toml` dependencies; `src/agent/nvidia_proxy.py` |
| httpx | >=0.28.1 | HTTP client (proxy upstream calls; agent CLI proxy health checks) | `pyproject.toml` dependencies; `src/agent/cli.py`, `nvidia_proxy.py` |
| rpa-toolkit | git commit `435f202e...` | Ren'Py `.rpa` archive extraction and `.rpyc` decompilation | `pyproject.toml` dependencies; `src/converter/decompile/README.md` |
| numpy | >=2.5.5 | Tier 1 host compositor: premultiplied/uint blending of normalized layer stacks | `pyproject.toml` dependencies; `src/converter/compose/render/` |
| pillow | >=13.0.0 | Image classification during decompile scanning; Tier 1 crop/alpha/zoom and WebP encode/decode | `pyproject.toml` dependencies; `src/converter/decompile/scan.py`; `src/converter/compose/render/` |
| tiktoken | >=0.14.0 | Token counting for the OpenCode context-window monitor | `pyproject.toml` dependencies; `src/agent/monitor.py` |
| tqdm | >=4.70.1 | Progress bars for compose/apply/pipeline runs | `pyproject.toml` dependencies; `src/converter/__init__.py` |

### 3) Development Toolchain

| Tool | Purpose | Evidence |
|------|---------|----------|
| ruff | Linting/formatting (dev) | `pyproject.toml` `[dependency-groups] dev`; `CONTRIBUTING.md` required check `uv run ruff` |
| mypy | Static type checking (dev) | `pyproject.toml` `[dependency-groups] dev`; `CONTRIBUTING.md` required check `uv run mypy src/` |

### 4) Key Commands

```bash
uv sync                          # install dependencies (preferred)
uv run ruff                      # lint (zero errors required before PR)
uv run mypy src/                 # type check (zero issues required before PR)
mise run agent <profile>         # launch OpenCode with a model profile
mise run decompile               # decompile .rpyc + extract .rpa, write config.json
mise run compose                 # compose entry point (src/converter/compose/cli.py)
python -m converter.compose probe               # in-Ren'Py introspection, no rendering
python -m converter.compose compose [--dry-run] [--clean] [--clean-cache]
python -m converter.compose verify
python -m converter.compose apply
python -m converter.compose review
python -m converter.compose restore [--dry-run]  # restore game folder, keep composites
python -m agent <profile>        # agent CLI entry point (src/agent/__main__.py)
```

### 5) Environment and Config

- Config sources: `pyproject.toml`, `uv.lock`, `mise.toml`, `.python-version`, `src/agent/config.json` (bundled model profiles), `src/converter/config.json` (decompile-generated versionless GameConfig), `src/converter/compose/character_map.json` (curated character identities), `opencode.json` (auto-generated OpenCode project config).
- Required env vars: `NVIDIA_API_KEY` (required for NVIDIA profiles; set via `mise.local.toml` or environment — never commit), `GH_TOKEN` (for `gh` CLI auth — never commit).
- Deployment/runtime constraints: Python 3.14+; Ollama must be running locally for Ollama profiles (`ollama list`); NVIDIA proxy enforces ~36 RPM to stay under the 40 RPM quota; no Docker/containerization present. Compose phase 1 introspects inside the bundled Ren'Py runtime with no pixel rendering, then a deterministic `capability` router renders unique stacks only: Tier 1 host numpy/Pillow blending and WebP with `ProcessPoolExecutor` workers and a stack-hash cache, Tier 2 targeted Ren'Py proofs for transforms/ATL/matrixcolor/movie/text/Live2D. `compose --dry-run` is probe-free and reports cached versus unrendered stacks; apply publishes generated lookup proxies without editing live scripts. No real Ren'Py runtime is available in CI.

### 6) Evidence

- `.python-version`
- `mise.toml`
- `pyproject.toml`
- `uv.lock`
- `src/agent/config.json`
- `src/converter/config.json`
- `src/converter/compose/README.md`
- `CONTRIBUTING.md`

## Extended Sections (Optional)

None added — repository complexity does not justify optional sections.
