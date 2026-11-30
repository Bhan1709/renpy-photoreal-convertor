# Codebase Concerns

## Core Sections (Required)

### 1) Top Risks (Prioritized)

| Severity | Concern | Evidence | Impact | Suggested action |
|----------|---------|----------|--------|------------------|
| high | No bootable end-to-end runtime introspection → routing → render → apply fixture | `tests/`; `TESTING.md`; `.github/workflows/ci.yml` | Errors unique to a real bundled Ren'Py runtime can go undetected | Add a small synthetic fixture that runs the v2 probe and a Tier 2 render in a disposable copy |
| high | Tier 2 rendering depends on the runtime environment | `src/converter/compose/runtime_probe/runner.py`; `src/converter/compose/render/` | Headless runs without a real video driver cannot prove transforms/ATL/matrixcolor/movie/text/Live2D stacks | Keep Tier 2 narrow, report unresolved stacks, never use `SDL_VIDEODRIVER=dummy` for rendering |
| high | `rpa-toolkit` installed from a git commit SHA; if the reference becomes unreachable, `uv sync` breaks | `pyproject.toml` (`rpa-toolkit @ git+https://github.com/regiellis/rpa-toolkit.git@435f202e...`) | Dependency availability / build breakage | Pin to a released PyPI version or vendor the package |
| med | `NVIDIA_API_KEY` secret handling; key must never be committed | `AGENTS.md` §3; `.gitignore` (`mise.local.toml`) | Credential leakage | Keep `mise.local.toml` gitignored; never add real keys to tracked files |
| med | `opencode.json` is auto-generated and overwritten by the agent CLI | `AGENTS.md` §3; `src/agent/cli.py` `_write_project_config` | Lost manual configuration changes | Treat `opencode.json` as generated; edit only for local testing |
| med | Modelfile `PARAMETER num_ctx` must match `context_limit` in `src/agent/config.json` | `AGENTS.md` §5 | Context-window monitoring may be inaccurate | Keep Modelfiles and config in sync |
| med | Game assets and extracted archives are large and gitignored | `.gitignore`; `src/renpy_game/` | Converter state is not reproducible from the repo alone | Keep `src/renpy_game/*` out of commits; users supply their own games |
| med | Attribute-aware `DynamicDisplayable` proxies must preserve dynamic `show eileen sad` behavior | `src/converter/compose/recipes/`, `apply_pass/` | A missing proxy branch or bad fallback can break live image statements | Verify proxy lookup and original-displayable fallback before adoption; keep live scripts untouched |
| med | Expected-content publication is not a kernel-level compare-and-swap | `src/converter/utility/atomic.py` | An uncooperating writer can race after the final check; sequential replacement can expose intermediate state | Keep cooperating writers under shared locks and document the residual race |

### 2) Technical Debt

| Debt item | Why it exists | Where | Risk if ignored | Suggested fix |
|-----------|---------------|-------|-----------------|---------------|
| Limited probe/routing integration coverage | Tests validate strict versionless manifest fixtures and mocked boundaries but do not boot Ren'Py or exercise Tier 2 rendering | `tests/`; `TESTING.md` | Capability-routing and renderer failures may remain undetected | Add synthetic probe and Tier 2 fixtures |
| Unchecked roadmap items (ComfyUI integration, example workflow JSON, additional Modelfiles, CI runtime fixture) | Planned features not yet implemented | `README.md` 🚧 Roadmap | Scope creep / stale roadmap | Prioritize or remove roadmap items |

### 3) Security Concerns

| Risk | OWASP category (if applicable) | Evidence | Current mitigation | Gap |
|------|--------------------------------|----------|--------------------|-----|
| `NVIDIA_API_KEY` exposure | N/A (secret management) | `AGENTS.md` §3; `.gitignore` (`mise.local.toml`) | `mise.local.toml` is gitignored; key read from env only | No formal secret injection/rotation |
| No auth on local NVIDIA proxy | N/A | `src/agent/nvidia_proxy.py` (binds `127.0.0.1:8000`) | Loopback-only binding | No additional auth; loopback is the boundary |
| Runtime probe executes game scripts in a disposable workspace | N/A | `src/converter/compose/runtime_probe/runner.py` | Workspace copy, limits, strict versionless manifest contract, no rendering in phase 1 | Probe must never write configured outputs or live game scripts |

### 4) Performance and Scaling Concerns

| Concern | Evidence | Current symptom | Scaling risk | Suggested improvement |
|---------|----------|-----------------|-------------|-----------------------|
| Large `archive.rpa` (~937 MB observed) and image assets | `src/converter/decompile/` | Disk usage; extract/decompile I/O | Large games slow down decompile | None — inherent to asset size |
| Reachability across layered-image attributes is enormous | `src/converter/compose/reachability/` | Condition slicing and stack dedupe are required before rendering | Poor slicing causes time/memory failures | Tune probe limits and inspect unresolved diagnostics per game |
| Rendering identical stacks repeatedly | `src/converter/compose/render/` | Without dedupe, the same `(canvas_size, normalized layer stack)` can be rendered many times | Disk/time cost grows with usages rather than unique stacks | Keep hash-based dedupe and the stack-hash cache enabled |
| Tier 2 renders are slower and display-dependent | `src/converter/compose/render/` | Transforms/ATL/matrixcolor/movie/text/Live2D need the runtime | Wide fallback defeats the host fast path | Keep the capability router strict and report unresolved cases honestly |
| ~36 RPM NVIDIA proxy rate limit | `src/agent/nvidia_proxy.py` `MIN_INTERVAL_SECONDS = 1.65`; `AGENTS.md` §5 | Throughput capped for NVIDIA profiles | NVIDIA-bound workflows are slow by design | Do not bypass or raise the rate limit (`AGENTS.md` §5) |

### 5) Fragile/High-Churn Areas

| Area | Why fragile | Safe change strategy |
|------|-------------|----------------------|
| `src/converter/compose/runtime_probe/` | Owns disposable workspace setup, interpreter launch, limits, runtime character evidence, and versionless manifest capture | Keep probe changes small; verify no configured output is written and no live script is touched |
| `src/converter/compose/runtime_manifest/schema.py`, `validate.py` | Strict versionless schema is the contract between probe, router, review, and apply | Change with schema/validation tests; no compatibility aliases |
| `src/converter/compose/reachability/` and `resolution/` | `_duplicate` resolution, condition slicing, and stack normalization feed the dedupe hash | Compare identity against runtime-resolved displayables; never widen a hash key without proof |
| `src/converter/compose/render/` | Capability routing, host compositing, cache, and Tier 2 fallback are correctness-critical | Keep routing deterministic; validate new capabilities before moving them to Tier 1 |
| `src/converter/compose/apply_pass/applier.py` | Publishes generated `DynamicDisplayable` proxies into the live game folder | Verify on a copy; keep expected-content CAS checks intact |
| `src/converter/compose/cli.py`, `review/` | Command surface and read-only manifest summary | Keep dry run probe-free and review side-effect free; cover commands with `CliRunner` |
| `mise.toml` | Central task definitions; changes affect all developer workflows | Coordinate task changes |

### 6) Compose efficiency and routing concerns (v2)

| Concern | Evidence | Current symptom | Suggested improvement / expert question |
|---------|----------|-----------------|------------------------------------------|
| Rendering before dedupe wasted work | Phase 1 dedupes by `(canvas_size, normalized layer stack)` hash before any renderer is invoked | Usages that resolve to the same stack must not create duplicate WebP files | Dedupe in the probe phase and cache by the same hash |
| Screen and condition states create large stacks | `Show`/`Scene` harvesting from `renpy.game.script.all_stmts`, condition dependency slicing | Unbounded combinations can exhaust time or memory | Slice conditions by real dependencies and report unresolved stacks instead of enumerating products |
| One policy must be authoritative | Versionless config has a single `capability` policy | Split policies can disagree about which renderer owns a stack | Validate the policy before routing and record the decision in the runtime manifest |
| Workers and cache must be wired | Config carries worker count and cache settings; render phase consumes them | Inert settings hide real cost | Pass workers/cache into the compositor and key cache entries by stack hash |
| No real runtime in CI | `TESTING.md`; `.github/workflows/ci.yml` | Tier 2 and probe behavior are covered only by fixtures and mocks | Add a synthetic Ren'Py fixture when a real runtime becomes available in CI |

### 7) Evidence

- `src/converter/compose/README.md`
- `tests/`; `TESTING.md`
- `pyproject.toml` (rpa-toolkit git dependency; dev group = mypy, pytest, ruff)
- `CONTRIBUTING.md` §7 (required checks)
- `README.md` 🚧 Roadmap
- `AGENTS.md` §3, §5
- `src/converter/compose/runtime_probe/`, `runtime_manifest/`, `reachability/`, `resolution/`, `render/`, `apply_pass/`
- `src/agent/nvidia_proxy.py`, `src/agent/cli.py`, `src/agent/config.py`
- `.gitignore`, `.python-version`, `mise.toml`
- `src/converter/config.json`; `.github/workflows/ci.yml`

## Extended Sections (Optional)

None added.
