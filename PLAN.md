# PLAN — Definition-Driven Native Compose with Hybrid Pillow Rasterization

## Status

Active design plan. No implementation has been approved yet. This document is
for agents continuing the work after the current investigation.

Do **not** commit, push, branch, merge, open a PR, delete repository files, or
apply/restore a live game unless the user explicitly asks for that specific
operation. Keep all changes uncommitted unless separately authorized.

## 1. Problem statement

The current native compose path is too slow for the sample game:

- `05_composite_export_walk.rpy` simulates path-sensitive game execution and
  has measured multi-minute runtimes even at reduced budgets.
- `10_composite_export_batching.rpy` renders every discovered state through
  Ren'Py's software renderer. The last default dry-run completed discovery but
  failed in rendering with `NativeExecutionError ... timed out after 1800
  seconds`, after retries `512 -> 256 -> 128`, total elapsed about 5,436 s.
- The default 1,000,000-node discovery probe also failed in the render phase,
  again showing that the bottleneck is not only discovery.

Do **not** "fix" this by merely lowering `MIN_RENDER_STATES_PER_BATCH`, raising
`DEFAULT_PROCESS_TIMEOUT_SECONDS`, or retrying page sizes forever. Those hide
the work rather than reducing it.

## 2. Objective

Replace the path-sensitive CFG walk and full Ren'Py rasterization with:

1. **Definition-driven discovery** using Ren'Py init-time registries and a
   bounded basic-block sticky-attribute dataflow pass.
2. **Decoupled outputs**:
   - a deduplicated render inventory keyed only by canonical visual recipe;
   - a per-statement rewrite table used only by the apply pass.
3. **Hybrid rasterization**:
   - host-side Pillow/numpy for provably static layer stacks;
   - existing Ren'Py renderer as a fail-closed fallback for unsupported
     displayables.
4. **Tag-preserving apply** that keeps live script line numbers invariant and
   preserves Ren'Py sticky attributes, `hide`, `at`, `as`, `behind`, `onlayer`,
   and inline ATL semantics.

The apply pass must remain runtime-equivalent. When equivalence cannot be
proved, the statement is `passthrough`, not guessed.

## 3. Non-goals

- Removing Ren'Py entirely. A short init-time Ren'Py pass is still required to
  capture Python-created images, real displayable trees, styles, and registry
  state.
- Solving arbitrary runtime Python. Dynamic callbacks, shaders, text layout,
  movies, and custom displayables stay in the Ren'Py fallback path.
- Expanding every theoretical attribute combination. Enumeration is bounded and
  deduplicated by canonical recipe.
- Changing `src/renpy_game/*`. That folder is swappable and gitignored; do not
  bake sample-game assumptions into general logic.
- Any git operation or live apply/restore without explicit approval.

## 4. Revised architecture

```text
Host CLI / Composer
  |
  v
GameConfig + host ScriptIndex (existing)
  |
  v
Staged Ren'Py definition extractor (init 999)
  |     registry snapshot, LayeredImage definitions, Show/Scene AST nodes
  v
Guarded basic-block sticky dataflow
  |     static / switch / passthrough rewrite records
  |     TOP usages still contribute render-superset recipes
  v
Symbolic displayable recipe compiler
  |     renderer = pillow | renpy
  |     dedupe by canonical recipe hash
  v
Host Pillow compositor -------------- Ren'Py fallback renderer
  |                                      |
  +---------- render store / CAS --------+
  |
  v
Manifest adapter (`sink.py`)
  |
  v
Apply pass: generated image overrides + optional minimal line rewrites
```

### 4.1 Critical corrections from earlier proposals

These are not optional:

1. **Use guarded dataflow, not plain union.**  
   A plain `{happy, sad}` union at a join loses the branch guard. A switch
   rewrite is only safe when each variant has a guard that dominates the
   rewritten statement and remains valid there.

2. **`Call` needs summaries or TOP.**  
   "Preserve caller state unless callee modifies the tag" is unsound. Use a
   per-label may-show/may-hide/must-def summary when provable; otherwise set
   affected tags to `TOP` after the call.

3. **TOP must not disappear from the render inventory.**  
   `TOP -> passthrough` is correct for apply, but render recipes must still be
   produced from declaration definitions so no possible composite is missed.

4. **Do not introduce `composite_id` as a new image attribute.**  
   `image <tag> <composite_id> = ...` plus `show <tag> <composite_id>` changes
   sticky attributes and breaks `-attr`, no-attribute `show`, and mixed
   rewritten/passthrough sequences. Override the **original image name**
   instead.

5. **Keep show-level transforms out of baked recipes.**  
   `at ...`, inline ATL, `zorder`, `as`, `behind`, and `onlayer` remain in the
   script. Baking them into PNGs would double-apply transforms.

6. **Do not bypass the render store/CAS.**  
   Pillow output goes into the existing content-addressed render store and is
   published through `sink.py`, preserving verification, dedupe, crash safety,
   and stale-output pruning.

## 5. Data contracts

### 5.1 Guarded sticky state

Use dict-based structures in the Ren'Py runtime store, not host-only classes.

```text
AttrVariant = {
    "attrs": tuple[str, ...],
    "guard": str | None,       # canonical symbolic predicate, or None
}

TagState = frozenset[AttrVariant] | TOP

BlockState = {
    (layer: str, tag: str): TagState,
}
```

Rules:

- `None` guard means the variant is unconditionally possible.
- `TOP` means "unknown attribute state; do not rewrite from this analysis".
- Cap variants per `(layer, tag)` at `MAX_TAG_VARIANTS = 8`.
- On union:
  - combine by effective attribute tuple;
  - preserve guards when identical;
  - collapse conflicting guards to a disjunction only if it can be canonicalized;
  - if count exceeds 8 or any incoming state is `TOP`, collapse to `TOP`.

### 5.2 Rewrite record

```text
RewriteRecord = {
    "statement_id": "relative/path.rpy:line:stmt_index",
    "kind": "static" | "switch" | "passthrough",
    "image_name": tuple[str, ...],       # original canonical name
    "tag": str,
    "layer": str | None,
    "variants": [
        {
            "attrs": tuple[str, ...],
            "guard": str | None,
            "composite_id": str,
        },
    ],
    "reason": str | None,                # required for passthrough
}
```

Only `static` and `switch` records may affect generated image declarations.
`passthrough` means the original line and original image name are left intact.

### 5.3 Visual recipe

```text
LayerStackRecipe = {
    "recipe_id": str,                    # sha256 of canonical payload
    "renderer": "pillow" | "renpy",
    "size": [int, int],
    "layers": [
        {
            "path": str,                 # game-relative normalized source
            "pos": [number, number],
            "crop": [int, int, int, int] | None,
            "alpha": number,
            "blend": str | None,
        },
    ],
    "state_ids": [str, ...],             # canonical logical states mapped here
    "fallback_state_id": str | None,     # for renpy renderer
}
```

Canonicalization requirements:

- normalize source paths relative to game root with safe-path validation;
- include every visual property used by Pillow in `recipe_id`;
- exclude show-level transforms and ATL from `layers`;
- any unknown property forces `renderer = "renpy"`.

### 5.4 Manifest additions

Bump the manifest/protocol version. Suggested top-level tables:

```text
"composites": {
    composite_id: {
        "tag": str,
        "image_name": [str, ...],
        "image_path": str,
        "switch_branches": [...] | None,
        "recipe_id": str,
    },
},

"rewrites": {
    "relative/path.rpy:line:stmt_idx": {
        "kind": "static" | "switch" | "passthrough",
        "image_name": [str, ...],
        "composite_id": str | None,
        "reason": str | None,
    },
},

"render_inventory": {
    "recipe_count": int,
    "pillow_recipes": int,
    "renpy_states": int,
    "deduped_states": int,
}
```

Keep existing summary fields where possible. Add migration tests for old
manifests.

## 6. Repository impact map

### Runtime files

- `src/converter/compose/native/runtime/00_composite_export_config.rpy`
  - add recipe/config constants and feature flag plumbing.
- `src/converter/compose/native/runtime/01_composite_export_discovery.rpy`
  - validate new discovery metadata and coverage flags.
- `src/converter/compose/native/runtime/04_composite_export_branch_groups.rpy`
  - reuse/export effective guards and branch ledgers for dataflow guards.
- `src/converter/compose/native/runtime/05_composite_export_walk.rpy`
  - replace path-sensitive walk with guarded basic-block dataflow.
- `src/converter/compose/native/runtime/06_composite_export_layered.rpy`
  - expose attribute/group resolution helpers to the dataflow and recipe compiler.
- `src/converter/compose/native/runtime/07_composite_export_sources.rpy`
  - extend fail-closed displayable fingerprint traversal into recipe emission.
- `src/converter/compose/native/runtime/08_composite_export_states.rpy`
  - emit render states, recipes, rewrite records, and TOP superset recipes.
- `src/converter/compose/native/runtime/09_composite_export_rendering.rpy`
  - keep unchanged as Ren'Py fallback renderer.
- `src/converter/compose/native/runtime/10_composite_export_batching.rpy`
  - emit recipe batches; split pillow/renpy work; keep paging for fallback.
- `src/converter/compose/native/runtime/11_composite_export_commands.rpy`
  - protocol command changes and JSONL records.
- `src/converter/compose/native/runtime/composite_export.rpy`
  - regenerate compatibility mirror after every split-runtime edit.

### Host files

- `src/converter/compose/native/stage.py`
  - feature flag, recipe dispatch, Pillow compositor invocation, fallback batching.
- `src/converter/compose/native/protocol.py`
  - DTOs and strict validation for recipes/rewrite records.
- `src/converter/compose/native/sink.py`
  - adapt recipes to manifests; dedupe by recipe hash; publish via render store/CAS.
- `src/converter/compose/native/constants.py`
  - new caps, protocol version, feature flag names.
- `src/converter/compose/native/config.py` or `src/converter/compose/config.py`
  - expose `native_discovery_mode` / `native_rasterizer_mode` if config-driven.
- `src/converter/compose/native/workspace.py`
  - ensure staged runtime layout accepts new files; mirror checks still pass.
- `pyproject.toml`
  - Pillow is already present; add numpy only if matrix/color math is implemented.
  - Use `uv add numpy`, then `uv lock`.

### New files

- `src/converter/compose/native/pillow_compositor.py`
  - host process pool, source/image LRU, prefix composite LRU, output writing.
- `src/converter/compose/native/recipes.py`
  - recipe validation, canonical hashing, safe path helpers.
- `tests/test_native_recipe_compiler.py`
- `tests/test_pillow_compositor.py`
- `tests/test_tag_preserving_apply.py`

### Apply files

- `src/converter/compose/apply_pass/applier.py`
  - generate central image overrides; consume rewrite table.
- `src/converter/compose/apply_pass/conditions.py`
  - reuse effective guard validation.
- `src/converter/compose/apply_pass/types.py`
  - extend adoption types for switch/overrides.
- `src/converter/compose/apply_pass/expression_rewrite.py`
  - keep expression handling conservative; no invented selectors.

## 7. Implementation phases

Each phase must be independently testable. Do not start the next phase until the
current phase's exit criteria pass.

### Phase 0 — Guardrails and baseline

Steps:

1. Confirm current baseline:
   - `uv run ruff check .`
   - `uv run mypy src/`
   - focused native runtime tests
   - full pytest suite; compare against the known baseline failures, not a
     zero-failure assumption.
2. Add a feature flag, initially off/default legacy:
   - `native_discovery_mode = "legacy_walk" | "definition_dataflow"`
   - `native_rasterizer_mode = "renpy" | "hybrid"`
3. Keep both old and new paths compiled and testable.
4. Do not change timeout/batch-size constants to solve slowness.

Exit criteria:

- baseline recorded;
- feature flag plumbed through config, stage, and engine config;
- legacy path unchanged when flag is off.

### Phase 1 — Guarded basic-block dataflow

Target: replace `_walk()` semantics for discovery.

Steps:

1. Build a whole-program block graph from `renpy.game.script.all_stmts`.
   - split at `Label`, `If`, `Menu`, `While`, `Jump`, `Call`, `Return`;
   - block id = `(script, label, block_index)`;
   - include cross-label edges for `Jump`, `Call`, and `Return`.
2. Implement transfer functions:
   - `Scene`: clear layer, set `(layer, tag)` to resolved attrs.
   - `Show`: combine incoming guarded variants with explicit attrs using
     Ren'Py's own `ImageReference` resolution.
   - `Hide`: delete `(layer, tag)`.
   - `-attr`: apply Ren'Py removal semantics; do not approximate.
3. Implement merge:
   - union guarded variants;
   - cap at 8;
   - collapse to `TOP` on overflow, conflicting unprovable guards, or any TOP
     predecessor.
4. Implement call summaries:
   - compute `may_show`, `may_hide`, `must_def` per label;
   - preserve state only when summary proves no relevant tag effect;
   - otherwise set affected tags to `TOP`.
5. Emit rewrite records:
   - one variant -> `static`;
   - 2..8 variants with stable, dominating, mutually exclusive guards -> `switch`;
   - otherwise -> `passthrough` with reason.
6. Retain branch ledger helpers from `04_composite_export_branch_groups.rpy`
   for guard generation and effective conditions.
7. Keep a definition-derived render superset for `TOP` and passthrough usages.

Required tests:

- sticky attrs across no-attribute `show`;
- `-attr` removal;
- `scene` clearing;
- `hide`;
- `if`/`menu` join with stable guards;
- guard variable mutated before join -> passthrough;
- call with no tag effect -> state preserved;
- call with unknown effect -> TOP;
- >8 variants -> TOP and render superset still emitted.

Exit criteria:

- no path-sensitive state explosion;
- dataflow reaches fixed point;
- all unsafe cases are passthrough;
- render inventory includes TOP-superset states.

### Phase 2 — Symbolic recipe compiler and pre-render dedupe

Target: replace "each logical state renders separately" with recipe dedupe.

Steps:

1. For every render-inventory state, instantiate the displayable with Ren'Py's
   own resolver.
2. Traverse the resolved displayable tree.
3. Classify fail-closed:
   - `pillow`: file-backed static image/crop/pos/alpha stack only;
   - `renpy`: inline ATL, shader, matrixcolor, zoom/rotate, Text, Movie,
     DynamicDisplayable, `attribute_function`, custom subclass, unresolved
     style/position, or any unknown.
4. Serialize canonical `LayerStackRecipe`.
5. Hash recipes and dedupe before any image I/O.
6. Map all duplicate logical state ids to the same `composite_id`.
7. Keep existing structural visual fingerprint for `renpy` recipes.

Required tests:

- same pixels from different attrs -> one recipe;
- unsupported custom displayable -> `renpy`;
- inline ATL -> `renpy`;
- show-level `at` excluded from baked recipe;
- expression with dynamic resolution -> `renpy` or passthrough, never guessed;
- recipe hash changes when any visual field changes.

Exit criteria:

- `render_inventory` contains only unique recipes;
- unsupported recipes fail closed;
- no rasterization happens in this phase.

### Phase 3 — Host Pillow compositor

Target: new `pillow_compositor.py`.

Steps:

1. Accept only validated `renderer == "pillow"` recipes.
2. Sort/group by canonical layer prefix to maximize cache hits.
3. Use `ProcessPoolExecutor`.
4. Worker-local bounded LRU caches:
   - decoded RGBA source images;
   - intermediate prefix RGBA composites.
5. Composite with `Image.alpha_composite()`.
6. Hash final RGBA/canonical PNG bytes.
7. Write into the existing render store and CAS using the existing atomic
   write helpers, not directly into final output folders.
8. Return native candidate DTOs for `sink.py`.

Required tests:

- pixel parity against current Ren'Py renderer for supported recipes;
- prefix cache correctness;
- process pool determinism;
- missing source file -> failed/unresolved candidate, no hang;
- bounded memory under many recipes.

Exit criteria:

- pillow recipes render without launching Ren'Py;
- output passes existing candidate validation;
- no final publication outside existing sink flow.

### Phase 4 — Scoped Ren'Py fallback

Target: reduce fallback work dramatically.

Steps:

1. Split batch input into pillow and renpy recipe sets.
2. Send only `renderer == "renpy"` states to `_render_one()`.
3. Keep existing retry/paging protocol for fallback only.
4. Preserve fail-closed visual fingerprint and expression resolution checks.
5. Record benchmark fields separately:
   - pillow recipes, renpy states, reuse counts, fallback reasons.

Exit criteria:

- no Ren'Py child is launched when all recipes are pillow;
- fallback batch count scales with unsupported states, not total states;
- failed fallback states remain unresolved, never guessed.

### Phase 5 — Tag-preserving apply

Target: runtime-equivalent declarations and rewrites.

Steps:

1. Generate `game/zz_generated_composites.rpy`.
2. For static state, override the original image name:

   ```renpy
   image eileen happy = "generated/eileen_happy.png"
   ```

3. For proven switch state, override the original image name:

   ```renpy
   image eileen happy = ConditionSwitch(
       "guard_a", "generated/eileen_happy_a.png",
       "True", "generated/eileen_happy_b.png",
   )
   ```

4. Do **not** introduce a new `composite_id` attribute in ordinary cases.
5. Prefer zero edits to existing `.rpy` lines.
6. If a line rewrite is unavoidable:
   - replace only the image spec;
   - preserve `at`, `as`, `behind`, `onlayer`, `zorder`, `with`;
   - preserve trailing `:` and inline ATL body lines;
   - never add/delete lines in existing scripts.
7. `passthrough` leaves the original line and image declaration untouched.
8. Guard validation must reject:
   - non-dominating guards;
   - mutated guard variables;
   - menus/user-choice-dependent selectors;
   - opaque layered selections;
   - expression usages without complete proof.

Required tests:

- `show e happy` then `show e at right` preserves generated state;
- `show e -happy` behaves identically;
- `hide e` works;
- `show e as other` preserves alias tag behavior;
- unrewritten `show e sad` still selects original or generated state consistently;
- no line numbers change;
- generated declaration file is deterministic.

Exit criteria:

- static/switch cases need no risky attribute renaming;
- ambiguous cases are passthrough;
- mixed rewritten/passthrough sequences pass parity tests.

### Phase 6 — Verification and rollout

Steps:

1. Run Ren'Py lint on a copied game:

   ```bash
   renpy.sh <copy_of_game_dir> lint
   ```

2. Visual parity:
   - run original and rewritten copies;
   - capture the same scenes/states;
   - compare RGBA pixels for parity set.
3. Run static checks:
   - `uv run ruff check .`
   - `uv run mypy src/`
   - focused tests;
   - full suite; compare with known baseline failures.
4. Run one default dry-run with the new path and no probe patches.
5. Only after dry-run success, consider apply on a copy.
6. Clean up all work-created scratch logs and `.compose-native-*` workspaces.

Exit criteria:

- no new full-suite failures versus baseline;
- dry-run finishes without 1800 s render timeout;
- lint passes;
- parity set passes;
- no temporary artifacts left in the repository or `src/renpy_game`.

## 8. Verification matrix

| Area | Test type | Pass condition |
|---|---|---|
| Dataflow | unit | guarded variants correct; unsafe -> TOP/passthrough |
| Guards | unit | dominance and non-mutation enforced |
| Calls | unit | summaries or TOP; no unsound preservation |
| Recipes | unit | canonical hash includes all visual fields |
| Classification | unit | unsupported displayables route to Ren'Py |
| Pillow | parity | pixel-identical to Ren'Py renderer for supported recipes |
| Fallback | integration | only unsupported recipes launch Ren'Py |
| Apply | integration | original image names overridden; line numbers unchanged |
| Mixed sequences | parity | sticky attrs, `-attr`, `hide`, `as`, `at` preserved |
| Protocol | schema | new DTOs strict; old manifests rejected or migrated |
| Performance | benchmark | no multi-minute discovery; no 1800 s render timeout |

## 9. Operational constraints

- Do not terminate the nested `opencode.exe` instance used for outgoing RPM control.
- Do not start another native stage while a probe/stage is already running.
- Verify all native changes with dry-run/probe before apply or restore.
- `src/renpy_game/*` is gitignored except `.gitkeep`; never commit assets.
- `opencode.json` is auto-generated; do not treat it as static source.
- Never commit secrets, `mise.local.toml`, `.env`, or real API keys.
- Regenerate `composite_export.rpy` after any split-runtime edit.
- Leave source changes uncommitted unless explicitly authorized.

## 10. Recommended execution order

1. Phase 0 guardrails and flag.
2. Phase 1 dataflow, with extensive unit tests.
3. Phase 2 recipe compiler and dedupe.
4. Phase 3 Pillow compositor with parity tests.
5. Phase 4 fallback batching.
6. Phase 5 apply redesign.
7. Phase 6 full verification.

Do not remove `05_composite_export_walk.rpy` or the old renderer path until the
new path has passed parity and full-suite verification. Keep them as fallback
and oracle during migration.
