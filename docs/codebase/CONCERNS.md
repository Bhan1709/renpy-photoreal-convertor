# Codebase Concerns

## Core Sections (Required)

### 1) Top Risks (Prioritized)

| Severity | Concern | Evidence | Impact | Suggested action |
|----------|---------|----------|--------|------------------|
| high | `rpa-toolkit` installed from a git commit SHA; if the reference becomes unreachable, `uv sync` breaks | `pyproject.toml` (`rpa-toolkit @ git+https://github.com/regiellis/rpa-toolkit.git@435f202e...`) | Dependency availability / build breakage | Pin to a released PyPI version or vendor the package |
| high | No end-to-end decompile fixture against a real Ren'Py game | `tests/`; `TESTING.md`; `.github/workflows/ci.yml` | Errors unique to real archives or obfuscated scripts can go undetected | Add a small synthetic archive fixture that exercises extraction and decompilation |
| med | `NVIDIA_API_KEY` secret handling; key must never be committed | `AGENTS.md` §3; `.gitignore` (`mise.local.toml`) | Credential leakage | Keep `mise.local.toml` gitignored; never add real keys to tracked files |
| med | `opencode.json` is auto-generated and overwritten by the agent CLI | `AGENTS.md` §3; `src/agent/cli.py` `_write_project_config` | Lost manual configuration changes | Treat `opencode.json` as generated; edit only for local testing |
| med | Modelfile `PARAMETER num_ctx` must match `context_limit` in `src/agent/config.json` | `AGENTS.md` §5 | Context-window monitoring may be inaccurate | Keep Modelfiles and config in sync |
| med | Game assets and extracted archives are large and gitignored | `.gitignore`; `src/renpy_game/` | Converter state is not reproducible from the repo alone | Keep `src/renpy_game/*` out of commits; users supply their own games |
| med | Archive member paths are untrusted input | `src/converter/utility/safe_paths.py`; `src/converter/decompile/extract.py` | A malicious or malformed archive could write outside the game root | Keep containment checks on every extracted member; reject rather than sanitize |

### 2) Technical Debt

| Debt item | Why it exists | Where | Risk if ignored | Suggested fix |
|-----------|---------------|-------|-----------------|---------------|
| Limited archive/decompile coverage | Tests use mocks and synthetic archives but do not boot a real Ren'Py game | `tests/`; `TESTING.md` | Extraction and decompilation failures may remain undetected | Add a synthetic archive fixture |
| Unchecked roadmap items (ComfyUI integration, example workflow JSON, additional Modelfiles, photoreal pipeline rebuild) | Planned features not yet implemented | `README.md` 🚧 Roadmap | Scope creep / stale roadmap | Prioritize or remove roadmap items |

### 3) Security Concerns

| Risk | OWASP category (if applicable) | Evidence | Current mitigation | Gap |
|------|--------------------------------|----------|--------------------|-----|
| `NVIDIA_API_KEY` exposure | N/A (secret management) | `AGENTS.md` §3; `.gitignore` (`mise.local.toml`) | `mise.local.toml` is gitignored; key read from env only | No formal secret injection/rotation |
| No auth on local NVIDIA proxy | N/A | `src/agent/nvidia_proxy.py` (binds `127.0.0.1:8000`) | Loopback-only binding | No additional auth; loopback is the boundary |
| Archive extraction writes to the live game folder | N/A | `src/converter/decompile/extract.py` | Every member path is containment-checked before extraction | Extracted archives are not sandboxed from the rest of the game tree |

### 4) Performance and Scaling Concerns

| Concern | Evidence | Current symptom | Scaling risk | Suggested improvement |
|---------|----------|-----------------|-------------|-----------------------|
| Large `archive.rpa` (~937 MB observed) and image assets | `src/converter/decompile/` | Disk usage; extract/decompile I/O | Large games slow down decompile | None — inherent to asset size |
| Staging copies the whole game tree on every run | `src/converter/decompile/staging.py` | The staged folder is recreated cleanly each run | Re-running on a large game re-copies every asset | Keep the staged folder disposable; do not edit it in place |
| ~36 RPM NVIDIA proxy rate limit | `src/agent/nvidia_proxy.py` `MIN_INTERVAL_SECONDS = 1.65`; `AGENTS.md` §5 | Throughput capped for NVIDIA profiles | NVIDIA-bound workflows are slow by design | Do not bypass or raise the rate limit (`AGENTS.md` §5) |

### 5) Fragile/High-Churn Areas

| Area | Why fragile | Safe change strategy |
|------|-------------|----------------------|
| `src/converter/decompile/config.py` | The generated `config.json` is the contract between the decompile stage and every later consumer | Keep the emitted key set fixed; change it with `tests/test_decompile_config.py` |
| `src/converter/decompile/staging.py` | Decides which files are copied out of the source game | Keep the supported-extension list explicit and covered by `tests/test_staging.py` |
| `src/converter/utility/safe_paths.py` | Containment rules protect live game folders from untrusted archive paths | Add a failing test before relaxing any rule |
| `src/converter/decompile/extract.py` | Writes extracted archive members into the live game tree | Verify on a copy; never bypass the containment check |
| `src/agent/nvidia_proxy.py` | Rate limiting is the boundary with NVIDIA's 40 RPM quota | Do not raise the limit without a stated reason |
| `mise.toml` | Central task definitions; changes affect all developer workflows | Coordinate task changes |

### 6) Evidence

- `tests/`; `TESTING.md`
- `pyproject.toml` (rpa-toolkit git dependency; dev group = mypy, pytest, ruff)
- `CONTRIBUTING.md` §7 (required checks)
- `README.md` 🚧 Roadmap
- `AGENTS.md` §3, §5
- `src/converter/decompile/`, `src/converter/utility/`
- `src/agent/nvidia_proxy.py`, `src/agent/cli.py`, `src/agent/config.py`
- `.gitignore`, `.python-version`, `mise.toml`
- `src/converter/config.json`; `.github/workflows/ci.yml`

## Extended Sections (Optional)

None added.
