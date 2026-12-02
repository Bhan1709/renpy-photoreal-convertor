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
  (longest-first); per-image state budget (600, env-tunable) with explicit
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
