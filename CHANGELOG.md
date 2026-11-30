# Changelog

All notable changes to the Ren'Py Photoreal VN Converter are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this project adheres
to [Semantic Versioning](https://semver.org/).

## [Unreleased]

> **Current-state note:** compose is being rebuilt as an inverted two-phase
> pipeline. Phase 1 performs in-Ren'Py runtime introspection with no pixel
> rendering: it resolves displayables with `_duplicate()`, walks displayable
> trees into normalized layer stacks, harvests `Show`/`Scene` combinations from
> `renpy.game.script.all_stmts`, slices conditions by their dependencies, and
> deduplicates by `(canvas_size, normalized layer stack)` hash before rendering.
> Phase 2 is a deterministic capability router that renders only unique stacks:
> Tier 1 uses a host NumPy/Pillow compositor (premultiplied/uint blending,
> integer offsets/crop/alpha/zoom, WebP, `ProcessPoolExecutor`, cache by stack
> hash); Tier 2 uses a targeted Ren'Py proof renderer for transforms/ATL,
> matrixcolor, movie, text, and Live2D, cached by the runtime proof's byte hash.
> Host-capable stacks skip the expensive runtime pixel proof; the probe records
> `proof_sha256` when it does write a proof so recipe construction need not
> re-read and re-hash every PNG. Adoption publishes attribute-aware
> generated `DynamicDisplayable` lookup proxies with fallback to the original
> displayable. The manifest and config are versionless and validated strictly
> by field shape; compose uses one `capability` policy. Character associations
> come from runtime objects and AST evidence, with curated identities recorded
> as provenance. `--dry-run` is probe-free and reports cached versus unrendered
> stacks.
> No real Ren'Py runtime is available in CI, so there is no bootable end-to-end
> probe/render fixture.

### Added

- Compose/introspection: resolve resolved displayable trees inside the bundled Ren'Py runtime, harvest `Show`/`Scene` usage combinations from `renpy.game.script.all_stmts`, and slice conditions by the variables they depend on instead of enumerating attribute products.
- Compose/dedupe: identify unique stacks by the hash of `(canvas_size, normalized layer stack)` before any renderer is invoked.
- Compose/render: deterministic capability router with two tiers — host NumPy/Pillow compositing (premultiplied/uint blending, integer offsets/crop/alpha/zoom, WebP, `ProcessPoolExecutor`, stack-hash cache) and targeted Ren'Py proofs for transforms/ATL, matrixcolor, movie, text, and Live2D. Worker count and cache settings from config are wired into rendering.
- Compose/apply: generated attribute-aware `DynamicDisplayable` lookup proxies fall back to the original displayable, so dynamic `show eileen sad` keeps working without rewriting live `.rpy` lines or adding a `composite_id` attribute.
- Compose/dry-run: probe-free reporting of cached versus unrendered unique stacks; no Ren'Py process is launched and no configured output is written.
- Compose/contract: versionless runtime manifest and config with one `capability` policy, WebP output, and strict rejection of obsolete fields and legacy compatibility sections.
- Compose/characters: runtime-authoritative character records, aliases, speaker observations, and unique show-statement associations. Curated identities live in an editable `character_map.json` and are verified as provenance by the host.
- Compose/output: recipes uniquely associated with one character are written under `composites/recipes/characters/<slug>/`; unassociated, multi-character, and ambiguous stacks keep the source-folder layout.
- `docs/codebase/` — codebase knowledge documentation (stack, structure, architecture, conventions, integrations, testing, concerns).
- `.github/copilot-instructions.md` — pointer to `AGENTS.md`.
- `.github/agents/spec-conformance.agent.md` and `.github/agents/blast-radius.agent.md` — reviewer agents.
- `.github/workflows/ci.yml` — ruff + mypy checks on pull requests and pushes.
- `.github/ISSUE_TEMPLATE/` — bug report and feature request forms.
- `.github/PULL_REQUEST_TEMPLATE.md` — pull request template.

### Changed

- Compose: replaced render-first probing with runtime introspection followed by capability-based rendering of unique stacks only.
- Compose: rendering policy is now the single `capability` policy; output format is WebP and render workers/cache are wired from config. Both tiers use the configured `ProcessPoolExecutor` worker count (default 4), and composition prints per-stage timings even when the interactive progress bar is suppressed.
- Compose/performance: host-capable stacks no longer render or write a runtime pixel proof; Tier 2 proofs carry `proof_sha256`, Tier 2 output is cached by that byte hash, and recipe construction reuses it instead of re-reading every PNG.
- Compose/performance: recipe construction normalizes asset hashes and proof pixel ids once per build, evaluates guards once per stack group, and caches deterministic expression-path normalization. On the shipped manifest this reduced offline `build_recipe_records()` from 421.64s to 1.62s.
- Compose/performance: probe staging uses a hardlink fallback when symlinks are unavailable, avoiding a multi-GB copy on Windows, and Tier 2 proof hashing uses a byte-slice RGBA conversion with the existing equivalence cross-check retained.
- Compose/observability: probe manifests now include `stats.timings_ms` with host and in-runtime stage laps, so staging, Ren'Py boot, extraction, proof generation, usage replay, and binding work are no longer a black box.
- Compose/progress: interactive `compose` and `probe` commands now show a checkpointed probe progress bar driven by the runtime, including proof and usage stages; redirected logs keep the existing stage timings.
- Compose/fix: Tier 2 cache hits are verified against the runtime PNG proof using an alpha-canonical pixel hash. Lossless WebP may alter RGB bytes under fully transparent alpha; visible pixels still must match exactly, so valid cached composites are no longer rejected as pixel-proof mismatches.
- Compose/output: generated rasters are grouped by the common parent folder of their source assets under `composites/recipes/`, with deterministic fallbacks for mixed or unsafe source paths. Recipe IDs and declaration names are unchanged.
- Compose/cli: the interactive menu now has "Clean generated compose output", which removes only the generated composites folder after confirmation and does not run a compose. The clean-only path no longer requires `config.json`; it falls back to the default game-folder output path.
- Decompile/fix: clean now removes generated `.rpym` files that have a `.rpymc` sibling and prunes empty directories under the game folder. Source files such as `tl/None/common.rpymc` are preserved, so `tl/None` remains while it still contains compiled translation data.
- Compose/cleanup: a successful compose prunes proof files not referenced by the published manifest, so stale PNGs from older runs do not accumulate; referenced proofs and live scripts are never touched.
- Compose/resolution: `_duplicate` resolution and displayable-tree walking supply normalized stacks and canvas sizes to the dedupe hash; runtime-resolved identity is authoritative.
- Compose/apply: generated declarations are lookup proxies with original-displayable fallback instead of plain image-name overrides.
- Core: numpy and Pillow are production dependencies of the Tier 1 compositor; Pillow also remains in decompile image classification.
- Documentation: README, compose README, codebase docs, and this changelog now describe the v2 two-phase architecture; superseded plan documents and the offline prototype are removed.

### Removed

- Superseded planning docs and the untracked offline composite prototype; documentation no longer refers to them.
- Superseded compose modules and compatibility paths; no alternate renderer policies or manifest compatibility layers remain.
- Manifest compatibility aliases, split bundles, JSONL fallbacks, legacy renderer policies, and benchmark reports.

### Fixed

- Compose/probe: literal assignments before a `show` are now read from Ren'Py 8's `PyCode.source` and captured as per-statement store projection hints, so conditional variants such as `amberOutfit = 4.1` are proved and rendered instead of always falling back to the runtime default.
- Agent launcher: `Ctrl+C` no longer leaves the terminal (or VS Code) unresponsive when OpenCode's TUI ignores it or dies in raw console mode; the launcher stops the process tree and restores console input mode.
- Compose/dry-run: no probe execution and no configured outputs; cached versus unrendered stacks are reported from the existing manifest.
- Publication: expected-content checks reject observed third-party edits before replacement. Portable filesystems do not provide an indivisible compare-and-replace primitive, so an uncooperating writer can still race after the final check.

### Known limitations

- No real Ren'Py runtime is available in CI; tests use strict manifest fixtures and mocked boundaries, with no E2E introspection, Tier 2 render, or interactive review coverage.
- Tier 2 rendering still requires a real video driver; capability-fallback stacks can remain unresolved in headless environments.
