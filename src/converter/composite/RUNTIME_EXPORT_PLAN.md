# Plan: Runtime-first, usage-driven composite export (parallel, Ren'Py-authoritative)

Status: **M1 COMPLETE** (introspection shard validated on the sample game).
**M2 COMPLETE** (runtime render + schema-2 manifests, `--mode both`).
Verified against the staged runtime `CampMourningWood-0.25.0.1-pc`
(Ren'Py 8.3.2, bundled Python 3.9.10).

## M1 results (validated shard: `reports/shards/introspect.ndjson`)

- 469 `image_def` records (252 layeredimage, 129 simple, 86 ATL displayable,
  2 conditionswitch) → 3,370 flattened components, **0 placeholders**.
- 35,461 `usage` records (6,040 show / 2,052 scene / 2,725 hide / 24,644 say),
  every one label-associated; 2,725 shows carry attributes.
- 35 `character` records (23 with image_tag, all with who_args keys).
- 2 empty defs remain: `text`/`vtext` (ParameterizedText — runtime-only).
- Worker wall time ~50 s (script load dominates; export phase 3.8 s), 9.9 MB
  shard, 35,966 records, 0 errors.
- Hook + compiled `.rpyc` removed and extracted-archive dirs restored after
  every run (verified).

## Pitfall assessment (user review) → implemented in hook v7

1. **Dynamic ConditionSwitch / DynamicDisplayable states** — the "AST blind
   spot" does not apply to this pipeline (we run inside the runtime and
   evaluate conditions against the store with `default` statements applied).
   Residuals, deliberately deferred to M3 playthrough: temporal variation
   (script mutates variables after game start) and generic (non-ConditionSwitch)
   `DynamicDisplayable` functions — the latter are detected (`kind`) but not
   resolved. Blind cross-product expansion rejected as inaccurate (fabricates
   unreachable states); statement-commit capture is the accurate expansion.
2. **Cumulative attribute state across sequential shows** — REAL gap, fixed:
   the worker now maintains a per-tag attribute state machine driven through
   Ren'Py's own `ImageAttributeContainer` (`apply_attributes` + `predict_show`
   + `predict_hide`), so merge semantics, group exclusion, negative
   attributes (`-blush`) and defaults-restoration are exactly the runtime's.
   `scene` clears the layer's state. Variants are now planned from
   **cumulative** attribute sets (565 usages in the sample game carry more
   cumulative than raw attributes, e.g. `show fraB fe0` → `[fe0, fm2, fb2]`).
3. **Dynamic image names** — detection implemented: `show expression` sites
   flagged (`dynamic_name: true`) and `renpy.show(` call sites inside
   `Python`/`EarlyPython` blocks are counted and excerpted in the shard meta
   (2 sites in the sample game). Resolution requires executing them → M3.
4. **Nested transforms, offsets, crops** — fixed in the flattener:
   `Transform`/`Position` wrappers now contribute `xpos/ypos` (+offsets) into
   component x/y and carry `flip_x` (`xzoom < 0`), `flip_y`, `alpha`, `zoom`;
   `im.Crop` records its source rect (`crop: [x, y, w, h]`). The pyvips memory
   compositor applies crop (`extract_area`), flips, `resize`, and alpha-band
   scaling per placement. (Sample game: 0 occurrences — the machinery exists
   for games that use them.) The recommendation to inspect compiled
   `renpy.display.image.images` objects rather than parsing .rpy text is
   already this pipeline's architecture.

## M2.3: full-stack state resolution (hook v7) — the compositor fix

**Problem (user-reported):** `em.webp` was a chimera — the default state
stacked ALL 92 condition-gated pose layers (`emmaArmL == N`, outfits, …) on
top of the 4 base layers. The earlier "partition" fix produced partial
"base + 1 part" deltas, which are not real states either.

**Fix — full-stack resolution at init-commit (user points 2/3, static form):**

1. The worker applies every `default` statement to the store (2,258 applied),
   exactly as `Default.execute` does at game start — so condition evaluation
   sees the same values a new game would.
2. For each LayeredImage the worker emits one COMPLETE state per observed
   attribute set (from show/scene statements) plus the default state: every
   contributing layer (Always + attribute-selected + condition branches
   resolved to their ACTIVE branch via `renpy.python.py_eval` in store scope
   — the same context `condition_switch_show` uses). States whose conditions
   cannot be evaluated are flagged (`assumptions`); unevaluable branches
   assume the first alternative.
3. `Attribute`-set computation mirrors `LayeredImage._duplicate` exactly
   (passed attrs + non-banned defaults; group siblings of passed attrs banned).
4. States are deduplicated host-side by full ordered-stack fingerprint
   (`_fingerprint`: ordered (source, x, y, zorder) tuple — user point 4), and
   every state composites its complete stack in one pyvips pass from the
   per-sprite decode-once RAM cache (user point 5).
5. LayeredImages whose default state resolves to no visible layers (all
   conditions false under game defaults — 54 in the sample game) are recorded
   as skipped with that reason instead of vanishing or rendering chimeras.

**Validated run (v7):** 469 manifest records (complete), **1,134 state files
rendered in 113 s** (86 MB; per-sprite decode-once + 8-way process pool ≈
5× faster than the original per-state file path), 0 errors, only 3 states
still flag missing components (the game's dangling file references),
0 reachable-but-empty usages. `ha`: 55 complete states (school-uniform base
of 15 coherent layers incl. the correct `boobs/bra/boobs2.png` — the dangling
`boobs1.png` reference disappeared because its branch no longer matches under
default values). `em`: 58 states, each 12 coherent components.

**Statement-commit capture during playthrough (user points 1/3, full form)**
remains the M3 deliverable: hooks after show/say/scene/hide commit,
`get_displayable_by_tag("master", tag)` → render the root displayable → RGBA
surface → pyvips encode; whole-screen composites via `renpy.render_to_surface`
on the master layer.

**Ground-truth verification probe (validated M3 snapshot seed):** a temp hook
with an interact callback can `renpy.show(tag)` at the main menu, then walk
`scene_lists.get_displayable_by_tag("master", tag)` — three findings baked
into the method: (1) call `ImageReference.find_target()` or the tree stays an
unresolved reference; (2) `DynamicDisplayable.child` is None until evaluated —
force `update(0, 0)` (or snapshot after a rendered frame; the main menu does
not render the master layer); (3) applying `default` statements at init makes
menu-time store state equal game-start state. Verified: the engine-built
stack for `sa` at defaults is **identical, 17/17 layers**, to our emitted
default state — `sa.webp`'s "multiple arms" (bare arms out of the sleeveless
vest + empty dangling shirt sleeves + arm behind back) is the game's own
default sprite, not a compositor bug.

## M2 results (runtime render + schema-2 manifests, `--mode both --workers N`)

- Pipeline: introspect → merge (`merge.py`: state planning, usage mapping,
  scene association) → parallel pyvips/WebP render (ThreadPoolExecutor,
  `--workers`) → manifests schema 2. Static pipeline kept as automatic
  fallback when the runtime worker fails.
- Validated run: 469 states planned, 426 rendered / 43 skipped / 0 errors;
  248/467 composites carry script usages, and **all 219 usage-less composites
  have tags that appear nowhere in show/scene/hide** (exit criterion: zero
  reachable-but-empty usages — met).
- `ha`: 436 usages, 105 runtime-resolved components. `kim`: runtime default
  state resolved through `get_displayable` (the old static guesswork is gone).
- **Dangling references are a game-data fact, not an extraction gap**: files
  like `chars/hazel/boobs/boobs1.png` and `bgs/museum/bgMuseum.jpg` are
  referenced by the scripts but absent from `archive.rpa` itself (verified via
  rpatool: 8,658 entries, no such names). The renderer flags them per state
  (`missing components: …`, `states_with_missing_components` in summary) and
  still renders the remaining layers — the substitute is complete except for
  files the game itself does not ship.
- Sequential render took ~550 s for 469 states; parallel rendering with
  `--workers 8` reduces this substantially (pyvips releases the GIL).
  **Correction from a measured benchmark** (5 heaviest sprites): the default
  libvips pool (1 thread/core = 32 here) collides with Python threads and made
  renders **40× slower** (2.0 s → 87.8 s per render). Even conc=1×8 threads
  loses to sequential (3.5 s vs 2.0 s per render) — sprite rendering is
  dominated by reading ~100 large PNGs per layered image. Therefore:
  **`workers=1` (sequential) is the default and fastest; `--workers N > 1`
  caps libvips concurrency to `cores // N` to avoid the cliff.** Final
  validated full run: 426 rendered / 43 skipped / 0 errors in 515 s.

## Hard-won runtime gotchas (apply to M2/M3 hook work)

1. **The store rebinds `list` and `dict`** (to Revertable containers) inside
   `init python`. `isinstance(plain_list, list)` is **False** there, so every
   container check against Ren'Py-internal objects must use
   `builtins.list` / `builtins.dict` captured at hook start (`_CE_LIST`,
   `_CE_TUPLE`, `_CE_DICT`). This single bug silently emptied the entire
   ATL/ConditionSwitch flattening; the code looked correct and only differed
   between init-time (worked) and command-time (failed).
2. `RawMultipurpose.expressions` entries are **`(expr, interpolants)` tuples**,
   not strings; `RawContainsExpr` uses singular `.expression`.
3. `RawChild` nests sub-blocks under **`.children`** (needed for
   `contains:` ATL blocks).
4. Say statements are **`TranslateSay`** (translation-wrapped) — match AST
   classes by identity (`renpy.ast` isinstance), never by `__name__`.
5. The runtime loads `runtime_base/game`, **not** `config.game_folder`
   (the staged copy used for indexing/outputs). Hooks and archive isolation
   must target `runtime_gamedir(config)`.
6. ImageReference names may be strings ("tag attr") or tuples — normalize via
   `tuple(str(name).split())`; fall back to `find_target()`.
7. `renpy.version` is an attribute on the `renpy` package itself.

## 1. Ground truth established by probes

**Proven working** (do not re-litigate):

- Bootstrapping the staged runtime works only through the game's own launcher:
  `"lib/py3-windows-x86_64/python.exe" CampMourningWood.py . run` with a temporary
  `init 999 python` hook in `game/`. The probe wrote `tmp_export_probe.json` with
  469 images in the registry and full script load in 1.63s. `renpy.quit(0)` from
  init terminates cleanly.
- Dead ends (do not retry): `import renpy` from a bare script
  (`ModuleNotFoundError`); even with sys.path fixed, `import renpy.display.*`
  dies in `render.pyx` (`renpy has no attribute 'object'`); calling
  `renpy.bootstrap.bootstrap()` directly dies (`__main__` lacks
  `path_to_gamedir` — the launcher sets `renpy.__main__ = sys.modules[__name__]`
  before bootstrapping).

**Corrected API facts (verified against this exact 8.3.2 tree):**

- `renpy.arguments.register_command(name, function, uses_display=False)` —
  `function` takes **no arguments**, parses its own args via
  `renpy.arguments.ArgumentParser()` (`parse_known_args` exists), returns falsy
  to terminate Ren'Py after the command. `uses_display=False` forces SDL dummy
  drivers automatically. Commands run in `post_init` — after full init, before
  gameplay.
- `--warp` is built in but takes a **`filename:linenumber`** pair (not a label)
  and requires `renpy.config.developer = True` (hook can set that).
  `renpy/warp.py` exists.
- `renpy.game.script.all_stmts` is a plain list (script.py:134), filled via
  `collapse_stmts` — fully flattened, no manual block recursion needed.
- `Show`/`Scene`/`Hide` carry a 7-tuple
  `imspec = (name, expression, tag, at_expr_list, layer, zorder, behind)`
  (also 6- and 3-tuple variants). `Scene.imspec` may be None (clear-only
  scene); `Scene.layer` separate. `ShowLayer` exists. `Say` (ast.py:467):
  `.who`/`.who_fast`/`.what`/`.attributes`/`.temporary_attributes`/`.interact`.
- `im.Image` → `.filename`; `im.Composite` (also `LiveComposite`, an alias) →
  `.size`, `.positions`, `.images`.
- `ConditionSwitch` is a factory returning
  `Position(DynamicDisplayable(condition_switch_show, switch, predict_all, ...))`
  where `switch` is a list of `(condition_string, displayable)` pairs.
- `DynamicDisplayable` has `.function`, `.args`, `.kwargs`, `.child`
  (None until first interaction).
- `LayeredImage` (store class, `renpy/common/00layeredimage.rpy:513`): `.layers`
  (Always/Attribute/Condition/ConditionGroup `Layer` objects), `.attributes`
  (list of `Attribute`), `.attribute_to_groups`, `.group_to_attributes`,
  `.name`. `Layer.get_displayable(attr_set)` resolves a layer for a given
  attribute set (None when not selected) — the runtime-accurate way to compute
  default/base states. `Attribute`: `.group`, `.attribute`, `.image`,
  `.default`, `.variant`; `Layer` checks: `.if_all`, `.if_any`, `.if_not`.
- Runtime introspection APIs all exist: `get_showing_tags(layer, sort)`,
  `get_attributes(tag, layer, if_hidden)`, `get_zorder_list(layer)`,
  `get_side_image(prefix_tag, image_tag, not_showing, layer)`.
- Duplicate-label hazard: `game/archive.rpa` **and** its extracted `game/archive/`
  both exist; the extracted dir collides with loose scripts. Moving the
  extracted dir **outside `game/`** (not just renaming in place — Ren'Py scans
  any subdirectory) fixes script load; the `.rpa` still supplies assets.

**Known limitation:** persistent is loaded before `init 999`, so the hook's
savedir override (`RENPY_EXPORT_SAVEDIR`) cannot isolate persistent reads.
Acceptable: the staged tree is disposable/gitignored; revisit in M3 if
playthrough behavior is affected.

**Current broken state this replaces:** static reports showed 384 images, 255
with empty `usages`, and missing components (e.g. `ha` base = body only,
`kim__kb3` missing brow).

## 2. Architecture — three layers

```
Host orchestrator (Python 3.14, pyvips)          Ren'Py workers (bundled Py 3.9, SDL dummy)
┌──────────────────────────────┐   spawn/NDJSON   ┌─────────────────────────────────────┐
│ plan → spawn workers → merge │ ───────────────► │ Mode 1 "introspect" (1 worker, fast)│
│ → render (pyvips/webp)       │ ◄─────────────── │ Mode 2 "playthrough" (N workers)    │
│ → manifests, progress, logs  │                  │ temp hook + register_command        │
└──────────────────────────────┘                  └─────────────────────────────────────┘
```

- **Mode 1 (introspect)** — one worker, no display, seconds: dumps the image
  registry (flattened concrete component plans), characters from the store, and
  every `show/scene/hide/say` site from `all_stmts`. Kills the empty-`usages`
  problem on its own.
- **Mode 2 (playthrough)** — N parallel workers, display init but dummy
  drivers, one start point each: fast-forwards the game (transitions off,
  auto-interact, auto-choice) and at every interaction snapshots the actually
  shown state (tags, attributes, zorder, resolved displayables, speaker, side
  image, current scene bg). Pixel-accurate drop-in substitutes for
  `ConditionSwitch`/`DynamicDisplayable` states.
- **Host rendering** — consumes NDJSON plans; composes with pyvips → WebP
  (existing deterministic file resolution + archive-dir fallback); Pillow
  fallback.

## 3. Worker protocol

- Hook file `game/zzz_converter_export_hook.rpy`, generated per run, deleted in
  `finally` together with its `.rpyc`.
- Mode 1 invocation:
  `python.exe CampMourningWood.py . export_introspect --out <shard.ndjson>`.
- Mode 2 invocation (M3):
  `python.exe CampMourningWood.py . run --warp <file:line>` with the hook
  auto-advancing (needs `config.developer = True` in hook).
- Env: `SDL_VIDEODRIVER=dummy`, `SDL_AUDIODRIVER=dummy`,
  `RENPY_LESS_UPDATES=1`, `RENPY_EXPORT_SAVEDIR=<temp>/saves`,
  `PYTHONIOENCODING=utf-8`.
- Isolation per run (host, try/finally, verified restore):
  1. Move extracted archive dirs (`.rpa`-stem sibling dirs) to a temp holding
     dir; restore after all workers exit.
  2. NDJSON shards in `<report_dir>/shards/`, one record per line, flushed per
     record so a killed worker still yields partial results.
- Record types: `meta`, `image_def`, `usage`, `character`, `state` (Mode 2),
  `scene_assoc` (Mode 2), `error`.

## 4. Capture specification

**Mode 1 — per registry entry**: name tuple → tag/attrs; class; flatten via:
- `ImageReference` → resolve through registry, recurse.
- `im.Image` → filename; `im.Composite` → `positions` + `images` (exact x/y per
  component).
- `Transform`/`Position`/containers → recurse child (+ raw transform kwargs).
- `LayeredImage` → enumerate layers with metadata (group/attribute/default/
  condition/if_all/if_any/if_not), compute default attribute set
  (defaults minus group-banned, mirroring `_duplicate` without
  `attribute_function`), and flatten `get_displayable(chosen)` per layer — the
  runtime-accurate base state.
- `ConditionSwitch` → all branches as variants (condition text + flattened
  displayable each).
- Generic `DynamicDisplayable` → function name + child if resolvable.

**Mode 1 — AST walk** over `all_stmts`: `Show`/`Scene`/`Hide`/`ShowLayer` →
`(tag, attrs, layer, zorder, behind, at_list, ATL flag)`; `Say` → speaker var
(+ `who_fast`, say attributes, short what-excerpt); `Label` table with
`filename:line`; each usage associated to the nearest preceding label in the
same file.

**Mode 2 — per interaction** (M3): speaker, `get_showing_tags(sort=True)` per
layer, `get_attributes` per tag, `get_zorder_list`, `get_side_image()`, current
scene tag, resolved displayable per tag → flatten → state fingerprint =
hash(tag, attrs, component plan). Overrides (init 999): `config.transitions =
False`, `_preferences.text_cps = 0`, afm on with 0 delay, auto
`renpy.end_interaction` for say, auto-pick/iterate choices for branch coverage,
`config.developer = True` (required for warp). Guards: `--max-interactions`,
wall-clock timeout, host kills straggler and salvages flushed records.

**Coverage/dedup merge**: states dedup by fingerprint across workers; each
state links back to every script usage site and playthrough hit counts;
registry images never seen in playthrough are exported from Mode 1 defaults and
marked `coverage: "registry-only"`.

## 5. Rendering (host)

- Component plans carry game-relative file paths → resolve through the existing
  file index (extracted `game/` tree + archive dirs); genuinely missing →
  recorded in the manifest (no silent gaps).
- Compose ordered by zorder with per-component x/y on the game's screen canvas
  (captured in `meta`), pyvips → WebP with alpha (default), Pillow fallback;
  output `composites/<character|shared>/<tag>__<attrs>__<fp8>.webp`.
- Parallel compose via `ThreadPoolExecutor` (pyvips releases the GIL);
  `--workers` flag.

## 6. Manifests (schema 2)

- **characters.json** — variable/display name/aliases, `image_tag`, side
  images, dialogue counts, per-tag composite records.
- **composites.json** — name, kind, output, status, full component list
  (file/x/y/zorder/conditions), non-empty `usages[]` (every script site +
  playthrough hits), coverage marker, fingerprint, canvas size.
- **scenes.json** — scene bg → characters shown/speaking, label anchors, say
  counts (association driven by real speakers, not bg-prefix heuristics).
- **summary.json** — per-stage timings, worker count, coverage stats, fallback
  flags.

## 7. Parallelism & budgets

- Mode 2 shards = warp targets (label `filename:line` from Mode 1's label
  table), one worker each, `N = min(cpu-2, 4)` default. Windows: no fork —
  `subprocess.Popen` only. Archive-dir isolation is process-global → host
  performs one move before spawning all Mode 2 workers, restores in `finally`.
- Per-worker timeout (default 300 s), kill + salvage; per-worker log tail
  captured into the result for diagnosis.

## 8. CLI / UX (existing `src/cli` vocabulary)

`python -m converter.composite [--mode static|introspect|both] [--workers N]
[--max-interactions K] [--format webp|png] [--clean] [--config PATH]`

Phases with `rule()`: Index → Introspect → Playthrough → Plan variants → Render
→ Manifests; `loading()` spinners on subprocess waits; `progress_bar()` over
the render loop and per-worker interaction counts; `step()/substep()` per
shard; logging to `logs/composites/<timestamp>.log` plus console `kv()` lines
with elapsed time per stage. `--clean` sweeps output/report/shard dirs and
orphaned hook files before a fresh run.

## 9. Static fallback preserved

If `runtime_executable` is missing or bootstrap fails, fall back to the current
static pipeline automatically and mark `engine: "static"` in `summary.json` —
existing behavior/tests stay green.

## 10. Milestones

| # | Deliverable | Exit criteria |
|---|---|---|
| M1 | Rewrite `runtime_export.py`: hook generator + host runner, Mode 1 only, archive isolation | **DONE** — NDJSON shard with 469 registry entries, characters, 35,461 usages; hook/archive restored after run |
| M2 | Host merge + pyvips render + manifests from Mode 1 | **DONE** — zero reachable-but-empty usages; `ha`/`kim` runtime-accurate and missing refs reported; parallel render; ruff+mypy clean |
| M3 | Mode 2 playthrough worker + parallel pool + warp starts + fingerprint dedup | ≥1 warp start per story label or documented skip; states captured with speaker/scene/side-image |
| M4 | Variant planning (ConditionSwitch branches, LayeredImage attr combos, DynamicDisplayable), scene/character association finalization | Per-variant files on disk; scenes.json populated from real speakers |
| M5 | CLI polish (spinners/bars/timing/`--clean`), README updates, full clean run, fix residual errors one by one | Summary shows coverage stats; PR-ready diff |

## 11. Risks → mitigations

- Custom-command assumptions → the M1 run itself is the spike; fallback to the
  proven `init 999` + `run` + `renpy.quit(0)` pattern.
- Duplicate labels → archive isolation with verified restore; orphan sweep in
  `--clean`.
- Warp/developer side effects (dev screens, skip behavior) → snapshot only at
  interaction points; fallback to natural-start playthrough with choice
  iteration if warp misbehaves.
- Game logic crashes mid-playthrough → per-worker try/except, partial-shard
  salvage, label marked uncovered rather than fatal.
- ATL/transform positions → record transform list; render with offsets where
  static; else default placement flagged in metadata.
- House rules → no git operations without explicit approval; hook/archive
  restore in `finally`; no secrets; temp files under the OS temp dir (not the
  repo); `uv run ruff` + `uv run mypy src/` before any commit.

## 12. Phase 5 — Path-sensitive walk + faithfulness overhaul (v9)

Status (Dec 2026): implemented and validated.

- **Walk**: the AST is interpreted over its control-flow graph with an
  iterative worklist of `(node, state, call-return-stack)` items — Menu/If
  fork per branch (no phantom fall-through when `else` exists or all choices
  have bodies), Jump enqueues the target, Call enqueues the callee with a
  pending return, Return resumes the caller. Per-(node, state) visited caps
  and step/time budgets bound the walk; unreached labels are walked once with
  an empty state.
- **Branch resolution**: engine-first — DynamicDisplayables evaluate through
  the engine's own `update()` against the (forced) store; the mirror
  resolver (`_ce_resolve_switch`) is the fallback for unevaluable
  conditions. `attribute_function` is honored in the chosen-set mirror.
- **Coverage budgets (P0.6)**: observed attribute sets are uncapped
  (longest-first); per-image state budget (10000, env-tunable via
  RENPY_EXPORT_STATE_BUDGET, deducts only new stacks) with explicit
  truncation fields in `image_def.state_budget`; global wall-clock budget via
  `RENPY_EXPORT_TIME_BUDGET`.
- **Partials (P0.7)**: stacks missing Always layers or defaulted group slots
  are emitted with `coverage: "partial"` + `missing_groups`, never dropped.
- **Unobserved enumeration (P0.8)**: per-group singletons + pairwise sweeps
  behind `--enumerate-unobserved` (default OFF — not script-reached), tagged
  `unobserved-constructible`.
- **Naming (P0.9 partial)**: all 24,645 dialogue nodes are `TranslateSay`
  (subclasses `Say`); `im.Composite`-style assembly images (haXS2*) resolve;
  ambiguous asset paths pick deterministically (shortest relative path).
- **Renderer (P0.4/P1.2)**: stable zorder stacking (was y-sort), WebP fast
  profile Q75/effort-0 default with `--quality/--effort`, per-stage timing
  in task results, `--bench N` harness.
- **Parity gate**: engine-vs-pyvips comparison (interior-alpha exact at
  1.00 RMS; interior RGB within encode floor + blend rounding) as the
  acceptance gate for any resolver change; tooling tracked under
  `src/converter/composite/validation/`.

## 13. Phase 6 — placement, ownership and screen composites (v10)

Status (Dec 2026): implemented and validated.

- **Placement fidelity**: `_ce_flatten` applies a wrapper's transform props in
  the `children` branch as well as the `child` branch (a `Transform` is a
  `Container`, so the early return used to drop every `xpos`/`ypos` of a
  layered layer). The props mirror `renpy.display.displayable.place`:
  `x = compute_raw(xpos, room_w) + xoffset - compute_raw(xanchor, child_w)`.
  Anchors are carried through the pipeline (`ComponentRef.xanchor/yanchor`)
  and applied after decode (`renderer._apply_anchor`), because the anchor is
  a fraction of the CHILD's size.
- **Ownership**: `merge.resolve_character_owner()` resolves a composite's
  character from the exact image tag, the asset folder (strict majority of
  components), the tag's leading camel-case token, or an upper/digit-bounded
  tag prefix — so character sprites land in their character's directory and
  mixed/background composites stay in `shared/`.
- **Screen composites**: `show screen` / `call screen` sites are captured with
  the path's variable snapshot; each screen is evaluated through the engine's
  screen pipeline (`renpy.ui.detached()` + `renpy.ui.default_fixed()` +
  `screen.function(**scope)`) and flattened into one composite. Screen-only
  image parts are marked `part_of` + `renderable: false` instead of being
  rendered standalone. Screens the walk never reaches fall back to the static
  site index (`site_kind: "static-default"`).
- **Budgets**: the screen phase is bounded by `RENPY_EXPORT_SCREEN_BUDGET`
  (120 s default) and a per-screen state cap (64); the AST walk's step
  budget is `RENPY_EXPORT_WALK_BUDGET` (400k per phase) with a wall-clock
  guard `RENPY_EXPORT_WALK_SECONDS` (260 s).
- **Diagnostics**: `RENPY_EXPORT_DEBUG_SITES` enables the per-site debug
  counters (claims/calls/returns/site snapshots); they are not collected in
  normal runs.
- **Parity gate**: extended with background/scene cases (`bgLake`,
  `bgLake__v_defBarrLake_s_Lake_s`, `bgHome`, `bgDesk`) — 18/18 PASS.

## 14. Phase 7 — path normalization, grounded bare conditions, dedupe (v10.1)

Status (Dec 2026): implemented and validated.

- **Double-slash asset paths**: the game's own scripts declare
  `"bgs/mess/broken//bgMessMorning.jpg"`. `resolve_component_path` collapses
  duplicate slashes before the direct/index/suffix matching, so the main
  layer of `bgMessBroken`/`bgPoolBroken` (and every other double-slash
  reference) resolves instead of being silently dropped.
- **Bare truthiness conditions**: `_ce_cond_vars_all` captures every
  identifier a condition reads (`if haXS2Cor:`, `not futureView`), not just
  comparison operands. String literals are stripped first, function calls and
  attribute roots excluded. Bare-condition variables join the layered-image
  `dims` map, so per-site resolution FORCES the path's grounded value; the
  screen evaluation's second round adds the condition variables of the images
  a screen adds. `haXS2Blow` now renders both script-reached branches
  (`haXS2Cor=True` for the corruption scenes, `False` for the ending).
- **Content dedupe**: (1) placement-fingerprint dedupe before writing —
  identical placements over identical layer files share one output, the
  fingerprint carries layer PATHS (indices collide across sprites); (2) a
  byte-level SHA-1 sweep after rendering removes files that differ in
  placements but not in pixels, repointing manifest references with
  `state.duplicate_of`. 268 of 2231 states share files; 0 duplicate files
  remain; 0 dangling output references.
- **Static screen-part scan**: the screen's SL AST is scanned for quoted
  image-name literals (`positional`, keyword values, through `children` and
  `SLIf.entries`) and the result is unioned into `uses_images` after a
  registry-name filter — so parts added behind unexecuted branches
  (`amXS1Makeup` under `makeupPotionActive=False`) are still classified as
  screen members instead of standalone sprites. The hook must match lists
  with `builtins.list`: `renpy.minstore` rebinds `list = RevertableList` in
  game code, so plain parser lists fail `isinstance(x, list)`.

## 15. Phase 8 — action-grounded states + a hard timeout contract (v10.3)

Status (Dec 2026): implemented and validated.

- **Widget-action grounding**: screen button actions (`SetVariable`,
  `ToggleVariable` — this engine stores the target as `field`/`object`, not
  `variable`) are READ, never executed, from two sources: a static scan of
  the SL AST's `action`/`alternate`/`clicked` keyword expressions (covering
  branches the default evaluation never builds — the potion button lives in
  `sexUIActive == 2`), and the evaluated widget trees. Each assignment is
  treated as ONE player-reachable value from the scene showing that screen:
  variants whose path snapshot lacks the variable are rendered with
  `state.grounded_by` provenance (var, value, screen, action). Screen
  `if`-condition variables join the per-screen variable set (the SL
  analysis's `not_constant` misses branch conditions). Layered-image site
  states get the same enrichment, and `state_budget.grounded_dims` records
  per variable which values were grounded where — completeness is a
  measurable manifest property, not an assumption.
- **Timeout contract**: `DEFAULT_TIMEOUT_S` (1200 s) must exceed the hook's
  internal budgets, which are now DERIVED from it in `run_introspection`
  (time budget 74%, walk guard 30%, screen budget 40% — the shares are
  ASSIGNED, not `setdefault`, so a stale environment variable cannot push
  the worker past the parent timeout). `--introspect-timeout` exposes the
  knob.
- **Loud failure, no destructive fallback**: a runtime failure exits 1 with
  the worker-log tail; the old static parser pipeline is opt-in via
  `--allow-static-fallback` (it then runs with `clean=False`, keeps the
  partial shard, and records `runtime_fallback` in the summary).
- **Partial-shard salvage**: a timed-out worker that wrote a meta record
  and image defs is merged (`introspect_timed_out: true` in the summary).
- **Render pool**: adaptive chunking (`max(24, ceil(states / workers))` —
  a 390-state sprite re-decoded its layers ~17x under fixed 24-state
  chunks), slice-only pickling per submit, and
  `access="sequential"` + `copy_memory` for one-shot layer decode.

## 16. Phase 9 — atomic clicks, no chimeras (v10.4)

Status (Dec 2026): implemented and validated. Driven by a user spot-check
that flagged eight wrong composites (report §11).

- **ATL animations are frame sequences.** An image block containing
  `Repeat` is an animation: `_ce_flatten` keeps only the FIRST frame
  (`_ce_atl_is_animation` / `_ce_atl_first_frame`). Before this,
  `dndPartyAttack_amber` — a ConditionSwitch of animated images — stacked
  its attack and idle frames into one overlapping sprite, and
  `riverWiggleFX` blended its two frames.
- **One click = one atomic transition.** `_ce_action_transitions` records
  `{screen: [({var: value, …}, action repr)]}`. A multi-assignment action
  (`SetVariable("veXS6BG", 2), SetVariable("veXS6Mouth", 0),
  SetVariable("veXS6Brow", 0), SetVariable("veXS6Eyes", 0)`) is applied as
  a unit; the old per-variable pool cross-producted it into states the
  game cannot reach. Transitions are signature-deduped per screen — the
  evaluated widget tree re-offers the same actions on every resolution,
  which grew the pool quadratically and overran the screen budget
  (136.6 s > 120 s, silently zeroing every screen processed after it).
- **Screen states are `site truth + one click of this screen`.** No
  cross-product across variables and no cross-screen seeding. An action
  that Jumps folds the target label's leading assignments into the
  transition, so `$ youCostume = 6` yields `youTop = 6; youHair = 1` —
  what the click observably produces — instead of a costume index with no
  layeredimage branch.
- **Diagnostics**: a screen whose compiled function raises now emits a
  `screen-eval:<name>` error record instead of silently producing zero
  states.

## 17. Phase 10 — say grounding and audit hardening (v10.5)

Status (Dec 2026): implemented and validated (parity 18/18, 0 render
errors).

- **Say-with-attributes is walked.** `y ye4 "…"` resolves the speaker's
  `image_tag`, applies the attribute mutation to the cumulative container
  AND ADVANCES THE PATH STATE, so a later `show` on the same path resolves
  against the post-dialogue state. `apply_attributes` mutates the shared
  container, so the mutation is saved/restored — without that, consecutive
  dialogue lines accumulated each other's attributes and the sets grew
  without bound (giant suffixes, over-long paths, `VipsForeignSaveWebpFile`
  failures). `say` is a mapped statement in `map_usages`: the substitution
  index now covers 13,310 dialogue sites.
- **State naming carries everything that distinguishes a state** (attrs +
  variable combo), and the collision disambiguator re-derives from the base
  (`~2`, `~3`) instead of appending to a growing suffix.
- **MAX_PATH guard** on output paths; an empty suffix still names the base
  file `<tag>.webp` (the parity gate looks composites up by tag).
- **Truncation is loud**: the budget deducts only new stacks, the default
  is 10000, and a truncated run prints
  `Coverage INCOMPLETE: N grounded states were truncated …` plus
  `coverage_truncated_total` in the summary.

Reachability contract (the user's standing requirement): every rendered
state corresponds to one concrete program point — a walked show/scene/say
site under its path variable snapshot, optionally plus one real widget
click from a co-visible screen. Nothing is enumerated combinatorially.

## 18. Phase 11 — button guards and mid-scene frames (v10.5)

Status (Dec 2026): implemented; validated against the user's spot-checks
and the parity gate.

- **A click carries its guards.** The static screen scan walks the SL2
  AST's condition chain (`entries`) while it records a widget action, so
  every transition knows the conditions under which its button exists and
  the branch it selects. The `else` branch is guarded by the negation of
  the preceding conditions (`SLIf.execute` takes the first match). At a
  site, a transition is applied only when its guards hold — which removes
  the class of "the button was not on screen" states:
  `ghXS2` with `ghXS1Head 5` (the value only ghXS1's own button
  produces), `giXS1` with the photo-UI pose overlays in a scene where
  `photoUIActive` is False, `amXS1V1` with `eyes 3` under `head 1`.
- **Clicks that the player can reach by clicking first.** A failing guard
  is not automatically a veto: the on-screen click pool is searched for a
  transition that sets the guard's variable, and that click's assignments
  become the state's required preconditions (restricted to the variables
  the composite renders). The sex-UI potion variant survives this way
  (`sexUIActive == 2` is reached by the UI's own arrow button), and
  amber's `eyes → 3` click becomes the drawable head-2 variant instead of
  the headless one.
- **Unjudgeable guards are not vetoes.** A guard whose variables are all
  grounded at the site is enforced (the game proves the button is not
  there); a guard on a variable the target renders is enforced; an
  inventory threshold (`potionWhoreMakeup >= 1`) is ignored, because the
  player's holdings depend on the playthrough, not on the program point.
- **Mid-scene frames are grounded in the script.** The walk tracks the
  on-screen screen stack (`show screen` adds, `hide screen` removes) and
  records every on-screen screen's state after each script mutation, so a
  scene's later frames (the `ghXS2` head/eye/overlay changes) are exported
  as what they are: program states, not click guesses. Two rules keep the
  capture faithful: one record per **statement** (a `$` statement is
  atomic — the game never renders the values between two assignments of
  it), and `call screen X` does **not** join the stack (a called screen is
  removed when the call returns).
- **A screen's state is keyed on what it DRAWS.** The fingerprint of a
  screen's state is its own non-constant variable names plus the
  condition variables of the images it draws (a screen part switches on
  its own conditions — `haXS2Arms` on `haXS2Cor` — and the parts belong to
  the screen under the `<Screen><Part>` convention). Fingerprinting the
  whole path state instead counted mutations of variables the screen does
  not read as new states: the site count went 3.2k → 36.5k, the screen
  phase ran out of budget, and every screen after that point was emitted
  with zero states. The screen phase resolves the **same** variable set, so
  the walk's fingerprint and the phase's state composition cannot disagree.
- **One resolution per distinct state.** The same base state, the same
  guard values and the same call arguments always yield the same
  composition and the same click set; the sites differ only in provenance,
  which the usage records keep. The screen phase skips the duplicates
  instead of re-evaluating every guard for each of them.
- **Budgets.** The screen phase's share of `--introspect-timeout` is 0.40
  (walk 0.30, introspect total 0.74); the default timeout is 1200s. The
  click pool is built per screen and resolved once per site, with cached
  guard evaluations — the phase must not run out of budget, because a
  screen that is skipped is emitted with zero states.
- **The per-screen state cap is 1024** (`RENPY_EXPORT_SCREEN_STATE_CAP`;
  256 until round 20, when the faithful album carries pushed the photo-UI
  screens past it; `scXS1` needs 535 states). The mid-scene capture made
  the screens legitimately stateful (`giXS1` has ~200 distinct renderings)
  and the old cap of 64 silently dropped the rest. Every screen that
  reaches the cap is named in the summary (`screens_state_capped`) and
  warned about.



## 19. Phase 12 — persistent guards and the progress-gate filter (v10.6)

Status (Dec 2026): implemented; verified against the `intro32` shard and the
user's spot-checks (§15 of the analysis report).

- **A persistent guard is judgeable now.** `_ce_cond_vars_all()` skips the
  namespace root `persistent` and every dotted name, so the guard
  `persistent.phGloryHole4` produced an EMPTY evaluation environment, `eval`
  raised `NameError`, and the resolver read that as "cannot judge" — and
  passed it. Every persistent-gated button (the whole photo album, the
  journal outfit shop) was clickable on every path. `_ce_guard_env` now
  binds a `persistent` view built from the path's own persistent value,
  else the **declared** `default persistent.X = ...`, else the live object —
  never the live object alone, because `renpy.persistent.update()` runs
  before the init phase and may carry a real save's progress.
- **A pure-persistent gate is a progress gate.** When such a guard fails and
  the game assigns that persistent somewhere, the guard is ignored the way
  the inventory thresholds are: whether the player has unlocked it is
  progress, not a property of the program point. The strict fresh-game
  model would otherwise close every photo-album gate and delete the real
  replay-gallery route with the fictions.
- **Progress-gated states must be scene-grounded.** A gate click re-shows a
  screen whose variables are leftovers from the scene that opened it; a
  walked path that never played that scene falls back to the store default
  and renders a partial stack (`ghXS2` with `ghXS1Head = 0`: no head, only
  the unconditional `samEyes1.png` — a floating eye). The filter computes
  the variables every NON-gated state of the same image grounds (the
  intersection — what the script provably always initializes) and drops
  gated states missing one. Measured on the round-10 corpus: 548
  gallery-preview states, 509 of them resting on a default-guessed
  variable, 399 missing an always-initialized variable — including all six
  headless `ghXS2` states; the filter keeps the 149 whose path grounded
  every one of them. Per-image counts land in
  `progress_gated_dropped`.
- **The walk is time-bound.** The 400k step cap was binding (the run
  stopped at ~800k steps with ~90k statements still enqueued, and the
  cut-off moved per-screen coverage: `giXS2` 183→155 states). With a
  2,000,000 cap the walk exhausts its 360 s wall clock first — 1.55M steps,
  108,782 sites, 1.9× the sites the old cap reached — so the clock governs
  the walk and `walk_time_budget_exceeded` reports it.

Hook contract unchanged: `--introspect-timeout` (default 1200 s) still
derives walk 0.30 / screens 0.40 / total 0.74; `RENPY_EXPORT_WALK_BUDGET`
now defaults to 2,000,000 steps.

## 20. Phase 13 — the walk judges its branches (v10.6)

Status (Dec 2026): implemented; measured in §16 of the analysis report.

- **`If` branches are conditional now.** The walk enqueued EVERY branch of
  every `if` (`renpy/parser.py if_statement` gives one `If` node with FLAT
  entries — `elif` is a sibling entry, `else` an entry whose condition is
  the literal `'True'`). Walking `if journalPhoto == 11.40:` on a path that
  never set `journalPhoto` is what produced the photo-album preview states:
  the branch body ran, `show screen ghXS2` became a site, and the site's
  state — no `ghXS1*` variable configured — is the headless photo preview.
- **`_ce_walk_cond(cond, vm)`** judges a branch the way the guard resolver
  judges a click: the path's value first, then the store default (which IS
  the value of a variable the path never assigned), and `_CE_UNKNOWN` makes
  the condition *unjudgeable* — the branch is still walked. An `elif`/`else`
  entry additionally requires the negation of its predecessors (the same
  rule the screen guard scan uses); the implicit else (the fall-through) is
  suppressed when an entry provably ran.
- **Menu choices stay condition-blind** on purpose: a locked choice's
  condition is usually an inventory threshold (`itemWood >= 5`), which is
  player progress rather than a program property — the class the guard
  resolver already refuses to judge.
- **A provably-false branch can still be walked when the game itself
  produces the values its condition names.** `_ce_branch_assumptions`
  returns `{var: value}` for a condition that is a conjunction of
  `var == <literal>` terms whose literals the script assigns somewhere; the
  branch is then walked under those values as path assumptions. This
  restores the loop-dependent scenes the judging had skipped — amber's
  "unstuck" scene sits behind `elif amberSocial == 3`, which holds only on
  the visit AFTER a social event set it, a day-loop the walk's per-node
  state cap merges away — and it leaves the click-only branches skipped:
  `journalPhoto` is never script-assigned, so the gallery previews stay
  unreachable. An assumed entry never suppresses the chain's fall-through.
- **The guard environment is best effort by contract.** Any failure to
  build it returns what was built so far (the eval then raises on the
  missing name and the resolver reads "cannot judge") — an aborting
  environment silently emptied seven images' state lists in the first
  measured run. The plain-store `default`s live in a hook-level dict
  (`_ce_store_defaults`) the pre-scan only mutates, because the hook runs
  at init 999, before the game's `default` statements are applied.

## 21. Phase 14 — performance contract (v10.6)

Status (Dec 2026): measured on the reference machine (i9-14900HX, 24C/32T),
§17 of the analysis report.

- **Path resolution is memoized** (`resolve_component_path`, lru_cache per
  (source, game folder)). Archive-backed sources miss the exact index and
  scan every entry, which was 99.7% of the pre-render task build. A
  caller-supplied `file_index` bypasses the memo (its verdicts must not be
  cached under the folder key). 310 s → 16 s.
- **`--workers` defaults to 16** (was 8). Measured: 131 ms/state at 8
  workers, 102 at 12, 97 at 16 — memory-bandwidth capped, 16 is the
  measured best. VIPS_CONCURRENCY stays 1 per worker by design
  (parallelism from processes, not libvips threads).
- **`smart_subsample` is off** in `_write_webp`: libwebp's sharp-YUV
  resampler tripled the encode for no visible gain at Q75 on game art.
  `reduction_effort=0` stays (free). Any encoder change obligates a parity
  gate re-run.
- **Introspection caches**: `_ce_cond_vars_all` (tuple, shared), and the
  layered path's click pool is built once per label set with its
  applicability verdict cached per (label set, guard-relevant values) —
  the guard-relevant names include `persistent.X` references, which the
  condition-variable extractor reports only as namespace roots.
- **`resolve_state` is deliberately NOT memoized** — it is not pure
  (DynamicDisplayable layers evaluate through the engine; update functions
  carry side effects), and memoizing it silently dropped two real `tes`
  states. Measured, then reverted.
- **Correctness hardening in the same round**: an unresolved state no
  longer claims the fingerprint a resolved twin needs (separate
  fingerprint sets); `unresolved_states_total` / `_tags` are in the run
  summary and printed; `_prep_placement`'s cache key includes `zoom_y` and
  groups alpha by effect (`None`/1.0 opaque vs <1.0) so an opaque
  placement can never reuse an invisible buffer.

## 22. Phase 15 — grounded paths and parts (v10.8)

Status (Dec 2026): implemented; measured in §18 of the analysis report.

- **The walk stops at label boundaries.** Ren'Py's AST chains the last
  statement of a label block to the next top-level statement for the
  compiler, but at runtime the label ends. The walk now models that:
  a `Label` reached through `node.next` is an implicit return (pop the
  call stack, or end the path), never an entry into the next label. This
  was the real root cause of the phantom `tod=5` bgCabins1 state; the
  earlier "call screen lacks a `Return()` action" theory was disproved by
  the state's recorded trail.
- **Call return sites are unwrapped.** `call x from _call_*` stores a
  synthetic LABEL as the continuation, so the boundary rule must not apply
  there. `_ce_resume_site` enters the return-site label's block; the first
  cut of the boundary rule treated it as another boundary, ended every
  called label's continuation, and was caught by the full-run state
  comparison before it could land.
- **`default` declarations are not script-produced branch values.** They
  remain the judge's fallback for variables a path never assigned, but they
  no longer justify re-opening a provably-false branch (`introStage == 0`)
  on a later pass through the same label.
- **An unassigned dim's default becomes a guess only on evidence.** When a
  site's grounded value selects no layer in its whole condition family,
  every other dimension of that missing branch is ungrounded, and a
  concrete non-default value for one of those dimensions is observed
  elsewhere, the state is recorded `unresolved` with `assumption_evidence`.
  Values the site grounds, `<unknown>` observations, and branches suppressed
  by another grounded dimension never trigger the rule.
- **Nested image references are collected statically per definition**
  (`nested_images`), from every layer rather than only layers selected by a
  grounded state. The merge applies the established screen-part rule:
  never-shown nested parts get `part_of` + `renderable: false`.
- **Quoted expression usages are unwrapped** in `map_usages`, so
  `show expression "name"` attaches to the registry image.
- **Expected no-ops are not errors.** The clear-run probe's expected skip
  path is silent; shard errors fall back to the 3 known benign
  `screen-eval` records.

## 23. Phase 16 — click-carried seeds for click-only labels

Status (Dec 2026): implemented; measured in §19 of the analysis report.

A label reachable only through a screen button is entered in a real
playthrough with the store the click carried — the show-site's snapshot plus
the button's own assignments. Seeding such labels fresh fabricated replay
states: `ghSamReplay` never resets `ghXS1Body`, so the body the originating
scene set was missing from every replay composite.

- `_ce_collect_jump` records `(label, click-assignments)` per screen
  (deduped). The label comes from the action's `.label` attribute — the AST
  node's `.target` is a different thing and reads as None on actions.
- `_ce_click_only` = screen jump targets present in the label map and never
  script-jumped/called. Computed after the screen-action scan fills the map.
- Phase 1 skips their fresh seeds; phase 1.5 seeds them carried, iterating
  to a fixed point (transitive replay chains); phase 1.6 falls back to fresh
  seeds for labels whose jumping screen never appeared on a walked path.
- Carried seeds keep their own claim namespace through the path — one click
  context is one playthrough, and sharing the 4-slot per-node cap evicted all
  but the first four seeds at the next statement.
- Caps are explicit and reported: 12 show-site snapshots per (screen, target,
  assignment set), 4000 carried seeds total
  (`walk_carried_site_cap_hits` / `walk_carried_total_cap_exceeded`).

## 24. Phase 17 — carried store diversity (v10.9+)

Status (Dec 2026): implemented; measured in §20 of the analysis report.

A click-only label's faithful entry store is the show-site snapshot of the
screen the click happened on. But a screen can hold hundreds of distinct
stores (every replay label ends at the photo album), and the site list was
deduplicated by the screen's RENDERING variables — which kept 2 of the
album's 446 stores and let the photo viewer resolve its states from store
defaults. The result was bodies without faces on every photo-album screen.

- `screen_carry_sites` records the same sites deduplicated by the FULL
  store, and the carried seeding reads it. The screen phase keeps the cheap
  rendering-variable dedupe — it does not care what a click would carry.
- Per (screen, target, assignment set), the candidate stores are projected
  onto the variables the click's branch reads: the rendering variables of
  the screens the target showed on paths whose snapshot matches the click's
  own assignments BY VALUE. Candidate stores that bind none of them are
  indistinguishable for this click and share one seed; the rest spend the
  site cap one per distinct binding.
- Seeding is coverage-first: phase A seeds every pair once, phase B seeds
  the informative variants. Without it, the global seed budget ran out
  before all click-only labels were seeded (195 of 233) and they silently
  fell back to fresh stores.
- The seed is the candidate's FULL store; the projection only selects it.
  The carried tag includes the projection, so each distinct carried store
  walks in its own claim namespace — sharing one namespace across a pair's
  seeds let the 4-slot per-node cap evict all but the first four stores.
- A dim the path never assigned keeps the store default, and that default
  is a fact only if the store holds it. When every sibling site of the
  screen grounds the dim to a layer-rendering value, the default suppresses
  a layer the game always shows, so the state is recorded `unresolved` and
  never rendered. Requires at least two sibling sites; a screen with one
  site has no sibling evidence and keeps its default-resolved state.

## 26. Phase 18 — GUI component strip is a named decision (review-driven)

Status (Dec 2026): implemented; measured in §21 of the analysis report.

The components half of the GUI filter strips a composite's `gui/` layers
because the game draws those from the unconverted originals. It ran
unconditionally on every non-filtered composite with GUI assets, so a screen
whose pixels are entirely GUI art — the exact case the gameplay guard
protects — was stripped to nothing: 14 composites (journal, interactUI,
wardrobeUI, the minigames, ...) rendered as empty files, invisible in the
summary except as generic per-state skips.

- A state that would lose every component is dropped and counted
  (`gui_states_emptied`); the composite that loses ALL its states becomes
  non-renderable with `gui_emptied` and a strip-specific reason in its
  manifest record. Stripping and emptying are separate counters, and the
  run output reports both.
- `RuntimeComposite.states` is rebound to the post-strip list (the strip
  used to rebind a local, so summaries and render tasks kept the emptied
  states), and `component_count` is refreshed per state.
- `uses_images` are image names; they are resolved through the registry to
  component paths before classification. Unresolvable names are recorded as
  `static_references` and never feed the asset ratio.
- `_STANDARD_GUI_RE` matches Ren'Py's real variant convention (numeric or
  `_screen`); the permissive `_\w+` classified any screen whose name began
  with a canonical one.
- `action_classes` is re-snapshotted after the widget tree is evaluated, so
  classes discovered only at evaluation time protect the screen.
- The mode is normalized once in `plan_composites` and validated in
  `generator.run` before the introspection; it is stamped into every `gui`
  verdict so composites.json is self-describing.
- Known gaps carried forward: no `SLUse` traversal; `RENDER_ACTIONS`
  excludes `SetScreenVariable`/`SetLocalVariable`/`SetDict`/`Function`;
  playthrough states bypass the strip; the static fallback classifies with
  less evidence (recorded as `gui_evidence`).

## 27. Phase 19 — engine floor, hook compile gate, crash recovery

Status (Dec 2026): implemented; measured in §22 of the analysis report.

- **Floor = Ren'Py 8.x.** The hooks are Python 3 (f-strings, PEP 526) and
  every Ren'Py 7.x runs Python 2.7 — renpy.org on 7.6: "a feature release
  that retains support for Python 2.7". `require_python3_runtime` checks
  `runtime_version` and the interpreter layout (`lib/py3-<platform>`) and
  raises with the explanation; both runners call it. The package README
  states the floor.
- **Compile gate**: both hook bodies are compiled as Python 3 in the test
  suite (the playthrough body needs its placeholder substituted). A hook
  syntax error now fails in a second instead of after a full run.
- **Crash recovery for archive isolation**: the isolation writes
  `archives-isolated.json` into the REPORT dir (never the temporary holding
  dir) and the next run restores from it before isolating, so a hard-killed
  run cannot leave the game silently missing its extracted copies. A
  truncated marker is left in place and reported, not wedged.
- **Shared deadline**: `RENPY_EXPORT_TOTAL_BUDGET` (0.95 of the introspect
  timeout) bounds all three phases — each runs until
  `min(own cap, shared end)`. The per-phase caps (0.30 walk / 0.40 screens /
  0.74 state resolution) overlap the parent timeout by design history, and
  a slow walk could push the worker past the parent's kill.
- **Parity gate containment**: the probe saves are redirected out of the
  live game tree.
- Carried forward: `runtime_probe.py` (second bootstrap, opt-in path),
  static-pipeline classification parity (labelled in its manifest), and a
  py2 hook port (out of scope now that the floor is explicit).

## 28. Phase 20 — guarded actions and scene-entry stores (v11.2)

Status (Dec 2026): implemented; investigation and measurements are in §23
of the analysis report.

- **Evaluate screen-language keyword expressions as the engine does.**
  `action`, `alternate`, and `clicked` values are parser AST nodes, not
  necessarily strings. `_ce_screen_action_value` uses `ccache.ast_eval`,
  `slast.compile_expr`, and `renpy.python.py_eval_bytecode`; construction
  of the action is side-effect-free. This restores the static scan's
  branch guards instead of relying solely on the already-filtered widget
  tree.
- **Inherit guards by exact transition signature.** The evaluated tree's
  action first matches the static transition's complete `(variables,
  values)` signature. A variable-set match is only a fallback when all
  candidates agree on the guard chain.
- **A branch-enabling click must preserve the whole guard chain.** When
  `_ce_guards_resolve` borrows a pool click to satisfy a failing guard,
  `_ce_guard_chain_holds` evaluates the resulting state against every
  guard of the button being applied. A click that leaves the button's
  branch cannot enable that button.
- **Carry sites must be able to show the clicked button.** Jump actions
  retain their guard chain. A site vetoes the carry only when its known
  values contradict a guard; unknown variables and pure-persistent
  progress gates do not veto. Rejected sites are counted in
  `walk_carried_sites_guard_rejected`.
- **A fresh replay does not inherit scene-owned residue.** Ren'Py ordinary
  variables can survive `Jump`, so a replay button may carry values from
  an earlier viewing into the target's opening render. Those are not
  independent scene-authored variants for this export. The seed drops a
  carried value when `_ce_label_assigns` proves the target label produces
  that exact value itself. Values the target never produces remain carried
  (caller-established bodies/outfits), the declared default is retained,
  and the click's own assignments always override the store. Drops are
  counted in `walk_carried_residue_dropped`.
- **The per-screen cap is 1024.** Album carries produce 278
  `arXS2` states and 535 `scXS1` states; 512 still truncated `scXS1`.
  Reaching the cap remains a loud coverage warning.
- **Opt-in diagnostics**: `RENPY_EXPORT_DEBUG_ACTIONS=<screens>` writes
  the registered transitions/guards and the named screens' per-site guard
  verdicts beside the shard. It is off by default and its output is a
  temporary diagnostic, not a manifest input.

Validation: a clean `--gui-filter all` run rendered 7,766 states across
417 composites with zero render errors and no coverage-truncation warnings;
parity 18/18, 134 tests, ruff and mypy clean. Emma's `emXS1V1` contains
exactly the seven
scene-authored states, and all four reported residue composites are gone.

## 29. Phase 21 — grounding verdicts and phantom suppression (v11.3)

Status (Dec 2026): implemented; investigation and measurements are in §24
of the analysis report.

- **Every state carries a grounding verdict.** `grounding: "site"` when
  the state's variable values include at least one dimension grounded
  from a walked site's store snapshot; `grounding: "defaults"` when the
  stack was resolved from the declared store defaults (the game-start
  base state and the observed-attribute-set pass). The merge copies the
  field into `composites.json states[].state`, so a consumer can refuse
  a defaults state in favor of a grounded one.
- **A defaults state covered by a grounded state is a phantom.** When a
  show/say site grounds only some dimensions, the observed attribute set
  is still resolved with the declared defaults for the rest. Those
  defaults can contradict the script's own discipline (bare-arm layers
  under a sleeved hoodie). The hook drops a defaults-resolved state when
  a complete site-grounded state's attribute set is a superset, then
  drops any other defaults state with the same rendered pixel stack
  (same sources, order and transforms; zorder values and group metadata
  are ignored, since different group members land at different layer
  indexes but render identically).
- **The base state is never suppressed.** The attribute-less game-start
  state is the completeness gate's baseline; only non-empty attribute
  sets are dropped. Unresolved records (`renderable: false`) are never
  dropped either.
- **Suppression is measured, not silent.** Each affected image reports
  `defaults_states_suppressed` and up to 16 `suppressed_defaults_samples`
  (attribute set + reason) in its `state_budget`.

Validation: a clean `--gui-filter all` run rendered 6,551 states across
417 composites with zero render errors and no coverage-truncation
warnings; parity 18/18, 141 tests, ruff and mypy clean. Sam's `sa`
composite shrank from 33 to 18 states, all three reported four-arm
phantom files are gone, and Emma's `emXS1V1` still has exactly the seven
scene-authored states.

## 30. Phase 22 — random candidates and the unresolved review file (v11.4)

Status (Dec 2026): implemented; investigation is in §25 of the analysis
report.

- **Random assignments resolve to bounded candidates.**
  `renpy.random.randint(a, b)` with span ≤ 16 and
  `renpy.random.choice(<literal>)` with ≤ 8 items become candidate sets in
  the path state; the site pass emits one state per candidate combination,
  bounded at 8 per site (overflow keeps the first candidate and is counted
  in `random_candidates_truncated`). Anything else random (floats,
  shuffles, computed expressions) stays UNKNOWN.
- **Alias assignments survive trailing comments.** The reset utilities
  annotate their lines; the un-annotated alias regex fell through to the
  opaque branch and poisoned the variable with UNKNOWN after every reset.
  Compound assignments strip a quote-aware comment tail.
- **The unresolved review file.** Every run writes
  `reports/unresolved_review.json`: unresolved states (dims, cause,
  evidence, sites), screen-evaluation errors with diagnoses, and
  missing-component states (`rendered-without` keeps the remaining
  layers, `skipped-all-components-missing` had nothing else to draw). The
  remaining unresolvable class — clear-the-CG leftovers whose store value
  only a cross-label dataflow could know — is recorded, never rendered,
  and waits for human review there.

Validation: clean run 6,570 states / 417 composites, 0 render errors,
unresolved 148 -> 143 across 44 -> 33 tags, screen errors 3 -> 2, parity
18/18, 146 tests, ruff and mypy clean.

## 31. Phase 23 — the playthrough clicker and cross-label grounding (v11.5)

Status (Dec 2026): implemented; investigation is in §26 of the analysis
report.

- **The clickable-screen bypass enumerates showing screens.**
  `renpy.current_screen()` is only valid inside a screen update; the
  bypass now walks `get_showing_tags("screens")` and clicks the first
  non-GUI screen with an untried candidate.
- **The click tried-set is semantic and progress-based.** Actions are
  keyed by class + story fields (never the instance address); each gets
  three blind tries, all re-opened when a new visual state is captured.
  Ambient ATL frames are capped per tag and only a tag's first captures
  count as progress; stall guards (150 interactions / ~90 s frames
  without progress) end the capture cleanly instead of hanging.
- **Phase 2 enters with the game-start store** (tracked `default`s only)
  through its own claim namespace, and the carried seeding re-runs after
  it, deduped by (pair, projection, grounding marker) so grounded site
  snapshots seed the click-only chains the fresh phase-1 stores could
  not ground. The node-claims loop guard is per namespace.
- **Budgets**: introspect 1800 s (walk 40%, screens 40%, shared end
  1710 s), walk steps 4M, carried seeds 16000.
- **The unresolved review file lists only what needs human attention**:
  a state whose attribute set has a grounded, renderable sibling is
  excluded (counted as `resolved_by_grounded_twin`); the rest link to
  playthrough captures of their tag (`playthrough_linked`) and carry
  dims, cause, evidence and sites.
- **Screen sites dedupe with a grounding marker** (snapshot size vs the
  seeded start store): the screen fingerprint covers only the screen's
  rendering variables, which are often identical between a fresh and a
  grounded snapshot, so the grounded store was hidden from the screen
  resolver.
- **UNKNOWN values are never carried**: carried seeds strip
  clear-the-CG leftovers so the replay chain's own assignments ground
  the variable.

The CLI defaults are the validated pipeline: `--mode both`, `--clean`,
`--gui-filter all`, `--playthrough` on, and `--introspect-timeout`
tracking `DEFAULT_TIMEOUT_S` (1800 s) so the derived budgets cannot
drift from the module constants. With them, the walk completes inside
its budgets and the coverage-truncation warning is gone.

Validation: default run rendered 7,376 states across 417 composites
with 0 render errors; 113 of 145 unresolved records gained grounded
renderable twins (excluded from the review file); parity 18/18;
164 tests; ruff and mypy clean. The review file carries the 32 genuine
remainders plus the two screen-evaluation errors for human review or
override.

## 32. Phase 24 — the game-art-gap detector (v11.6)

A rendered state can hold a dimension value whose art the screen has, yet
render none of it: `amXS1V1` with `head=1, eyes=3` draws no eye layer
(there is no `h1eyes3.png`; the pool scene leaves `eyes=3` in the store
and `amSex1Replay` resets `head` but not `eyes`). Resolved states are not
reviewed, so the class was invisible. Hook v11.6 closes it:

- **`_ce_collect_art_guards`**: walks the screen AST with a condition
  stack and maps every `add`/`image` to its enclosing `if`/`showif`
  guards. `_ce_guard_atoms` parses each condition into
  `==`/`!=`/truthy/falsy atoms with Python's `ast`; complex conditions
  (or, `>=`, calls) make art under them unattributable, `else` branches
  carry only ambient conditions, and a guard under an unattributable
  outer guard stays unattributable. `flag == True/False` normalizes to a
  truthy/falsy atom: a boolean comparison is a mode switch, not a value.
  The guard list lands on the screen record as `art_guards`.
- **`_art_gap_findings`** (merge): a state is a gap when it holds a value
  some guard draws art for (rendered in another observed state of the
  screen) while the state's OWN components contain no art from any guard
  carrying that value atom. Render-grounded suppression (not store-level
  "satisfied guard" logic) keeps untracked-leftover states quiet, and
  truthy/falsy-only blockers never flag. Aggregated rows land in the
  review file's `art_gaps` section (schema 2).
- **Walk budget** raised to 0.50 of `--introspect-timeout`: a loaded
  machine pushed the walk to 811 s and the old 0.40 cap (720 s) truncated
  it; the screens keep their share via the shared deadline.

Validation: default run rendered 7,376 states across 417 composites with
0 render errors and no truncation warning; parity 18/18; 167 tests; ruff
and mypy clean. The detector reports 51 findings across 81 states —
game-art decisions for human review (`unresolved_review.json`).

## 33. Phase 25 — part_of recovery and honest skip reasons (v11.7)

The verified audit: `part_of` suppression never checked whether a parent
actually renders the part (parents only render OBSERVED variable
combinations), so 67 parts had no pixels anywhere, and the generator
collapsed five skip decisions into one "no visible layers" message.

- **merge.py `plan_composites`**: `part_of` only sets
  `renderable: false` when the part has NO planned states of its own;
  otherwise the part ships standalone (the registry references the tag -
  runtime substitution needs the file). Zero-state composites are marked
  `screen_eval_failed` (exception line from the shard) or
  `all_states_unresolved` instead of falling into one bucket.
- **generator.py `_skip_reason`**: five distinct reasons - gui-emptied,
  screen-eval-failed, all-states-unresolved, part-of, genuine
  no-visible-layers.
- **Review file**: new `part_of_skipped` section (composite + parents);
  `skipped_no_visible_layers` collects only genuine no-layers composites.

Validation: default run rendered 7,457 states across 518 composites
(+101/+81) with 0 render errors and no truncation warning; 44 previously
lost parts rendered + 3 dedupe aliases; 20 haXS2 parts reference assets
the game never shipped (Cor-only art), reported honestly as
missing_component_states (47 -> 67); 15 genuine no-layers, 1 part_of skip
(teXS1Eyes); parity 18/18; 172 tests; ruff and mypy clean.

## 34. Phase 26 — the audit's P0 correctness gates (v11.7)

The verified audit's sequence — correctness first, instrument second,
optimize third — starts here. Landed:

- **Playthrough schema**: `_st` initializes every key any access reads
  (`tag_counts`, `tries`, `stall_ticks`, `last_new_fp_at`); the
  schema-completeness test greps no strings — it extracts the literal by
  brace counting and asserts accessed ⊆ initialized. The engine-backed
  smoke test (`RUN_ENGINE_SMOKE=1`) runs the real capture and fails
  without states. `--playthrough-strict` fails the run when a requested
  capture does not complete; capture errors land in summary.json.
- **No registry-default fabrication**: `plan_states` returns
  non-renderable unresolved/empty records when worker states existed and
  nothing survived; `plan_composites` marks the composite
  `all_states_unresolved`; the generator's skip record keeps the real
  states (dims + provenance) instead of a synthetic `__base`.
- **Unified coverage contract**: the final meta derives `partial` from an
  enumerated `coverage` block (walk budgets, carried caps, state-budget
  truncations; rejection counts recorded as informational); the host
  rejects shards with `fatal` records or only the partial bootstrap;
  summary.json publishes the block and `coverage_partial`.
- **Say installs path state** before `_ce_record_say` — the shared
  container's merge base is this path's shows, not the previously
  processed path's.
- **Parity hardening + negative controls**: exact dims, silhouette
  fraction <= 0.5%, coverage >= 1%, deterministic matching, eight
  synthetic corruption fixtures that must FAIL.
- **compare_shards**: ordered-stack semantic diff between two report
  directories (the judge for every future optimization).

Validation: playthrough 34 states / 0 errors / 54 s (was 0 / 10 / 113 s);
teBlowjobReplay's fabricated render removed; `partial: true` honest
(carried caps; walk budgets not exceeded); Say fix reshaped the character
space (+1089/-1481, `you` -314 net, usages unchanged); 7,098 states
across 519 composites, 0 render errors; 150 unresolved (49 attention +
101 twins); parity 16/18 — the two failures are the bgLake right-strip
placement discrepancy the old gate was blind to (scheduled); 185 tests +
1 gated smoke; ruff and mypy clean.

## 35. Phase 27 — self-benchmarking walk and safe optimizations (v11.8)

- **Instrumentation**: `walk_guard_eval_s`, `walk_state_fp_s`,
  `walk_carried_seed_s`, `walk_max_trail_len`, `walk_max_queue_len`,
  `walk_queue_released`, `peak_rss_mb` in the final meta; opt-in
  cProfile (`RENPY_EXPORT_PROFILE=1`) next to the shard.
- **Safe optimizations**: 14-entry trails, processed-queue prefix release
  (262k cadence), condition+persistent projection in `_ce_walk_cond`,
  duplicate If-evaluation reuse.
- **New structural test**: called `_ce_*` helpers must be defined (the
  compile test cannot catch NameErrors).

Validation: two runs at introspect ~376 s with `walk_steps` identical
(3,321,342) and a +/-220-state cap-eviction noise floor (usages +0/-0);
the counters fingerprint the Phase 4 targets (`state_fp` 106 s, carried
seeding 98 s, guard eval 41 s, peak RSS 12 GB); 190 tests + 1 gated
smoke; ruff and mypy clean.

## 36. Phase 28 — carried-seed restructure + the Zobrist fingerprint (v11.9)

- **`_seen_proj` removed** (grounding-blind per-pass dedupe that blocked
  grounded twins); pair keys claimed only when enqueued. Unresolved
  150 -> 94 (43 attention + 51 grounded twins).
- **Discovery indexed**: sites by label (census-watermark rebuild),
  projection cached per (target, assignments, census), guard vetoes
  cached by (guard, site values) with the knowledge rule preserved
  (`_ce_guard_veto`).
- **Walk-driver exceptions mark the shard partial** (coverage contract).
- **MEASURED OUT**: normalized-store dedupe (per-candidate canonical key
  cost more than the saved twin walks); budget tuning (the fingerprint
  cost grew super-linearly with budget: 781 -> 1012 -> 2088 s).
- **The Zobrist rolling fingerprint**: the state's 6th field is a 128-bit
  XOR digest of per-item blake2b keys; mutations compose O(delta) from
  the parent digest (`_ce_apply_assignments` returns the changed vars;
  the Say/Show/Hide sites diff their components). cProfile replaced by a
  `sys._current_frames` sampler (Ren'Py's Python has no `_lsprof`).

Validation: `walk_state_fp_s` 2088 -> 50 s (41x); the walk completed its
queue (no truncation) for the first time since the grounded-twin fixes;
peak RSS 25.5 -> 10.7 GB; +1708/-2139 states from the seed-composition
change (unresolved 150 -> 94; usages +108/-51); the carried caps remain
the explicit limit (partial: true). 193 tests + 1 gated smoke; ruff and
mypy clean.

## 37. Phase 29 — content-keyed caches + playthrough capture reduction (v12.0)

- **Introspection cache**: `_introspect_cache_key` (hook version,
  enumerate_unobserved, introspect timeout, engine identity, runtime
  gamedir census minus volatile dirs) -> `composite-cache/introspect/`.
  Hit = copy into place + skip the engine; the cached meta travels
  (budget/cap limits stay explicit). Store gate = phase integrity
  (`_shard_phase_integrity`: no fatal, no walk-driver crash, image defs
  present) - NOT coverage; cap-limited explorations cache with their
  limits stated. `--clean` does not touch the cache; a different timeout
  is a different key and re-runs.
- **Render cache**: `_render_cache_key` (ordered placements, layer file
  identities, profile, cache version) -> `composite-cache/render/`. Hit =
  the state's output is the cached file (no render); miss = render then
  hardlink (copy on link failure). Survives `--clean`.
- **Playthrough**: the ambient throttle precedes the displayable
  flattening; the tick callback snapshots once (the stalled/no-click
  tails no longer re-snapshot the same tick).

Validation: a warm run measured **20.2 s end-to-end** (introspect 0.30 s
cache hit, 6,191 render-cache hits) vs ~2,500 s cold; the cached limits
stay explicit (the meta travels); the phase-integrity gate rejects stale
shards. 196 tests + 1 gated smoke; ruff and mypy clean.

## 38. Phase 30 — the bgLake investigation + render-cache copy-through (v12.1)

- **bgLake root-caused**: the probe's `render_to_file` bounds its
  surface by the window; a 3840x2160 layeredimage on a 1920x1080 screen
  clips at x=2731. The composite is faithful (1:1 vs the source art).
  The parity gate reports PROBE-CLIPPED as a named status.
- **Render cache copy-through**: cache hits populate the state's NORMAL
  output path (hardlink/copy + parent mkdir) - output_dir fully
  populated for directory-scanning consumers.
- **The parity probe renders two-pass** (virtual size discovered from
  the PNG header) - the content remains window-clipped (a Ren'Py
  render_to_file limitation, documented).

Validation: 196 tests + 1 gated smoke; ruff and mypy clean; parity 16
passed, 0 failed, 2 probe-clipped (named); output_dir fully populated.

## 39. Phase 31 — the carried seeding deferred past phase 2 (v12.2)

- The carried seeding (formerly phase 1.5) runs entirely AFTER the
  start-store walk: the grounding marker is meaningful throughout, the
  grounded site snapshots (start-store paths through the scenes) carry
  the scenes' own assignments, and the fresh mid-scene snapshots no
  longer seed. The fallback moved after the grounded passes. A
  structural gate: no `_ce_seed_carried()` CALL before the start-store
  enqueue.

Validation: ghXS1 19 states all `ghXS1Body=1` (the reported thin state
gone); 3.38M steps, 89.2k sites, no truncation; `walk_state_fp_s` 56 s
(the Zobrist digest); peak RSS 9.2 GB; rendered 6,727/519; unresolved
94; 196 tests + 1 gated smoke; ruff and mypy clean.
