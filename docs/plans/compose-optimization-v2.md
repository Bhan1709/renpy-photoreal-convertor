# Compose Pipeline Optimization Plan — v2

Status: approved plan; implementation started 2026-11-29. No git operation is authorized by this document.

## Baseline

- Final measured compose: probe `1072.17s`, total `1511.75s` (~25 min).
- Manifest: `68,376,849` bytes (`68.38 MB` decimal / `65.21 MiB`) compact JSON.
- 2,015 unique stacks: 638 host-capable, 1,365 ConditionSwitch-resolved
  (1,322 placement-valid / 43 placement-blocked), ~12 genuinely dynamic.
- Published recipes: 568 pillow, 827 renpy, 602 unresolved.
- Working tree: prior work uncommitted; gates green (`ruff`, `mypy`, `pytest`).

## Phase 0 — Bank the work (requires separate explicit git approval)

Split into five logical commits in one PR:

1. compact JSON + atomic publication consistency
2. dictionary indexes + hash memoization
3. proxy correctness (documented APIs, capture-then-override)
4. staged ConditionSwitch resolver + placement guard
5. tests + docs

Amendment: fold each test into its matching commit; a catch-all tests/docs commit bundles unrelated work. A docs-only commit is acceptable.

## Phase 1 — ConditionSwitch transparency → validation → gated skip

### 1a (implementation now)

- Treat exact Ren'Py `ConditionSwitch` wrappers as transparent in
  `_contains_dynamic_content()` / `_stack_is_host_composable()`.
- Still walk resolved arms; genuinely dynamic arms remain Tier 2.
- Add `render.validation_mode` (`validate` | `optimized`), default `validate`.
- Include `validation_mode` in probe request, manifest determinism, manifest
  guards, and validation.
- Record the four-way outcome taxonomy in the compose report:
  - `proof_backed_host_matches`
  - `host_only_renders`
  - `renpy_proof_transcodes`
  - `unresolved`
- In `validate` mode, resolved ConditionSwitch stacks retain runtime proofs
  and host output is compared before any skip is enabled.

### 1b (after one full validation compose)

- Require evidence: CS stacks host-render and match retained proofs, counters > 0,
  zero mismatches.
- Persist an additive validation receipt bound to the probe-input fingerprint:
  accepted flag, fingerprint, validated stack hashes, match count, mismatch count.
- Enable `_skip_host_pixel_proof()` for resolved stacks only when:
  - `validation_mode == "optimized"`, and
  - current fingerprint equals the accepted receipt, and
  - the stack hash is in `validated_stack_hashes`, and
  - no relevant code/runtime/config input changed.
- Otherwise fail closed to validation behavior.

## Phase 2 — Deferred: host placement support

Not worth the cost for this game. It would require schema/cache identity changes
and propagation across 15,816 recipe layers to unlock only 43 placement-blocked
stacks. Those stacks remain Tier 2: correct, just slower. Revisit only for a
placement-heavy target game.

## Phase 3 — Probe cost and robustness

- 3.1 Public capture APIs: dropped. `renpy.exports.render_to_surface()` is not a
  drop-in in this software-renderer path. Any future work is a proof-contract
  redesign, not an API swap.
- 3.2 Use `memoized_sha256_file()` in `runner.py`; clear the host file-hash cache
  at `run_probe()` start for fail-closed bindings. Never import host modules
  (PIL/numpy) into the injected probe.
- 3.3 Use `renpy.exports.default_layer(None, tag)` per name; pass the explicit
  layer to `scene()` and `config.show()`. Current game behavior unchanged;
  usage payloads change for custom-layer games.
- 3.4 Resolution-only mode: keep `Interface()` construction, lazy-start the
  renderer just before the first real render, and make capabilities/guards
  mode-aware.

## Phase 4 — Incremental compose as one contract change

- Define probe-validity inputs separately from mutable asset inputs.
  Probe-validity: scripts, runtime/launcher hashes, determinism context, scope,
  character-map content, strict proofs, renderer policy, AST flags, budgets,
  store defaults, probe-code version.
- Add an additive `probe_inputs` fingerprint to the manifest; verification
  recomputes it.
- Unchanged probe inputs → reuse manifest.
- Changed assets → refresh asset hashes and recipe source hashes, invalidate
  affected cache keys, and re-probe affected proofs. Never rewrite asset hashes
  in a reused manifest while keeping stale proof hashes.
- Cross-manifest cache GC: safe because keys are content-addressed; current
  pruning only touches proof artifacts.

## Phase 5 — Generalization plumbing

- 5.1 `character_map_path` config key → `load_character_map(path)`; map content
  enters the probe fingerprint.
- 5.2 Script-set drift advisory in the report, not fatal verification diagnostics.
- 5.3 Scope-coverage diagnostic for `scene` images excluded by `background_prefixes`.
- 5.4 Byte-bounded decoded-RGBA LRU keyed by path + stat + digest; per-worker
  context.
- 5.5 Windows junctions for `renpy/` + `lib/` via `mklink /J` with fallback;
  assets keep symlink→hardlink→copy; cleanup must not traverse junction targets.

## Phase 6 — Coverage enhancements (last)

- 6.1 Parser-first threshold fuzzing: strict AST operator recognition, typed
  literal domains, boundary values, per-image/per-variable budgets, fail-closed
  on unsupported expressions.
- 6.2 Scripted-play audit mode: rollback isolation, statement budgets,
  default-off, diagnostic-only.

## Phase 7 — Product decision

Restyle layers vs composites. Derive the multiplier from each game's manifest
(states ÷ unique layer sources). For CampMourningWood: 2,015 states vs 1,895
unique sources ≈ 1.07× — layer restyling saves little in call count here because
sprite sets are largely pre-flattened. Remaining arguments are qualitative:
consistency, smaller images per call, reuse across game updates. Compute the
ratio; do not assume it.

## Explicitly rejected

Sampling verification · manifest stack-table dedupe · usage-replay regrouping ·
`_identity()` id-memoization · silent `active_script_set` auto-discovery ·
MD5-after-PNG dedupe · play-driven capture as primary enumeration ·
`renpy.displayable((tag,) + attrs)` · `begin` statement hooks · `render_to_surface`
as proof capture.

## Trajectory

| Milestone | Cold compose | One-sprite iteration |
|---|---:|---:|
| Today (measured) | ~25 min | ~25 min |
| Phase 1 | ~7–10 min | ~7–10 min |
| + Phase 3 | ~5–7 min | ~5–7 min |
| + Phase 4 | ~5–7 min | seconds–1 min |

Phase 2 is deferred; Phases 5–7 do not move the clock materially.

## Gates

Feature branch, one logical change per commit, `uv run ruff check .`,
`uv run mypy src/`, `uv run pytest -q`, human-reviewed PR. No `apply`,
`restore`, compose validation run, commit, push, branch, merge, or PR without
a separate explicit request.
