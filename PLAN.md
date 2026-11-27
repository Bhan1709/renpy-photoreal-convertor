# PLAN.md — Runtime-Oriented Compose Rebuild

## 0. Authority and implementation rules

This plan supersedes the previous static-only compose design.

### Source of truth

The implementation must be driven by, in this order:

1. The bundled Ren'Py runtime's own structures and behavior.
2. The runtime-derived manifest produced from those structures.
3. This plan.
4. Product requirements in `AGENTS.md` and `CONTRIBUTING.md`.

The implementation must **not** be driven by:

- old tests,
- old DTO shapes,
- old fallback behavior,
- old static/discovery behavior,
- compatibility aliases,
- “existing behavior” that only exists because legacy code did it that way.

Tests are written **after** behavior is implemented, from this plan and the runtime contract. If a test contradicts the new design, the test is obsolete and must be rewritten or deleted.

### Compatibility policy

There is no backward or legacy compatibility requirement.

- No manifest compatibility.
- No DTO compatibility.
- No config alias compatibility.
- No old JSONL fallback compatibility.
- No old compose-mode compatibility.
- No old runtime-compose compatibility.
- No old static-expression-proof compatibility.

When old behavior conflicts with the new design, delete the old behavior.

### Safety policy

- Do not commit, push, branch, merge, or open a PR unless explicitly asked in that exact request.
- Do not touch the live game's `.rpy` files except through the reviewed apply path.
- Do not run apply or restore unless explicitly asked.
- Compose output must be written only to configured output/report paths.
- Runtime probing must run in a disposable copy/workspace.
- Never guess pixels. Unresolved or unsupported cases become diagnostics/passthroughs.
- Clean up temporary probe workspaces, scratch files, and stale bytecode before finishing.

---

## 1. Goal

Replace the current host-only static compose pipeline with a runtime-backed pipeline:

> Ren'Py runtime is the oracle.  
> The host renders with Pillow only where exactness is proven.  
> The manifest is the immutable contract between discovery, rendering, review, and apply.

The pipeline must discover and inventory every sprite/composite that the game can display by reading Ren'Py's own image, layered-image, screen, and usage structures.

The pipeline must support:

- `layeredimage` character/background sprites,
- screen-based CG/scene compositors,
- literal image/expression displayables,
- exact Ren'Py layered-image attribute resolution,
- deterministic reachability exploration,
- premultiplied-alpha Pillow rendering,
- Ren'Py renderer fallback where Pillow is not provably exact,
- generated declarations that override original image names,
- review/apply/restore workflows adapted to the new manifest.

---

## 2. Verified runtime findings that define the design

These were independently verified against the bundled Ren'Py 8.3.2 runtime and the sample game.

### Runtime graph

Ren'Py exposes the complete display graph:

- `renpy.display.image.images`
  - 469 registered images
  - 252 `LayeredImage` objects
  - 3,865 layers
  - 2,682 conditions
  - 76 groups
  - 712 attributes
  - 1,552 asset paths

### Exact layered-image resolution

`LayeredImage._duplicate(DisplayableArguments(...))` returns the exact displayable Ren'Py would show. This is the same call used by Ren'Py's own linter.

The host reimplementation must reproduce this behavior exactly from manifest data, including:

- `get_banned`,
- group defaults,
- default-fill injection,
- `attribute_function`,
- condition evaluation,
- attribute replacement,
- sticky attributes,
- multiple applicable layers.

The earlier “no eyes” failure was caused by omitting group-default injection. That class of approximation is forbidden.

### Pillow exactness

Pillow rendering is exact only in premultiplied-alpha space.

- Ren'Py PNG export is premultiplied alpha.
- Pillow's default straight-alpha `alpha_composite` can differ by up to `255/255`.
- Premultiplied compositing matched Ren'Py proofs:
  - single-layer: 0 of 1,647 pixels off,
  - 15-layer composite: 0 of 167,957 pixels off.

Renderer rule:

1. Decode sources into premultiplied alpha.
2. Composite in premultiplied space.
3. Un-premultiply only when exporting final PNG.

### Ren'Py renderer role

Ren'Py software rendering is not the default producer:

- 74–250 ms/composite,
- requires a real video driver,
- `SDL_VIDEODRIVER=dummy` produces `Invalid window`,
- renderer is unavailable before `renpy.game.interface.start()`.

Use Ren'Py rendering only as:

- an oracle proof during probe/verification,
- a fallback renderer for composites that fail the Pillow fast-path guards.

### Pillow fast path guard for this game

Decisive measurement:

- 0 of 3,865 layers carry a transform,
- 2 have `transform_args`,
- 0 have `group_args`,
- 0 have `if_all`,
- 0 have `if_any`,
- 0 have `if_not`.

The game's layered-image composites are pure vertical stacks of same-sized full-canvas PNGs. Pillow is therefore exact for this game only when the per-composite guards pass.

The guards must be per recipe, not global. Any failing guard disables Pillow for that recipe.

### Two compositors

The game has two visual compositors:

1. `layeredimage` compositor  
   Characters/backgrounds.

2. Screen compositor  
   The `xxx/` CG scenes are screens such as:

   ```renpy
   screen amberXS3:
       add ...
       if ...:
           add ...
   ```

   There are 187 scene directories and 2,637 files in this category. A layered-image-only pipeline silently misses roughly 40% of the assets.

Screens are discoverable at runtime from `renpy.display.screen.screens` and renderable via `ScreenDisplayable`.

### Reachability is the hard part

Raw state products are enormous:

- Hazel alone: 7.3M raw states.
- Full cast: over 100M raw states.

Do not enumerate Cartesian products.

Use hybrid reachability:

1. runtime observation,
2. static control-flow/dataflow candidate generation,
3. runtime validation of candidates,
4. deduplication by final pixel/source stack.

### Generalisation guards

| Signal | Compositor / action |
|---|---|
| `LayeredImage` objects present | Layered-image compositor; Pillow fast path if guards pass |
| Screens with `add` statements | Screen compositor |
| `im.Composite` / `im.Scale` in scripts | Expression evaluator or fail closed |
| Layers with `at` / `transform_args` / geometry changes | Disable Pillow; Ren'Py renderer or unresolved |
| Animation/frametime-dependent displayables | Fail closed unless a specific frame is proven |
| Screen focus/input/timing dependency | Fail closed or require deterministic frame snapshot |

### Version safety

The probe reads Ren'Py's own structures and should work across Ren'Py 7.x–8.6.

`_duplicate` is private. The emitted manifest must carry every field needed to reimplement resolution without calling private APIs at render time.

---

## 3. New architecture

```text
src/converter/compose/
  config.py                       # new config schema; no aliases
  errors.py                       # new error hierarchy
  runtime_probe/                  # NEW: runs inside / against bundled Ren'Py
    __main__.py
    runner.py                     # disposable workspace, launch, env, limits
    injected_probe.py             # code injected into Ren'Py process
    extract_images.py
    extract_screens.py
    capture_usages.py
    render_proofs.py
    determinism.py                # seed/input/persistent/variant controls
    schema.py
  runtime_manifest/               # NEW: immutable manifest contract
    schema.py
    read.py
    write.py
    validate.py
  resolution/                     # NEW: exact runtime-semantics reimplementation
    layered.py
    screens.py
    expressions.py
    conditions.py
    attribute_state.py
  reachability/                   # NEW: hybrid candidate generation
    cfg.py
    candidates.py
    observations.py
    dedupe.py
    report.py
  render/                         # NEW: renderer selection and rendering
    premultiplied.py
    pillow.py
    renpy_renderer.py
    guards.py
    hashes.py
  recipes/                        # NEW: canonical recipe identity
    build.py
    normalize.py
  records/                        # rewritten for new manifest
  apply_pass/                     # rewritten for new manifest
  manifest/                       # rewritten for new manifest
  review/                         # adapted; no legacy manifest fields
  cli.py
```

This structure replaces the old `static/`, `fallback/`, and most of `native/`.

---

## 4. Runtime probe design

### 4.1 Execution model

The probe must:

1. Copy the configured game into a disposable workspace.
2. Copy or point to the bundled Ren'Py runtime.
3. Inject the probe before relevant game execution.
4. Call `renpy.game.interface.start()` before any renderer-dependent proof.
5. Extract the runtime graph.
6. Capture usage states.
7. Emit one runtime manifest.
8. Tear down the workspace.

Dry run semantics:

- May execute the runtime probe in a disposable workspace.
- Must not write configured output paths.
- Must not write/rename/delete live game scripts.
- Must not read a previous manifest.
- Must not publish PNGs, declarations, or reports.
- Must not run apply or restore.

This intentionally replaces the old “dry run is host-only and never launches Ren'Py” rule.

### 4.2 Determinism controls

The probe must support explicit control of:

- RNG seed,
- `renpy.input` responses,
- `persistent.*` profiles,
- language,
- platform/variant,
- menu choices,
- replay/gallery entry points,
- label entry states,
- time-dependent values where present.

Every manifest record must include the determinism context used to produce it.

If a value is not controlled and can affect visuals, the record is unresolved.

### 4.3 Extraction

Extract from runtime:

```python
renpy.display.image.images
renpy.display.screen.screens
renpy.game.script
```

For each image:

- name,
- type,
- source declaration,
- runtime class,
- layered-image metadata,
- screen metadata if applicable,
- asset paths,
- hashes,
- declaration line/source identity.

For each `LayeredImage`:

- layers,
- groups,
- attributes,
- defaults,
- conditions,
- condition IR,
- `attribute_function`,
- banned-attribute inputs,
- `transform_args`,
- `group_args`,
- `if_all` / `if_any` / `if_not`,
- image sizes,
- mode/pose data,
- all fields required to reimplement `_duplicate`.

For each screen:

- screen name,
- argument signature,
- `add` nodes,
- conditional branches,
- referenced displayables,
- state/focus/timing dependencies,
- source identity.

### 4.4 Usage capture

Hooks must cover:

- `show`,
- `scene`,
- `hide`,
- `show screen`,
- `hide screen`,
- `call screen`,
- statement boundaries for visual statements.

At each visual statement, capture:

- statement ID and source binding,
- current scene lists,
- visible tag stack including order,
- attributes per tag,
- active layer/zorder,
- transform/ATL state,
- current store projection,
- full store fingerprint,
- determinism context,
- resolved displayable/provenance,
- compositor kind.

`config.show` alone is insufficient because it does not by itself prove the full visible stack after `scene`/`hide` and layer changes.

### 4.5 Runtime proof

For candidate states, call `LayeredImage._duplicate(...)` and record:

- selected layer IDs,
- selected asset sources,
- resolved attributes,
- generated displayable identity,
- optional rendered proof hash.

This proof is consumed by the host renderer validation step.

---

## 5. Runtime manifest contract

Create a new manifest format. Do not preserve the old bundle format.

Top-level shape:

```json
{
  "schema": "renpy-compose-runtime-v1",
  "runtime": {
    "version": "...",
    "executable": "...",
    "runtime_hashes": {}
  },
  "game": {
    "root": "...",
    "script_hashes": {},
    "asset_hashes": {},
    "active_script_set": []
  },
  "determinism": {},
  "guards": {},
  "images": [],
  "screens": [],
  "usages": [],
  "candidates": [],
  "recipes": [],
  "rewrites": [],
  "diagnostics": [],
  "stats": {}
}
```

Rules:

- All fields required unless explicitly marked nullable.
- No “present fields” bookkeeping.
- No compatibility aliases.
- No optional legacy sections.
- Every ID must be content-derived or runtime-derived and stable.
- Every source path must be normalized and proven inside the game root.
- Every recipe must carry renderer, size, layer stack, source hashes, and proof IDs.
- Every rewrite must bind to an authoritative live script statement.

### Active script set

The old config lists both root `.rpy` files and `archive/*.rpy` copies. That ends.

The new manifest must record exactly one active script set:

- the live scripts Ren'Py actually loads,
- mapped from runtime `.rpyc`/AST identity to editable `.rpy` files,
- excluding archive source copies from rewrite targets.

If runtime and editable source cannot be bound, fail closed.

---

## 6. Exact resolution layer

### 6.1 Layered-image resolver

Implement Ren'Py layered-image semantics from the manifest.

Required behavior:

- apply group defaults,
- inject defaults before condition evaluation,
- compute banned attributes exactly like `get_banned`,
- apply `attribute_function`,
- evaluate conditions from the captured store projection,
- respect `if` / `elif` / `else`,
- preserve multiple simultaneous layers when Ren'Py would show them,
- preserve layer order exactly,
- preserve size/canvas metadata,
- produce full proof of why each layer was selected.

Forbidden:

- heuristic attribute guessing,
- ignoring default injection,
- replacing conditions with approximations,
- dropping unknown conditions silently,
- treating group attributes as independent when Ren'Py does not.

### 6.2 Screen compositor

Implement a screen compositor that consumes:

- `ScreenDisplayable` structure,
- screen arguments,
- store projection,
- `add` order,
- conditional branches,
- displayable provenance.

Screens are not part of the image tag stack. They produce their own recipes and rewrites/diagnostics.

If a screen depends on focus, mouse, interaction, timers, or unscripted input, fail closed.

### 6.3 Expression evaluator

Only literal/proven expressions are accepted.

Accepted:

- literal file-backed expressions,
- literal `Image(...)`,
- simple literal `At(...)` only when guards pass,
- literal screen `add` sources,
- Ren'Py-proven expression displayables.

Rejected:

- function calls with unknown behavior,
- dynamic store lookup,
- interpolated runtime paths,
- opaque Python expressions,
- animations without a selected frame.

---

## 7. Reachability strategy

### 7.1 Runtime observation

Run scripted playthroughs/replays with deterministic inputs to capture real reachable states.

Sources:

- normal playthrough,
- replay/gallery labels,
- save/persistent profiles,
- menu-choice sweeps,
- RNG seed sweeps.

Runtime observation is exact but incomplete.

### 7.2 Static candidate generation

Use static CFG/dataflow only to propose candidates:

- visual statement reachability,
- variables affecting conditions,
- values compared in conditions,
- defaults and literal assignments,
- branch joins,
- high-fan-in labels,
- replay entry points.

Static analysis does not decide pixels and does not override runtime truth.

### 7.3 Runtime validation

Each candidate is replayed/resolved through the runtime oracle.

Accept only if:

- store state is reproducible,
- displayable is resolved,
- source stack is proven,
- guards are evaluated,
- pixel proof is generated or Pillow equivalence is proven.

### 7.4 Deduplication

Deduplicate by:

- final source-stack identity,
- transform identity,
- renderer identity,
- output size,
- decoded pixel hash,
- relevant store projection.

Do not deduplicate only by statement ID or image name.

---

## 8. Rendering strategy

### 8.1 Pillow fast path

Enable only when all guards pass:

- same-sized full-canvas sources,
- plain vertical stack,
- no effective layer transform,
- no `at`,
- no `transform_args`,
- no `group_args`,
- no `if_all` / `if_any` / `if_not`,
- no scale/crop/rotation/filter,
- no animation timing,
- no screen interaction dependency,
- no unresolved source path.

Renderer:

1. load source,
2. convert to premultiplied RGBA,
3. composite in premultiplied space,
4. un-premultiply for PNG export,
5. compute decoded pixel hash,
6. compute byte-level PNG hash for cache/CAS.

### 8.2 Ren'Py renderer fallback

Used when Pillow guards fail but the runtime proof is complete.

Requirements:

- real video driver/window,
- call `renpy.game.interface.start()`,
- deterministic seed/input/state,
- capture exact PNG proof,
- emit renderer kind in the manifest.

If the environment cannot provide a real driver, mark unresolved. Do not use `SDL_VIDEODRIVER=dummy` for rendering.

### 8.3 Cache

A cache may exist, but it is keyed by:

- recipe identity,
- source hashes,
- renderer version,
- premultiplied pipeline version,
- runtime version,
- guards.

A cache hit still validates identity. It does not bypass guards.

---

## 9. Rewrite and apply strategy

Apply behavior is rewritten from the new manifest.

Rules:

- Generated `.rpy` declarations override original image names.
- Do not add or depend on a `composite_id` image attribute.
- Generated declarations are deterministic and content-addressed.
- Rewrites bind only to the active script set.
- Apply validates manifest, source hashes, recipe proofs, and declaration bytes.
- Apply publishes through one versioned compare-and-swap transaction.
- Apply does not mutate live `.rpy` lines except through the generated declaration path.
- Restore remains a sibling capability but must be adapted to the new generated declaration names/paths.

Unsupported or unresolved states remain passthroughs.

---

## 10. CLI behavior

Commands are rewritten around the new pipeline.

Required commands:

```text
python -m converter.compose compose [--dry-run] [--config ...]
python -m converter.compose probe [--config ...]
python -m converter.compose verify [--config ...]
python -m converter.compose apply [--config ...]
python -m converter.compose review
python -m converter.compose restore
```

Semantics:

- `probe` extracts the runtime manifest only.
- `compose` runs probe/candidate/render/publication.
- `compose --dry-run` runs probe and validation in disposable workspace but writes no configured outputs.
- `verify` checks manifest against runtime proofs and source hashes.
- `apply` consumes a verified manifest only.
- `review` uses the new manifest schema.
- `restore` uses the new generated declaration contract.

---

## 11. Cleanup plan

This cleanup is mandatory. Do not preserve old behavior “just in case.”

### 11.1 Delete obsolete subsystems

Delete these old areas once their replacements exist:

- `src/converter/compose/static/`
  - `discovery.py`
  - `stage.py`
  - `conditions.py`
  - `expressions.py`
  - `__init__.py`

  Replacement: `reachability/`, `resolution/`, `runtime_probe/`.

- `src/converter/compose/fallback/`
  - `probe.py`
  - `probe_stub.py`
  - JSONL fallback contract
  - fallback README

  Replacement: `runtime_probe/` and `runtime_manifest/`.

- `src/converter/compose/native/protocol.py`
  - old protocol validation,
  - old DTO field-presence bookkeeping,
  - legacy namespace constants.

  Replacement: `runtime_manifest/schema.py` and strict new DTOs.

- `src/converter/compose/native/recipes.py`
  - old recipe identity and source normalization,
  - compatibility aliases,
  - cache fields that only existed for the static path.

  Replacement: `recipes/` and `render/hashes.py`.

- `src/converter/compose/native/sink.py`
  - old static-to-native adaptation boundary.

  Replacement: direct manifest builders.

- `src/converter/compose/expression_resolution.py`
  - old static expression proof state machine.

  Replacement: `resolution/expressions.py`.

- `src/converter/compose/displayables.py`
  - old AST-literal-only displayable proof.

  Replacement: runtime-proven expression evaluator.

- old manifest compatibility code in:
  - `models.py`
  - `manifest/`
  - `review/`
  - `apply_pass/`

  Replacement: new manifest contract.

### 11.2 Delete obsolete config fields

Remove from `src/converter/config.json` and `config.py`:

- `compose_modes` and all aliases (`all`, `condition`, `layered`, `declaration`, `screen`),
- `fallback_enabled`,
- `fallback_command`,
- `fallback_max_usages`,
- `fallback_timeout_seconds`,
- `fallback_max_output_bytes`,
- `fallback_max_workspace_bytes`,
- `manifest_path`,
- path-alias compatibility data,
- any old native protocol/schema fields,
- duplicate root/archive script entries.

Add fields for:

- runtime executable/path,
- runtime version expectation,
- active script set,
- probe limits,
- determinism profiles,
- render cache,
- renderer policy,
- output/report paths.

### 11.3 Delete stale repo artifacts

Remove stale bytecode and caches under:

- `src/converter/compose/**/__pycache__`
- `.ruff_cache`
- `.mypy_cache`
- any scratch/probe workspaces
- generated reports/PNGs created during development

Do not delete user game assets under `src/renpy_game/`.

### 11.4 Delete obsolete tests

Delete or rewrite tests that encode:

- old static discovery,
- old fallback protocol,
- old manifest bundle,
- old DTO optionality,
- old compose modes,
- old path aliases,
- old expression-resolution states,
- old dry-run purity.

Tests are regenerated from this plan and the runtime contract after implementation.

### 11.5 Rewrite documentation

Rewrite:

- `src/converter/compose/README.md`
- `src/converter/compose/fallback/README.md` or delete it
- `src/converter/compose/native/README.md` or delete it

Document:

- runtime oracle architecture,
- new manifest schema,
- compositor guards,
- premultiplied rendering,
- reachability strategy,
- apply/restore contract,
- no legacy compatibility.

---

## 12. Implementation phases

### Phase 0 — Freeze new contracts

Deliverables:

- This `PLAN.md` is the design source.
- New config schema drafted.
- New runtime manifest schema drafted.
- New error types drafted.
- No behavior changes yet.

Gate:

- No old compatibility work is performed.
- No tests are modified to preserve old behavior.

### Phase 1 — Runtime probe MVP

Deliverables:

- disposable copy runner,
- probe injection,
- `renpy.game.interface.start()` handling,
- image extraction,
- layered-image graph extraction,
- screen extraction,
- guard signal extraction,
- manifest writer.

Acceptance:

- Probe reports at least the independently verified categories for the sample game:
  - 469 images,
  - 252 `LayeredImage` objects,
  - 3,865 layers,
  - 2,682 conditions,
  - 76 groups,
  - 712 attributes,
  - 1,552 asset paths,
  - screen definitions from `renpy.display.screen.screens`.

These numbers are sanity observations for this game, not hard-coded design rules.

### Phase 2 — Exact resolution

Deliverables:

- layered-image resolver,
- default/group/banned/attribute-function/condition semantics,
- screen compositor,
- expression evaluator,
- proof generation.

Acceptance:

- For sampled states, host resolution selects the same layers as runtime `_duplicate`.
- A missing default injection is treated as a correctness bug, not a minor mismatch.

### Phase 3 — Reachability

Deliverables:

- runtime observation harness,
- static CFG/dataflow candidate generator,
- candidate validation,
- dedupe,
- unresolved diagnostics.

Acceptance:

- No full Cartesian products.
- Every accepted candidate has a deterministic runtime proof.
- Every unproven candidate is reported.

### Phase 4 — Rendering

Deliverables:

- premultiplied Pillow renderer,
- per-recipe guard evaluator,
- Ren'Py renderer fallback,
- pixel/source hashes,
- render cache.

Acceptance:

- Fast-path recipes match runtime proof exactly in decoded pixel space.
- Straight-alpha compositing is not used anywhere in the producer path.
- Guarded-out recipes never use Pillow.

### Phase 5 — Publication and apply

Deliverables:

- new records,
- new manifest reader/writer,
- generated declarations,
- apply validation,
- CAS publication,
- restore adaptation,
- review adaptation.

Acceptance:

- No generated `composite_id` attribute.
- Original image names are overridden.
- Unsupported states remain untouched.
- Live scripts are never mutated outside the apply path.

### Phase 6 — Full cleanup

Deliverables:

- delete obsolete modules listed in section 11,
- migrate all remaining consumers,
- remove stale configs/docs/tests,
- remove stale caches/bytecode.

Acceptance:

- No import references deleted modules.
- No documentation describes old behavior.
- No config field exists without a current consumer.

### Phase 7 — Validation

Only after implementation:

- write new tests from this plan,
- run `uv run pytest -q`,
- run `uv run ruff check .`,
- run `uv run mypy src/`,
- run dry-run probe/validation against the sample game,
- run one real compose only in a disposable/copy context if output behavior must be verified.

Tests do not define the design. They verify the design.

---

## 13. Main risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Runtime source vs editable source mismatch | Rewrites may bind to wrong file/line | Record runtime AST identity and editable script hash; fail closed on mismatch |
| Private `_duplicate` API drift | Resolution breaks on version change | Pin runtime version; manifest carries all fields needed without runtime |
| Premultiplied alpha mistakes | Silent pixel differences | Premultiplied-only renderer; proof comparisons; no straight-alpha compositing |
| Transform/filter slips through fast path | Pillow output differs from Ren'Py | Per-recipe guards; escalate to Ren'Py renderer |
| Screens are interactive/timing-dependent | Non-deterministic recipes | Snapshot deterministic frame; fail closed on focus/input/timer dependency |
| Reachability explosion | Millions/billions of candidates | Hybrid observation + bounded candidate generation + dedupe |
| Missing assets | Composites impossible | Report missing-source diagnostics; never synthesize |
| Aggressive cleanup removes needed product capability | Review/apply/restore regressions | Rewrite consumers first; delete only when no live imports remain |
| Dry run now launches runtime | Slower and more complex | Restrict to disposable workspace; no configured writes; no manifest read |
| Ren'Py renderer fallback needs display | CI/headless failure | Use only for rare cases; mark unresolved if no real driver exists |

---

## 14. Done means

- Runtime probe extracts the authoritative image/screen/usage graph.
- Manifest is the only contract between probe, renderer, review, and apply.
- Layered-image resolution matches Ren'Py semantics exactly.
- Screen compositor exists and covers screen-based CG scenes.
- Pillow renderer uses premultiplied alpha only where guards pass.
- Ren'Py renderer fallback exists for guarded-out recipes.
- Unresolved/unsupported cases are reported and never guessed.
- Apply overrides original image names via generated declarations.
- No generated `composite_id` image attribute is used.
- Legacy static/fallback/protocol/config code is deleted.
- Documentation reflects the runtime-oriented architecture.
- `uv run ruff check .` passes.
- `uv run mypy src/` passes.
- `uv run pytest -q` passes with new tests written from this plan.
- No commit, push, branch, merge, PR, live apply, or restore occurs without explicit approval.
