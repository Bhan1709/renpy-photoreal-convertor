# Composite Analysis Report (CampMourningWood 0.25.0.1)

Lives in the repo (survives `--clean`, which wipes `composites/reports/`).

Game:  0.25.0.1 | Ren'Py Ren'Py 8.3.2.24090902 | screen 1920x1080
AST: 88101 nodes, 2002 labels, 2258 `default` statements | hook v10.8-grounded-paths
Latest verification: §18 (5,769 rendered states, 0 errors, parity 18/18).

## 1. Image Architecture

Registry: **469 image defs** — conditionswitch: 2, displayable: 86, layeredimage: 252, simple: 129

**Key finding:** character sprites are *variable-driven* layered images — clothing is
selected by `if amberArmL == 3:` conditions inside `layeredimage` definitions (evaluated
against store variables at render time); only faces use attribute groups. Outfit changes
are sequences of variable assignments in the script. All 24,645 dialogue nodes are
`TranslateSay` (translation toolchain, subclasses `Say`).

## 2. Script Usage

Statement sites: **hide** 2721, **say** 24604, **scene** 2048, **show** 6039

**1863 grounded states** across 252 sprites
(593 with script-grounded variable overrides) — every state traceable to a show/scene
site on a real execution path with the variable values assigned along that path.

## 3. Anomaly Diagnosis (why chimeras happened)

| Anomaly | Root cause | Fix |
|---|---|---|
| Chimera sprites (outfit pieces from different sets) | Layered images are **variable-driven**; the hook walked the script in **file order**, merging assignments from mutually exclusive menu/if branches and labels executed in a different order at runtime into cumulative states no playthrough can produce | **Path-sensitive CFG walk (hook v9)**: iterative worklist over (node, state, call-return-stack); Menu/If fork per branch with NO phantom fall-through (`else` is a literal-True entry; `menu.next` only reachable via choice bodies); Jump/Call/Return modeled; per-(node, state) visited caps + step/time budgets |
| Dead-art values (bra=100, top=999, vest=True) | Linear-walk dataflow carried sentinel flag assignments into every later site | Overrides only forced for values (a) assigned along the path, (b) a condition candidate, (c) plausible art indices; game-start values seeded only from `default` statements |
| Missing dialogue coverage | All 24,645 say nodes are `TranslateSay` (subclasses `Say`) | Match both classes |
| `if` conditions inside layeredimage invisible to registry scan | `if <cond>:` compiles to `Condition`/`ConditionGroup` layers; ConditionSwitch built on the fly | Registry pre-pass scans these layer objects directly; multi-var conditions (`a == 1 and b == 2`) fully extracted |
| haXS2* assembly images non-renderable | resolver returned zero components | Engine branch evaluation resolves them (55 images, some used as scenes) |
| Partial stacks | dropped by gate | emitted with `coverage: partial` + `missing_groups` (P0.7) |

## 4. Phase 4/5 — Runtime Parity (engine render vs pyvips composite)

Method: 14 representative sprites rendered through the ENGINE's own pipeline
(`renpy.render_to_file(..., resize=True)`) at game-start values, compared
against pyvips composites with the noise-floor metric in
`src/converter/composite/validation/parity_check.py`.

Result after the resolver overhaul: **14/14 PASS**.

| metric | result |
|---|---|
| canvas size | identical (14/14) |
| interior alpha RMS | **1.00** (exact — same layers, same order, same placement) |
| interior RGB parity | within WebP-Q75 encode floor + ~-1.2/channel blend rounding |
| edge differences | engine-side smoothscale downscale blur (excluded from the gate) |

Gate formula: `interior-parity <= interior-floor(Q) + 3.5` and
`interior-alpha-rms < 6`. Calibration basis documented in the checker.

## 5. Phase 5/6 — Plan implementation results

| metric | pre-plan | post-plan |
|---|---|---|
| rendered states | 1,649 | **2,001** (0 errors) |
| you states | 65 | **390** (all 366 observed attr sets) |
| composites rendered | 415 | **451** (55 haXS2* fixed) |
| states with missing components | 23 | **8** (deterministic ambiguous-path pick) |
| truncated combinations | silent | **0** (explicit budgets) |
| unobserved enumeration | — | opt-in `--enumerate-unobserved` (off by default) |
| WebP profile | Q90 | **Q75/effort-0** default, `--quality/--effort` overrides |

### Speed (bench-gated)

Bench (1 worker): decode ~1-2s/sprite (P1.1 `.v` dropped — decode is not the
bottleneck); compositing+encode ~0.7-0.9s/state; critical path was `you`
(390 states x ~0.7s = 270s on one worker). Fix: chunking (P1.3, ~24-state
work items, lazy per-chunk decode) + prepped-layer cache (P1.4):

| render stage | before | after |
|---|---|---|
| render wall (8 workers, 2,001 states) | 369 s | **221 s (1.67x)** |
| total pipeline | 507 s | **363 s** |

### Deferred (with rationale)

- Screen-widget-tree discovery (P0.9 third item): needs a live interaction;
  registry + playthrough already cover the haXS2* assembly images that
  motivated it.
- Shared-prefix compositing (P1.6): chunking met the speed gate.

## 6. Round 2 — remaining chimeras + manifest provenance

### Chimera root cause (veronicaTop states)

The reported `ve__v_veronicaTop_2/3` states (uniform + lingerie) came from
THREE stacked defects, all fixed:

1. **Alias assignments ignored.** The outfit system propagates equip
   templates through `$ veronicaVest = veronicaDefaultVest` (label
   `veronicaResetDefault`, called after scenes). The walk only matched
   literal assignments, so the live variable kept its stale value.
   Fixed: aliases propagate through the path's variable map, falling back
   to the source variable's game-start `default` when the source is
   unassigned on the path.
2. **"Hiding" values filtered out.** The override candidates were filtered
   against condition literals — `veronicaVest = False` / `veronicaBot = 0`
   never appear as `==` literals, so undressed values were dropped and the
   default outfit re-rendered under a forced top. Removed: the path
   snapshot IS the ground truth; sentinel garbage is impossible because
   only path-assigned values are candidates.
3. **Synthetic `_call_*` return-point labels walked as entry points.**
   Ren'Py's `call x from y` creates a `Label` node right after the call;
   the orphan pass entered labels mid-flow with an EMPTY variable state,
   fabricating partial states (e.g. `veronicaTop` changed without the
   undress literals that precede it). Fixed: `_call*` labels are excluded
   from the walk's label map.

Additionally the walk was restructured into **two phases** — phase 1 gives
every label a fresh-state walk (breadth guarantee; hot subroutines like
`label dia` previously starved later labels via per-node claim caps), and
phase 2 propagates cross-label state from `start` with the remaining
budget. Claim caps are now PER (node, call-context) — a per-node cap let
the first callers of `undressVeronica` (~26 call sites) consume every slot
and silently reject later contexts. The call-context key collapses to
(immediate return site, depth) so call-chain permutations cannot explode
the budget.

### Manifest provenance (cross-verify / downstream substitution)

- `composites.json` records now carry **`defined_at`** — the .rpy source
  location of the defining `layeredimage`/`image` statement (e.g.
  `characters.rpy:4100` for `ve`).
- **`usage_index.json`** (new): site -> composites shown there
  (7,857 show/scene sites), the downstream substitution index.
- Per-state **`produced_by`**: the exact show/scene site (file, line,
  label, cumulative attrs) that produced each state.
- `usages` was already present per composite (200 sites for `ve`); the
  220 records with empty usages are sub-images never shown directly
  (e.g. haXS2* parts).

### Validation

Parity gate re-run after the resolver changes: **14/14 PASS** (interior
alpha RMS exactly 1.00). Both reported chimeras no longer render; the
`veronicaTop=2` state now resolves to the correct undressed+swimwear
combination from its emTest provenance.

## 7. Round 3 — placement fidelity, ownership, screen composites

Three output defects were reported against the round-2 output. Each had a
distinct root cause in the capture pipeline; all three are fixed and
verified against the engine's own renderer.

### 7.1 `amB` landed in `shared/` (ownership)

`character` was only assigned on an **exact** `image_tag` match. Only 20 of
the game's 469 tags match a `Character` exactly, so `amB`, `emB`, `haXS2*`,
`veB`, `you*` … all fell through to `shared/`.

`merge.resolve_character_owner()` now resolves the owner in four steps,
most specific first:

1. **exact `image_tag`** (`am` -> Amber),
2. **asset-folder alias** — a path segment naming the character outside the
   background tree (`chars/amber/…`, `xxx/hazel/…`, `chars/player*` -> You).
   The winner must own a **strict majority** of the components, so mixed
   composites (e.g. `ma`, which borrows mouth/eyes from three characters)
   stay in `shared/` instead of being filed under whichever name sorts
   first,
3. **leading camel-case token** of the tag (`amberIdle1` -> Amber),
4. **prefix with an upper/digit boundary** (`amB` -> `am`, `youGhost` ->
   You). The boundary requirement avoids false hits (`sc` + lowercase).

Result: `Amber/amB__ab1_am1_ae3.webp` (was `shared/`), `Hazel/haXS2*`,
`Emma/emB`, `Veronica/veB`, `You/you*`, `Scarlet/scXS1*`, … Backgrounds
(`bg*`) stay in `shared/` by design.

### 7.2 Overlaid images were placed at (0,0) (placement)

`bgs/lake/guard.png xpos 1500 ypos 1000` rendered in the top-left corner.
Root cause: in `_ce_flatten`, the **`children` branch returned before the
`child` branch**, and a `Transform` is a `Container` — so it always has
`children` and always took the early return. The only place that applied
`_ce_transform_props()` was the `child` branch, so every layer position
was dropped.

The fix mirrors the engine's placement algorithm
(`renpy.display.displayable.place`):

```
x = compute_raw(xpos, available_w) + xoffset - compute_raw(xanchor, child_w)
y = compute_raw(ypos, available_h) + yoffset - compute_raw(yanchor, child_h)
```

- float `xpos`/`ypos` resolve against the **screen** size
  (`renpy.config.screen_width/height`), int values are pixels;
- the **anchor** is scaled by the CHILD's size, which is only known after
  decoding — so `xanchor`/`yanchor` are carried through
  (`models.ComponentRef` -> `merge.to_component_ref` ->
  `generator._build_sprite_task` -> `renderer._apply_anchor`) and applied
  after decode;
- `xalign`/`yalign` are **not** re-read as anchors: `TransformState` folds
  `xalign v` into `xpos=xanchor=v` at set time, so reading the `xalign`
  property just re-returns `xpos` (a `xpos 1500` layer was reporting
  "anchor 1500" before this was fixed).

Engine-verified: the parity gate now renders background composites through
`renpy.render_to_file` and compares them with the pyvips output —
`bgLake` (3840x2160), `bgLake__v_defBarrLake_s_Lake_s`, `bgHome` and
`bgDesk` (anchor cases) all PASS with the same 1.00 interior alpha RMS as
the character sprites.

### 7.3 Screen parts were exported as standalone sprites

`haXS2Arms` has **0 usages** and 1 base state: it is never `show`n, it is
`add`ed inside `screen haXS2Blow:` together with the background, body,
head, eyes, brows, mouth and shackles. The screen — not the part — is the
composite.

New capture stage (hook v10):

- `show screen` / `call screen` compile to `UserStatement`s whose parse
  dict carries `(name, arguments, predict, transition_expr)`. The walk now
  records those sites **with the path's variable snapshot** (the ground
  truth the screen's `if` branches evaluate against) and emits a
  `show_screen` usage per site.
- Each shown screen is evaluated through the engine's own screen pipeline
  (`renpy.ui.detached()` + `renpy.ui.default_fixed()` +
  `screen.function(**scope)`, with `renpy.ui.screen` bound to a stand-in
  `ScreenDisplayable`), then flattened to components. Draw order is the
  screen's tree order (the zorder is reindexed sequentially, because a
  nested layered image's local zorders would otherwise interleave).
- **173 screens** are captured, **163 states**. The screen phase costs
  **~1.9 s** (was ~120 s before the per-screen variable scoping and the
  per-(screen, variable-combo) evaluation cache).
- Screens whose sites the walk never reached (deep menu branches outside
  the walk budget: `q1cg3`, `q1cg5Cor`, `tutPopup7`) fall back to the
  **static site index** and are evaluated under the game's default store
  values, flagged `site_kind: "static-default"` and
  `coverage: "default-resolved"`. No screen is missing from the output.
- A screen's image parts that are **never shown directly** are marked
  `metadata.part_of: [<screen>]` and `metadata.renderable: false` — they
  are not rendered as standalone sprites any more. `haXS2Arms.webp` is
  gone; `Hazel/haXS2Blow.webp` is the bigger scene composite.

Screen composites also carry provenance: `usages` (the `show_screen`
sites), `defined_at` (the `screen` statement's source location) and
per-state `produced_by`.

### Validation (round 3)

- Full pipeline: **2,114 states / 601 composites**, 0 errors, 102 skipped
  (introspect 160 s, merge 1.5 s, render 247 s, manifests 0.5 s).
- Parity gate: **18/18 PASS** (14 sprites + 4 background/scene cases),
  interior alpha RMS 1.00 on every case, engine and composite sizes
  identical.
- Ownership: `shared/amB__*.webp` 0, `Amber/amB__*.webp` present.
- Parts: `shared/haXS2Arms.webp` and `Hazel/haXS2Arms.webp` absent,
  `Hazel/haXS2Blow.webp` present.

## 8. Round 4 — path normalization, grounded Cor branches, dedupe

Three defects reported against the round-3 output, plus a truthful-baseline
re-run.

### 8.1 Double-slash asset paths dropped the main layer

`bgMessBroken`/`bgPoolBroken` are declared in the game's own script with
**double slashes**: `"bgs/mess/broken//bgMessMorning.jpg"`. `os.path` and
`Path` tolerate them, but `resolve_component_path`'s index and suffix
matchers are exact-string, so the MAIN layer resolved to `None`, was
silently dropped, and the background rendered as overlays only.

Fix: one line in `resolve_component_path` —
`norm = re.sub(r"/+", "/", …)` — before the direct/index/suffix matching.
Both backgrounds now render their main layer (`missing_components` empty)
and all 70+ previously-missing double-slash references resolve.

### 8.2 Bare-truthiness conditions were untracked (haXS2Cor)

The haXS2 blow parts switch on `if haXS2Cor:` — a BARE truthiness
condition with no comparison operator. The condition-variable regex only
matched `var (<op>) literal`, so:

- `haXS2Cor` was never in the tracked set → no site snapshot ever held it
  → every haXS2 part (and the `haXS2Blow` screen composite) rendered the
  default **False** branch, while the game only ever sets
  `haXS2Cor = True` (quests.rpy 4308/4414/4417/4519, eventReplays 4974)
  before those scenes — and for brow2-5, mouth3-4, eyes4 and the whole
  `head2/` set the non-Cor files don't even exist in the archive.

Fixes:

- `_ce_cond_vars_all` now captures every identifier a condition reads
  (bare truthiness, `not x`, membership), with string literals stripped
  first (`"{s}Lake{/s}"` must not yield identifiers) and function calls /
  attribute roots excluded.
- Bare-condition variables are registered in the layered-image `dims` map
  so the per-site grounded value (the snapshot) is FORCED, instead of the
  store default.
- The screen evaluation's round-2 extension adds the condition variables
  of the images a screen `add`s — so `haXS2Blow` now evaluates under the
  site's `haXS2Cor=True` and renders the Cor branch.

Result: `haXS2Blow` has BOTH script-reached states —
`__v_haXS2Cor_True` (bodyCor/arms1Cor/headCor …, the corruption scenes)
and `__v_haXS2Cor_False` (the de-corruption ending at quests.rpy:4934).
The genuinely-missing non-Cor assets (brow2-5, mouth3-4, eyes4, head2/*)
are reported as missing components — the game itself could not render
those branches either.

### 8.3 Duplicate-content outputs

Two-stage dedupe:

1. **Placement fingerprint (before writing).** States with the same
   placements over the same resolved layer files render byte-identical
   output; the duplicate's placements are blanked (renderer no-ops) and
   the manifest points at the first written file with
   `state.duplicate_of`. The fingerprint carries the layer PATHS, not the
   per-task layer indices — indices collide across sprites (layer 0 of
   `dndXS8` is not layer 0 of `haXS2Blow`), which initially merged
   unrelated composites.
2. **Byte sweep (after rendering).** States whose placements DIFFER can
   still render identical pixels (a layer fully occluded by another).
   SHA-1 over the written outputs; the later file of each identical group
   is deleted and every manifest reference is repointed. Paths are
   canonicalized to forward slashes — task paths carry the OS separator,
   manifest records don't, and the first sweep silently repointed nothing.

Result: 2231 rendered states -> 25 placement duplicates + 243 byte
duplicates = **268 shared files, 0 duplicate files left on disk**, 0
rendered states with a missing output file, and every deduped state keeps
its own manifest entry (`output_path` -> shared file, `duplicate_of` ->
the state it shares).

### Baseline (round 4)

- Full pipeline: **2,231 states / 602 composites**, 0 errors, 101
  skipped, 268 deduped; introspect 177 s, render 268 s, total 540 s.
- Parity gate: **18/18 PASS**.
- `bgMessBroken`/`bgPoolBroken`: main layer present, no missing
  components.
- `haXS2Blow`: Cor + non-Cor states, both script-grounded.
- Remaining missing components (~70 states) are assets the game itself
  does not ship (bgs/gui variants, the haXS2 non-Cor set) — reported, not
  silently dropped.

## 9. Round 5 — screen-part discovery behind unexecuted branches

`Amber/amXS1Makeup.webp` rendered as a standalone sprite: the lipstick
overlays on a transparent canvas. Like `haXS2Arms` it is a screen part —
`add "amXS1Makeup"` inside `screen amXS1V1:` behind
`if makeupPotionActive:` — but the round-3 capture missed it because
`uses_images` only recorded what the state evaluations RESOLVED, and the
makeup branch never executed (`makeupPotionActive` defaults to False).

Fix (hook v10.2): a **static scan of the screen's SL AST** collects every
quoted image-name literal — `SLDisplayable.positional` (`add "x"`),
keyword values (`idle "gui/nav/8.png"`), recursing through `children` and
`SLIf.entries` — unioned into `uses_images` (with
`uses_images_static` keeping the scan-only additions for provenance).

Two engine gotchas surfaced:

- **`list` is not `list`.** `renpy.minstore` rebinds
  `list = RevertableList` in game code, so the hook's
  `isinstance(positional, list)` was False for the parser's plain lists —
  the scan silently collected nothing. The check uses the saved builtins
  (`_CE_LIST = builtins.list`, already the hook's pattern).
- The scan's raw output includes keysyms (`K_ESCAPE`), event names
  (`mouseup_2`) and `SetVariable` targets; it is filtered against the
  image registry, leaving only real image references (181 static-only
  additions across 173 screens — e.g. the full `haXS2*` part inventory of
  `haXS2Blow`, the `dndXS*` ATL animations).

Result: **109 composites** are now classified as screen members
(`part_of` + `renderable: false`) instead of standalone sprites —
`amXS1Makeup`, `arXS1`'s camera/battery overlays, the `dndXS*` animation
frames, the rest of the `haXS2*` set. The ground-truth baseline moves to
2,156 rendered states across 507 composites (95 fewer composites are no
longer duplicated as standalone parts), parity 18/18 PASS.

Note: the makeup VARIANT of `amXS1V1` is not enumerated —
`makeupPotionActive = True` is set in a different label's menu branch
(`werewolfXS1`), and phase-1 fresh-state walks ground only the label-local
path (the P0.8 unobserved enumeration stays off by user decision). The
static scan documents the part; the composite state remains
script-grounded.

## 10. Round 6 — the silent fallback (runtime pipeline was never running)

A full `--clean --mode both` run produced 3,400+ files in the old static
parser's format and took 30+ minutes. Diagnosis, verified against the
code and the process tree:

- **The parent timeout killed the runtime worker.** `DEFAULT_TIMEOUT_S`
  was 180 s while the hook's own budgets summed to ~860 s (walk 260 +
  state resolution 480 + screens 120). The round-5 action grounding made
  introspection slower (206.7 s measured in isolation) — just over the
  parent timeout, so every full run silently fell back.
- **The fallback was silent and destructive**: `run()` warned and called
  `_run_static(clean=True)`, whose second `_clean_outputs()` wiped
  `reports/shards/introspect.ndjson` and the worker log — destroying the
  evidence of the timeout. The static path has no render pool, hence the
  single process and ~1.8 files/s.

Fixes:

1. **`--introspect-timeout`** (CLI, both modes; default 1200 s).
2. **Budgets derived, not independent**: `run_introspection` now seeds the
   hook's `RENPY_EXPORT_TIME_BUDGET` (74%), `RENPY_EXPORT_WALK_SECONDS`
   (30%) and `RENPY_EXPORT_SCREEN_BUDGET` (40%) from the parent timeout —
   **assigned**, not `setdefault`, so a stale environment variable cannot
   push the worker past the parent timeout. The two sides cannot drift
   apart again.
3. **Loud, opt-in fallback**: a runtime failure now errors out (exit 1)
   with the worker-log tail; the static pipeline only runs with
   `--allow-static-fallback`, and then with `clean=False` so the partial
   shard survives, and the static summary records `runtime_fallback`.
4. **Partial-shard salvage**: a timed-out worker that wrote a meta record
   and image defs has its shard MERGED (summary:
   `introspect_timed_out: true`), instead of discarding the minutes
   already spent.
5. Render-pool efficiency: chunks are sized so a big sprite fills the pool
   once (adaptive `max(24, ceil(states / workers))` instead of fixed 24 —
   a 390-state sprite re-decoded its layers ~17x), only the chunk's slice
   is pickled per submit, and layer decode uses
   `access="sequential"` + `copy_memory` (random-access overhead bought
   nothing on a one-shot copy).

## 11. Round 7 — chimeras in the user's spot-check (8 flagged composites)

A spot-check of rendered outputs found eight wrong composites. Diagnosis,
each verified against the shard and the game source:

| flag | composite | root cause |
|---|---|---|
| 1 | `dndPartyAttack_amber__cond0…` | ConditionSwitch branch of an **animated** `image` (`pause`/`repeat`) — both frames flattened as layers and stacked |
| 6 | `riverWiggleFX` | same: 2-frame ATL animation blended into one image |
| 2, 3 | `ghXS2__v_ghXS1Eyes_2_…` | stack **incomplete** — `ghXS1Body` was in neither the site snapshot nor the action pool, so it fell back to the store default 0 and the body vanished |
| 4 | `giXS1__v_…` | same, plus `photoUIActive` grounded by screen **amPinup1** |
| 5 | `q1cg3__v_…Brow_0_…` | script-faithful after all: `quests.rpy:6493-6496` zeroes exactly those four dims and leaves `q1cg3Torso` — the fragment is the game's own partial reset |
| 7 | `veXS6__v_…BG_2_…Eyes_1` | one click sets `BG=2, Mouth=0, Brow=0, Eyes=0` ATOMICALLY; per-variable decomposition cross-producted it into `BG 2` + `Eyes 1` — an unreachable state |
| 8 | `you__v_youCostume_6_youHair_1001` | two different wardrobe buttons cross-producted; `youCostume` 6/7 have **no** layeredimage branch (they set `youTop` instead) |

Two systemic defects, both fixed:

1. **Animation frames are alternatives in time, not layers in space.**
   `_ce_flatten` now detects a `Repeat` in an ATL block and keeps only the
   first frame (`_ce_atl_is_animation` / `_ce_atl_first_frame`). This
   applies everywhere — ConditionSwitch branches previously stacked every
   frame because `merge.plan_states` only collapsed frames for
   `kind == "displayable"`.
2. **A widget click is one atomic transition, not a per-variable value
   pool.** `_ce_action_transitions[screen] = [({var: value, …}, action)]`
   replaces the global per-variable `_ce_action_vars` pool as the state
   source. Screen states are now `site ground truth + ONE click of THIS
   screen` — never a cross-product of independent variables, never seeded
   from another screen's buttons (ghXS1's pose buttons rendered inside
   ghXS2; amPinup1's `photoUIActive` leaked into giXS1). An action that
   Jumps folds the target label's leading assignments into the transition
   (`$ youCostume = 6` + `Jump("equipOutfitPresidente")` → `youTop = 6;
   youHair = 1`), so the transition is what the click observably produces.

Consequences (measured):

- `youCostume=6 & youHair=1001` states: 283 costume/hair combos → **0
  chimeras**. `veXS6` `BG2-with-eyes`: **0**.
- `ghXS2`: every state carries `ghXS1Body=1, ghXS1Brow=1` — the body is
  back in every variant, and all `grounded_by` entries now name screen
  `ghXS2`.
- Zero-state screens 109 → 8. The intermediate run that produced 109 was
  a **screen-time-budget overrun** (136.6 s > 120 s): registering the
  screen's actions again on every state evaluation grew the transition
  pool quadratically. Transitions are now signature-deduped per screen and
  the phase runs in 108.9 s.
- A screen whose compiled function raises now reports
  `screen-eval:<name>` in the shard instead of silently yielding nothing.

## 12. Round 8 — audit of the full state/accounting surface

A second audit classified 13 findings; every one was verified against the
code before fixing. Verdicts and dispositions:

**P0 — real, fixed**

1. **`you` lost 4,459 grounded states to the 600-state cap, silently**
   (`site_states_in 5131, planned 682`, `time_budget_exceeded false`).
   The budget now deducts only NEW stacks (duplicates returned before the
   check — the old order counted them and truncated early), the default
   cap is 10000, and a truncated run prints
   `Coverage INCOMPLETE: N grounded states were truncated …` with the worst
   tags plus `coverage_truncated_total` in `summary.json`.
2. **Say-with-attributes was never walked.** `y ye4 "…"` resolves to a
   Character with `image="you"` and selects a variant exactly like
   `show you ye4`; ignoring it froze the cumulative attribute container
   across ~24k dialogue nodes. `_ce_record_say` now resolves the speaker's
   `image_tag`, applies the attribute mutation, and grounds a site — the
   same treatment a `show` gets.
3. **`map_usages` dropped `say`**, so the substitution index had none of
   the ~1.2k dialogue sites. `say` is now a mapped statement.
4. **Both dedupe fingerprints omitted visual transforms.** `fp_of` hashed
   only `(source, x, y, zorder)` — two states differing by alpha, zoom,
   flip, crop or anchor collapsed before emission. `merge._fingerprint`
   missed `xanchor`/`yanchor`. Both keys are now complete, and `zoom_y`
   exists end to end (model → merge → renderer `resize(hscale, vscale)`).
5. **Plan-time dedupe recorded no alias** — `seen_fp[fp] = suffix` was
   written and never read. Pixel-identical drops now land in
   `duplicate_state_aliases` on the kept state.
6. **Alpha on a 3-band layer raised** `unable to call linear` —
   `_ensure_rgba_vips` is applied before the multiply.
7. **Crop placements crashed**: the crop list sat in `_prep_placement`'s
   cache key (unhashable). It is a tuple now.
8. **Partial-shard salvage was structurally dead**: `meta` was written
   last, and the host only salvages a shard it can point at. A bootstrap
   meta record is written first; the final record supersedes it.
9. **`--quality`/`--effort` never reached pool workers** (a Windows spawn
   child re-imports renderer, so the parent's module attribute was
   invisible). The profile is now read from the environment per call and
   published by the parent — verified by the module-state guard test.
10. **Non-renderable components vanished silently** (Solid/Text/Frame or
    an unresolvable reference). They are now recorded per state as
    `skipped_components` in the manifest.

**P1 — real, fixed or bounded**

11. **Canvas clipping**: the canvas was `max(x + width)` with no minimum,
    so a negative-offset part was clipped by `composite2`. The stack is
    shifted into non-negative space before compositing.
12. **Rotate / matrixcolor / AlphaMask** remain unmodelled — but they now
    surface through the `skipped_components` accounting instead of
    disappearing. Documented limitation.
13. **`add_state` over-counted** duplicates as planned; screen caps
    (`64`/`8`) were not folded into `coverage_by_tag.truncated`; a stale
    `RENPY_EXPORT_TIME_BUDGET` could re-override the derived budgets; the
    byte sweep read whole files into memory. All four fixed.

**Verified NOT bugs**

- `q1cg3` fragments, `riverHotspots`, `sideroomIsabella`,
  `monsterTargetSmallCleansed`: the composites are condition-gated and the
  walk's snapshot at those sites does not hold the gating values
  (`q1Stage 57..59`, `bgHotspot*`, `campSlutLvl`). The sites ARE found and
  recorded; the empty default state is faithful. This is fresh-state-walk
  coverage, now visible in the accounting rather than silent.
- The 47 missing-asset states match files absent from the archives
  (`bgs/*`, `chars/war/combat/*`, `gui/nav/*`) — reported per state, not
  mixed into generic errors.

## 13. Round 9 — the click had no button: guard-checked clicks + mid-scene states

### 13.1 The user's three spot-checks

| Composite | Symptom | Ground truth |
|---|---|---|
| `ghXS2__v_…_ghXS1Head_5` | headless slave, a floating eye where the face should be | `ghXS2` draws `head1..head4` only; the value 5 comes from the **ghXS1** screen's own photo-UI button (`elif ghXS1Head == 4: SetVariable("ghXS1Head", 5)`), which is not on screen during `ghXS2` |
| `giXS1__v_…_giXS1Frame2_2_giXS1Frame3_2` | comic inset panels over the zoomed-out scene | the pose button sets `giXS1Frame2 = 2` together with `giXS1Frame3`; it lives under `if photoUIActive:`, which is **False** in the `emGibblySex` scene — the click could not happen there |
| `amXS1V1__v_…_amXS1_eyes_3` | no eyes at all | the eyes button's branch is `if amXS1_head == 2:`; the click was applied to a **head 1** site, and the screen draws no eyes for head 1 + eyes 3 |

All three are the same defect: **a click transition recorded only the
assignments and dropped the conditions under which the button exists and
the branch it selects.** The pipeline therefore applied buttons that were
not on screen, and applied the wrong branch of a button to a state in which
that branch is invisible.

### 13.2 The fix — guards travel with the transition

- The static screen scan now carries the chain of enclosing conditions
  (the SL2 AST's `entries` conditions) into the transition it records. The
  `else` branch's guard is the negation of the preceding conditions,
  because `SLIf.execute` takes the FIRST matching entry.
- At every site, a transition is applied only if its guards hold.
- A failing guard is still satisfiable when the player can **click their
  way into it**: the on-screen click pool (this screen plus the screens
  co-visible with it, filtered by their own guards) is searched for a
  transition that sets the guard's variable, and that click's assignments
  become the state's required pre-click values (restricted to the
  variables the composite renders). This is what keeps the sex-UI potion
  variant alive — the potion button only exists at `sexUIActive == 2`,
  which the player reaches by clicking the UI's own arrow button — and it
  is what turns amber's `eyes → 3` click into the **complete** variant:
  the body button (`amXS1_head → 2`) is the prior click, so the state
  renders head 2 + eyes 3, which is a pair the screen can draw.
- A guard the pipeline cannot judge is not treated as a veto:
  - every variable of the guard grounded at the site → the game proves the
    button is not there → veto;
  - a variable the target composite renders → the pipeline knows how it
    renders and the state contradicts it → veto;
  - an inventory threshold (`potionWhoreMakeup >= 1`) → the player's
    holdings depend on the playthrough, not on the program point →
    ignored.

### 13.3 Mid-scene states — a screen's rendering changes while it is on screen

The `show screen` statement's snapshot only captures the **first frame**
of a scene. The `ghXS2` scene then switches heads, eyes, brows, the penis
overlay and the cum overlay over ~80 lines of dialogue — every later frame
was missing from the export, which is why the scene's variants existed
only through (leaked) button clicks.

The walk now tracks the **on-screen screen stack** (`show screen` adds,
`hide screen` removes) and records the state of every on-screen screen
after every script mutation. The mid-scene frames are grounded in the
script, exactly like the show-site frame — no click, no guess.

Two rules keep the capture faithful:

- **One record per statement.** A Ren'Py `$` statement is atomic — the game
  never renders the values *between* two assignments of the same statement,
  so recording them invented states.
- **`call screen X` does not join the stack.** A called screen is removed
  when the call returns; leaving it on the stack leaked its state into the
  statements that follow, which is the same class of defect the guard model
  was written to remove.

The `ghSlaveReplay` label (`eventReplays.rpy:6339`) is the proof case: it
sets `ghXS1Head` to 1, 2, 4 and 3 over the scene — **never 5**. The
headless `ghXS2` composite was therefore never a state of that scene, and
the mid-scene capture produces the real frames instead.

### 13.4 The capture must be keyed on what the screen DRAWS

The first implementation fingerprinted the **whole path state** at every
mutation. That is wrong twice over: it counted mutations of variables the
screen does not read as new screen states, and it made the screen phase
re-evaluate every guard for every duplicate site. The site count went from
**3.2k → 36.5k**, the phase ran out of its time budget mid-run, and every
screen after that point was emitted with **zero states** (`ghXS2`, `giXS1`,
`veXS6` all came back empty).

The fingerprint is now the screen's **rendering state**: its own
non-constant variable names plus the condition variables of the images it
draws (a screen part like `haXS2Arms` switches on `haXS2Cor`, and the part
belongs to the screen under the `<Screen><Part>` convention). The screen
phase resolves the same set, so the walk's fingerprint and the phase's
state composition cannot disagree — if they did, two states differing in a
variable the screen renders could be merged and one would be lost.

The phase additionally resolves each site **once**: the same base state,
the same guard values and the same call arguments always yield the same
composition and the same click set, so the sites differ only in provenance
(which the usage records keep).

Two silent failures were found and fixed while validating this:

- **The statement name is a tuple, not a string.** `node.parsed` is
  `('show', 'screen')` / `('hide', 'screen')`, so comparing it to
  `"show screen"` never matched: the on-screen stack stayed empty and the
  mid-scene capture silently did nothing at all (while the show-site
  capture — which only compares the screen's NAME — kept working, so the
  feature looked alive).
- **The fingerprint covered the whole path state.** See above: 3.2k → 36.5k
  sites, the phase ran out of budget, and every screen after the cut-off
  was emitted with **zero states** (`ghXS2`, `giXS1`, `veXS6` all came back
  empty). The truncation was visible only in the per-screen
  `screen_state_budget.sites_in` counter, not as an error.

### 13.5 The per-screen state cap was dropping real states

The screen phase kept at most **64 states per screen**. With the mid-scene
capture the screens legitimately became stateful — `giXS1` alone has ~200
distinct renderings — so **14 screens hit the cap** and the states beyond
it were silently dropped (the truncation was visible only as a count).

The cap is now **1024** (`RENPY_EXPORT_SCREEN_STATE_CAP`; it was 256
until round 20, when the faithful album carries pushed the photo-UI
screens past it — `arXS2` 86 -> 278, `scXS1` 96 -> 535; a 512-cap run
still truncated `scXS1`), the screens that reach it are named in the run
summary (`screens_state_capped`), and a run that hits it prints a loud
warning. The cap stays as a bound on the render work; the global per-image
state budget (`RENPY_EXPORT_STATE_BUDGET`) bounds the total.

### 13.6 Budget rebalance (the screen phase was silently truncating)

With the guards, the screen phase grew: the click pool was rebuilt and
re-tested per transition per site. The phase's share of the run timeout
(0.15) was already saturated, so the phase ran out of budget before the
last third of the screens — and every screen after that point was emitted
with **zero states**.

- The pool is now built **per screen** and its applicability resolved
  **once per site**; guard evaluations are cached per site.
- The phase budgets are rebalanced: walk 0.30, screens 0.40, introspect
  total 0.74 of `--introspect-timeout` (the sum stays inside the parent
  subprocess timeout, whose default is now **1200s**).
- A screen that is skipped by the budget must not be emitted as an empty
  composite: the truncation is reported per screen in
  `screen_state_budget.sites_in` and the run prints the loud coverage
  warning.



## 14. Round 11 — the persistent guard was never judged: headless photo previews

### 14.1 The user's spot-check

| Composite | Symptom | Ground truth |
|---|---|---|
| `ghXS2__v_…` (6 states) | headless slave — the screen draws only the unconditional `samEyes1.png`, a floating eye | `ghXS1Head` is absent from the state, so the screen draws no head at all; every real scene path assigns `ghXS1Head` (`camp.rpy:2299-2304`, `ghSlaveReplay`, `quests.rpy:13291`) |

The 6 states did not come from a scene. They come from the **photo album**:
`photoAlbum`'s button `SetVariable("journalPhoto", 11.40), Jump("journalPhotoView")`
(`script.rpy:20737`) is guarded by `if persistent.phGloryHole4:` (`script.rpy:20732`),
and `journalPhotoView` re-shows the glory-hole screen **without assigning any
`ghXS1*` variable** (`script.rpy:11973-11976`) — the photo preview shows
whatever the scene left behind. On a walked path that never played the scene,
those variables sit at their defaults (`ghXS1Head = 0`), and the screen draws
nothing for them: a headless stack no playthrough shows.

### 14.2 The root cause — a persistent guard could never be evaluated

`_ce_cond_vars_all()` — the condition-variable extractor — skips the
namespace root `persistent` (it is in `_CE_COND_SKIP`) and skips every name
that follows a dot. For `persistent.phGloryHole4` it therefore returned **no
variables at all**, so the guard's evaluation environment was empty, `eval`
raised `NameError`, and `_ce_guard_eval` returned `None`.

`_ce_guards_resolve` treats `None` as *cannot judge* and **passes** the
guard. Every persistent-gated button in the game — the whole photo album,
the journal outfit shop — was clickable on every path, which is how the
headless previews entered the corpus.

The probe (a stripped-down run of the same scan against the live runtime)
confirmed both halves: the transition IS registered with its guard chain
(`guards=('photoAlbumPage == 8', 'persistent.phGalleryHazel1')`) and
`persistent.phGloryHole4` is `0` in the live store, i.e. the guard is
perfectly judgeable — the extractor just never put the variable in scope.

### 14.3 The fix — judge the guard, then model the progress gate

Three changes, all in the hook (now `v10.6-persistent-guards`):

1. **The guard is judgeable.** `_ce_guard_env` binds a `persistent` view into
   the evaluation environment: the path's own persistent value first, then
   the **declared** `default persistent.X = ...` value, then the live
   object's. It is never the live object itself — `renpy.persistent.update()`
   runs *before* the init phase, so that object may carry a real save's
   progress, which would open gates a fresh game has not opened. The
   same fallback chain covers plain store variables through the
   pre-scanned Default nodes (`_default_vals`), because the live store
   does not yet hold the game's defaults while the walk runs.
2. **A pure-persistent gate is a progress gate.** When such a guard *fails*
   (fresh game ⇒ gate closed) but the game assigns that persistent somewhere,
   the resolver treats it like the inventory thresholds it already ignores:
   the pipeline cannot know whether the player has unlocked it on this path.
   Without this, the strict fresh-game model would also delete the REAL
   routes (the replay gallery returns to the album via `endReplay`, and the
   journal outfit buttons are persistent-gated).
3. **Progress-gated states must be scene-grounded.** A gate click re-shows a
   screen whose variables are leftovers from the scene that opened it. The
   pipeline knows which variables the script *always* initializes: those
   **every non-gated state of the same image** grounds (the intersection of
   the grounded variable sets). A gated state missing one of them came from a
   path that never played the scene — it is dropped
   (`_ce_progress_gate_filter`), counted per image in
   `progress_gated_dropped`.

Measured against the round-10 shard (`intro31`): of **548** gallery-preview
states, **509** relied on a default-guessed variable and **399** were missing
a variable the script provably always initializes — including all 6 headless
`ghXS2` states. The filter keeps the 149 gated states whose path grounded
every always-initialized variable (the replay-gallery route, where the scene
really did run first).

### 14.4 The walk is time-bound, not step-bound

`intro30` (round 10) stopped at exactly 800,000 walk steps with ~90k
statements still enqueued, and the cut-off moved per-screen coverage
(`giXS2` 183→155 states, `you` 1213→1262). Re-measured with a 2,000,000-step
cap (`intro31`): the walk then runs out of **time**, not steps — 1.55M steps,
108,782 sites in the 360s the parent timeout allots it, i.e. **1.9× the
sites** the 400k cap reached. The default step budget is therefore raised
above what the wall clock can consume, so the clock governs the walk
(`walk_time_budget_exceeded` reports it) and per-screen coverage no longer
depends on an arbitrary step count.

### 14.5 Verification after the fix

The guard fix alone did **not** remove the previews — the `intro32` shard
still had 547 of them and `progress_gated_dropped` stayed 0. Inspecting the
states showed why: **none of them is click-grounded** (`grounded_by` is
null, the only override is the path value `photoUIActive`). They are not
produced by the photo-album buttons at all — the walk walks into
`journalPhotoView` by itself. That is §15. (A second lesson from the same
run: referencing the walk-scope `_default_vals` from the hook-level
`_ce_guard_env` raised `NameError` and silently emptied seven images' state
lists — the environment is now best-effort by contract and the plain-store
defaults live in a hook-level dict the pre-scan only mutates.)

## 15. Round 12 — the walk took every branch of every `if`

### 15.1 How the walk reaches an unreachable branch

`label journalPhotoView:` sits in the file right after the camp-reinforcement
labels. The last statement of `reinforceLake` is `call interactUI`; the
interact-UI screen's actions jump away (they never `Return`), but if one
ever did, Ren'Py would fall through into `journalPhotoView` — and the game
itself would show the photo view. More importantly, the walk's handler for
`If` statements enqueued **every** branch unconditionally:

```python
elif cls == "If":
    for entry in (getattr(node, "entries", None) or []):
        ...
        if block and block[0] is not None:
            succ.append((block[0], st, rstack, trail))   # every branch
```

So `if journalPhoto == 11.40:` (`script.rpy:11973`) was walked on **every**
path through `journalPhotoView` — even though no script statement ever
assigns `journalPhoto` (only the photo-album *click* does; its declared
default is `0`). The branch body ran with `journalPhoto` unassigned, the
`show screen ghXS2` inside it became a site, and the site's state — no
`ghXS1*` variable configured, `photoUIActive = True` from the label's own
`$` statement — is the headless photo preview.

This is the same defect class the guard model fixed for *clicks*: a
transition (here, a branch) applied to a state in which the game cannot
take it. The walk had no condition model at all.

### 15.2 The fix — judge the branch against the path

`_ce_walk_cond(cond, vm)` judges a script condition the same way the guard
resolver judges a click guard:

- the path's own value first, then the **declared `default`** — which IS the
  value of a variable the path never assigned, so
  `journalPhoto == 11.40` with `journalPhoto` at its default `0` is
  *provably false* and the branch is skipped. (The live store cannot be the
  source here: the hook runs at init 999, BEFORE the game's `default`
  statements are applied, so the guard environment reads the pre-scanned
  Default nodes instead — the first run with this fix left the conditions
  unjudgeable and all 548 previews survived.)
- a variable the walk could not resolve (`x = f()` → `_CE_UNKNOWN`) makes
  the condition **unjudgeable** → the branch is still walked (dropping it
  could lose the only route to a real state);
- the parser's `else` entry (condition `True`) is walked only when the
  *negation* of the preceding conditions holds — the same rule the screen
  guard scan uses for `else`.

Menu choices are deliberately left condition-blind: a locked choice's
condition is usually an inventory threshold (`itemWood >= 5`), which is
player progress, not a program property — the same class the guard resolver
already refuses to judge.

### 15.3 The loop the walk cannot complete — and how the branch comes back

Judging the branches exposed a second-order problem. Amber's "unstuck from
the junk pile" scene sits behind `elif amberSocial == 3:` (`social.rpy:768`)
inside `label cgJump`, and it holds only on the visit **after** a social
event set `amberSocial = 3` (`social.rpy:756`) — a day-loop the walk's
per-node state cap merges away. Judging the branch skipped the scene
entirely, and with it six of the seven `amXS1V1` eyes-3 variants the user
asked for.

The fix keeps the reachability model and restores the scene:
`_ce_branch_assumptions(cond, vm)` — when a branch is provably false on the
path but its condition is a conjunction of `var == <literal>` terms whose
literals **the game itself assigns somewhere**, the branch is walked under
those values as path assumptions. `amberSocial = 3` is script-produced, so
the scene returns; `journalPhoto == 11.40` is set only by a photo-album
click, so the gallery previews stay unreachable — the walk models the
script's own control flow, not the player's clicks. An assumed entry never
suppresses the chain's fall-through: it is a different playthrough, not
this one.

### 15.4 What this changes

Measured on the `intro38` shard (hook `v10.6-persistent-guards`, all three
fixes in):

| Metric | Round 10 (`intro31`) | Round 12 (`intro38`) |
|---|---|---|
| walk steps | 1,555,043 (time-truncated) | 331,708 (**no truncation**) |
| walk sites | 108,782 | 42,051 |
| walk wall clock | 360.8 s (budget exhausted) | 110.0 s (budget 360 s) |
| usage records | 32,048 | 25,395 |
| renderable states | 7,374 | 6,856 |
| gallery-preview states | 548 (509 guess-based) | **23** (all fully grounded) |
| headless `ghXS2` states | 6 | **0** |
| `amXS1V1` eyes-3 variants | 7 (5 headless-adjacent) | 6, all `head=2` |
| unresolved states | 1 | 2 — both `renpy.random` dims |

The −518 renderable states are the phantom-branch content: states whose
branch the game could not have taken on the walked path (the 525 preview
states plus their siblings). The walk gets **3.3× more exploration per
second** now that 94% of its steps no longer chase unreachable branches, and
it finishes inside its wall-clock budget instead of being truncated — so the
round-10 coverage loss from the 800k-step cap is gone as well.

The 23 surviving preview states are the pinup/wall-photo screens whose
single state carries no guessed variable (`amPinup1-3`, `jaPaPinup1-2`,
`laPinup2`, …) — reached through the replay gallery with every variable the
screen renders grounded on the path.

Two states remain honestly unrenderable, both because a `renpy.random`
value can never be grounded (`combatScreen`/`randEncounter`,
`miningMinigame`/`miningChanceOfGold`): they are recorded with
`coverage: "unresolved"` and never rendered, per the standing no-guess rule.

## 16. Round 12 verification (`full39`)

Full pipeline (`--clean --mode both`, hook `v10.6-persistent-guards`),
exit 0:

| Check | Result |
|---|---|
| render errors | **0** (shard errors: the 3 known benign screen-evals) |
| states rendered | 6,912 across 506 composites (176 skipped, 1,118 deduped, 1,093 byte-duplicates swept) |
| `engine` / `walk_truncated` / `coverage_truncated_total` | `runtime` / `False` / **0** |
| `screens_state_capped` / `screens_budget_exceeded` | `[]` / `[]` |
| parity gate | **18/18 PASS** (alpha_rms 1.00) |
| headless `ghXS2` composite | absent — 23 variants, all `ghXS1Head` 1/2/3/4 with `ghXS1Body_1` |
| `giXS1` inset-panel chimera (`EmmaOutfit_1` + `Frame3`) | absent — the Frame2/3 variants that exist are `EmmaOutfit_0`, where the panels do not draw |
| `amXS1V1` eyes-3 composites | present under `Amber/`, every one `amXS1_head_2` (6 states) |
| timings | introspect 474 s + merge 3 s + render 493 s = **1,282 s** total (budget 1,200 s introspect) |

The introspection reproduced `intro38` exactly (642 image defs, 25,395
usages, 3 benign errors) — the run is deterministic.

Every `if` whose condition the path can prove false stops being explored.
The `journalPhotoView` label alone has ~50 `if journalPhoto == X:` branches
per path — all phantom. The walkthrough's state space shrinks accordingly,
which also frees walk budget for the branches that matter. Verification:
§16.


## 17. Round 13 — performance (1,282 s → 772 s)

An external audit proposed five optimisations; each was measured before
landing, and one was rejected on evidence.

| Change | Audit claim | Measured | Verdict |
|---|---|---|---|
| Memoize `resolve_component_path` | 280–400 s | **310 s → 16 s** (the pre-render gap; 60.2 s → 0.5 s for 994 states) | landed — the audit was right, and more precise than it knew: 99.7% of `_build_sprite_task` is path resolution (5.11 ms/call measured in the real mix) |
| `--workers` 8 → 16 | 80–180 s | benchmark: 8 workers 131 ms/state, 12 → 102, 16 → 97 (memory-bandwidth capped) | landed as the default — −57 s on the full corpus (the big sprite's chunked tail scales worse than the subset) |
| Drop `smart_subsample` | 150–190 s | the flag alone is 3.0× on the ENCODE (65 → 21 ms) but the encode is ~7% of a state's render → **−19 s** | landed — but the audit's savings estimate was ~8× too high and it mis-attributed the cost (`reduction_effort=0` is free) |
| Introspection caches | 40–80 s | screen phase 235.7 → 116.3 s, walk 109.2 → 101.9 s (**−143 s** total) | landed — `cond_vars` cache, per-label-set click pool + applicability cache |
| Memoize `resolve_state` | (part of the above) | −20 s, and it **silently dropped 2 real `tes` states** | REVERTED — `resolve_state` is not pure: DynamicDisplayable layers evaluate through the engine, whose update functions carry side effects, so the same (attributes, combo) can legitimately resolve differently |
| Unresolved-state shadowing fix | correctness | +9 recorded unresolved rows (bgCabins1, tile1-7/tileEnd) | landed — an unresolved state no longer claims the fingerprint a resolved twin needs |
| Surface `unresolved_states` in the summary | correctness | 11 across 11 tags now visible | landed |
| `_prep_placement` cache key | correctness | no change this game (0 components carry alpha/zoom/crop) | landed — `zoom_y` added; `alpha=None` (opaque) no longer collides with `alpha=0.0` (invisible) |

Rejected audit claim: "two layers with the same source at different zorders
can collapse into one fingerprint" — `zorder` is inside each per-component
tuple in both `fp_of` and `_fingerprint`, and sorting tuples keeps it
significant; only exact-duplicate placements collapse, which is the intended
dedupe.

Result (`full42`, `--clean --mode both`): **771.8 s total** (introspect
315.3 + merge 3.1 + render 435.8 + manifests 1.4 + pre-render 16.2), 0 render
errors, 6,912 states across 506 composites, parity **18/18 PASS** (the
encoder change obligates a re-run), truncation zero, `unresolved_states_total`
visible in the summary. Two states remain honestly unrenderable
(`combatScreen`/`randEncounter`, `miningMinigame`/`miningChanceOfGold` —
`renpy.random` dims).

One pre-existing observation worth recording: the walk's SITE count jitters
by ~0.1% between identical runs (42,061 / 42,027 / 42,104 across three runs
of the same hook, identical 331,708 steps) — a site's recorded provenance
order can flip, but the emitted state compositions are unaffected (verified
by multiset comparison). Root cause not chased; noted for the next audit.

## 18. Round 15 — label boundaries, nested parts, and default-grounding

The 15-output review exposed four distinct defects. The first diagnosis of
the `tod=5` phantom (`call screen` lacking a `Return()` action) was wrong:
the recorded trail proved the walk crossed a **label boundary**
(`cabins.rpyc:2657` → the `Label` at 2659 → 2660). Fixes in hook v10.8:

- **Labels do not fall through.** Reaching a `Label` through `node.next`
  ends the previous label's block. The walk now returns to the caller (or
  ends the path) instead of entering the next label with the old store.
  Return-site labels from `call x from _call_*` are unwrapped by
  `_ce_resume_site` — treating those as boundaries initially ended every
  called label's continuation and was caught by the full-run comparison.
  `bgCabins1__v_tod_5.webp` is gone; the other 14 `bgCabins1` states remain.
- **`default` is not a script-produced branch value.** Defaults were removed
  from `_ce_assigned_values`: they are initial values, not evidence that a
  later path can independently enter an earlier stage's branch. The
  `introStage == 0` replay with a polluted store no longer occurs.
- **Default-valued dimensions are checked only on positive evidence of a
  partial stack.** If a site's selected value has no active condition in its
  whole condition family, and every other dimension in the missing branch is
  ungrounded, a concrete non-default value observed elsewhere makes that
  default a guess. The state is recorded `unresolved` with
  `assumption_evidence`, not rendered. Grounded alternatives, unknown
  values, and conditions suppressed by another *grounded* dimension do not
  trigger the rule. Both remaining eyeless `bgIntroModel1` states are now
  unresolved; the correctly paired Head=2 variants render.
- **Nested registry images are collected statically from every layer**, not
  only layers selected by a grounded state. `homeFurniture` and
  `fireFliesTransform` are now `part_of` `bgHome`/`bgLakeView`, with
  `renderable: false`; their parents retain `nested_images` provenance.
  Images that are also shown directly remain standalone.
- **Quoted literal usages attach.** `show expression "bgSideroomXmas"` is
  unwrapped by `map_usages`; that composite now has its real show/hide sites
  instead of `usages: 0`.
- The expected no-op clear-run probe no longer writes `consumeprobe-skip`
  error records. Only the three known benign `screen-eval` errors remain.

Full run (`--clean --mode both --gui-filter assets`, hook v10.8):

| Check | Result |
|---|---|
| rendered states | **5,769 across 427 composites**; 276 skipped, 0 render errors |
| shard | 642 image defs, 25,496 usages, **3 benign errors** |
| GUI filter | 89 composites / 101 states retained in the manifest as filtered |
| unresolved | 92 recorded, never rendered, with dimensions/provenance |
| parity gate | **18/18 PASS** (alpha_rms 1.00) |
| timings | introspect 58.3 s + render 106.8 s; **169.1 s total** |
| flagged GUI group | `homeLakeFX`, `riverFish1`, `cabins3Squirrel`, `bgRiverRocky`, `riverWiggleFX`, `showerLeaf2`, `cabins3SquirrelTree`, `rainFX` all `gameplay`, all with real show sites |

## 19. Round 16 — click-carried replay states (hook v10.8+)

Two `ghXS1` outputs were reported wrong (a floating demon cock with no body;
a panel variant missing the body layer). The composite component lists were
faithful to the walk — the defect was in the walk's **entry store**.

`ghSamReplay` (and 232 other labels in this game) is reachable ONLY through a
screen button. The walk seeded those labels with a fresh store. But the
replay label never resets `ghXS1Body` — the engine relies on the value the
originating scene set (`ghXS1Body = 1` at 8 sites, never reset to 0). The
fresh seed rendered the replay WITHOUT the body.

Fix: click-only labels are seeded with the store of the screen's show-site —
what the click actually carries — instead of a fresh default store.

Implementation details that mattered (each measured, not guessed):

- Jump/Call **actions** store the label in `.label`; the AST nodes use
  `.target`. Reading `.target` collected nothing.
- The click's own assignments (`SetVariable("journalPhoto", 5.80)`) must
  travel with the jump — collected AFTER `_ce_action_group` fills `acc`,
  and WITHOUT a tracked-vars filter (`journalPhoto` is read only by the
  never-shown `journalPhotoZoom` screen, so it is not tracked).
- The replay chain is transitive (`interactUI → photoAlbum →
  journalPhotoView → ghXS1 → ghSamReplay`), so carried seeding iterates to a
  fixed point: a jumping screen may itself live inside a click-only label,
  whose sites only appear after that label's carried seeds are walked.
- Each (screen, target, click-assignment-set) is a distinct seed; a
  (screen, target) dedupe let the first of ~110 photo buttons win.
- A carried path keeps its own claim namespace for its whole life. The
  shared 4-slot per-node cap evicted all but the first four seeds at the very
  next statement.
- Click-only labels with no predecessor show-sites keep the fresh-seed
  fallback (counted in `walk_carried_fallback_labels`).

Full run (`--clean --mode both --gui-filter assets`):

| Check | Result |
|---|---|
| rendered states | **6,690 across 427 composites**; 0 render errors |
| shard | 642 image defs, 26,636 usages, **3 benign errors** |
| carried seeding | 233 click-only labels; 3,083 carried seeds; 58 fallback labels |
| walk | 626,276 steps; no step/time budget exceeded |
| unresolved | 86 recorded, never rendered |
| parity gate | **18/18 PASS** (alpha_rms 1.00) |
| timings | introspect 222.7 s + render 194.5 s; **427.3 s total** |
| flagged `ghXS1` states | both now carry `ghXS1Body_1` + `sam/body.png`, produced at `eventReplays.rpy:6276/6289` |

## 20. Round 17 — carried store diversity (hook v10.9+)

Three more `ghXS1` outputs were reported wrong (a body with no face, a body
alone, a body with a head but no eyes). All three came from the photo album —
`journalPhotoView` — and they were the same class of defect as round 16, one
level up: **the store the album click carries.**

`journalPhotoView` sets only `ghXS1Body = 1` before `show screen ghXS1`.
The head, brow, eyes and cock come from the store the player had when they
clicked the photo — the leftovers of the Sam scene that unlocked it. The walk
seeded the album's show sites with two snapshots, both effectively empty, so
the photo viewer resolved all of its states from store defaults: a body
without a face. And the same substitution produced fragments on every other
photo-album screen (`ghXS2` drew a hand and eyes with no body, `jaPaPinup2`
drew only its background).

### Measured, not guessed

Instrumenting the site recorder showed the album screen with **447 candidate
show sites holding 446 distinct stores** — every replay label in this game
ends at `call screen photoAlbum`, so the album's sites carry each replay's
leftovers, and three of them held a complete `ghXS1*` set. The site list was
deduplicated by the screen's RENDERING variables, which kept 2 of those 446
stores (the empty main-menu gallery one among them). The fix:

- **`screen_carry_sites`** — the same sites, deduplicated by the FULL store,
  used only by the carried seeding. The screen phase keeps its cheap
  rendering-variable dedupe, because it does not care which store a click
  would carry.
- **Branch-specific projection.** A jumping screen can hold hundreds of
  distinct stores, and most are irrelevant to ONE click: a photo-5.8 click
  matters only through the variables the `journalPhoto == 5.80` branch reads.
  Those are known once the target has been walked — the sites it recorded
  whose snapshot matches the click's own assignments (value match, not just
  key match; a key match alone covered the whole album, 579 variables, and
  spent the cap on arbitrary stores). Each candidate store is reduced to that
  projection and deduplicated, so one store per DISTINCT relevant binding is
  seeded.
- **Coverage before diversity.** Phase A seeds every pair once; phase B seeds
  the informative store variants, cap-limited. Without that ordering the
  global seed budget ran out at 195 of 233 click-only labels.
- **The seed is the candidate's FULL store.** The projection only selects it.
  Reducing the store to the projection dropped variables the branch reads but
  the projection had not yet learned about (`ghXS1Body` on the first pass) and
  rendered the replay without its body.
- **The carried tag includes the projection.** A pair's seeds otherwise share
  one claim namespace, and the 4-slot per-node cap evicted every store after
  the first four at the label's first statement.

### Default-guessed fragments become unresolved

A dim the path never assigned keeps the store default. That default
FABRICATES a partial stack when every sibling site of the screen grounds the
dim to a value that renders its layer: the game's own sites never show the
screen with the layer suppressed, so the store cannot hold the default at a
site the game reaches through play. `_ce_resolve_screen_states` now marks
such a dim unresolved (recorded, never rendered) — the six `ghXS1` photo
fragments and the equivalent fragments on the other album screens.

Full run (`--clean --mode both --gui-filter assets`):

| Check | Result |
|---|---|
| rendered states | **7,216 across 429 composites**; 0 render errors |
| shard | 642 image defs, 27,013 usages, **3 benign errors** |
| carried seeding | 222 click-only labels; 3,261 carried seeds; 11 fallback labels |
| walk | 1,061,702 steps; no step/time budget exceeded |
| unresolved | 148 recorded, never rendered (was 86) |
| parity gate | **18/18 PASS** (alpha_rms 1.00) |
| timings | introspect 308.0 s + render 213.2 s; **532.3 s total** |
| flagged states | the three body/face-less album outputs are gone; the album renders 19 complete `ghXS1` states (body + brow + head + eyes [+ cock/panel]) |

## 21. Round 18 — GUI policy hardening (review-driven)

An external review of the GUI filter's policy layer found the component
strip defeating the gameplay guard. Verified against the shard, the numbers
were slightly worse than reported:

| Review claim | Measured |
|---|---|
| 12 screens fully emptied by stripping | **14** (also `edgeScroll`, `dndPartyIdle`) |
| 28 emptied states | **33** |
| 20 composites stripped | **19**, 133 components |
| 4 gameplay→mixed flips from `uses_images` | exactly those 4 (`combatScreen`, `interactUI`, `miningMinigame`, `nailingMinigame`) |

`journal` is the clearest case: category `gameplay` (Jump + SetVariable),
12 components stripped, `renderable: true`, 4 states each rendering an
empty file. The guard classified correctly; stripping then neutralized it.

Fixes, each verified on the shard:

- **Stripping never empties a state.** A state that would lose every
  component is dropped and counted (`gui_states_emptied`); a composite left
  without any state becomes a non-renderable record carrying the stripping
  reason (`gui_emptied`), so the 12 fully-GUI screens are now named
  decisions instead of empty files — and they no longer inflate
  "Renderable composites" (429 → 417).
- **`rec.states` is rebound.** The strip previously reassigned a local, so
  the record kept rendering the emptied states; the per-tag summary and the
  render tasks now see the post-strip list, and `component_count` is
  refreshed (the fingerprint stays the state's identity — it keys playthrough
  dedupe).
- **`uses_images` are resolved through the registry.** They are image NAMES,
  never paths, so feeding them to the classifier could never match a GUI
  root; it only inflated `total_assets` (interactUI 2 → 32) and broke the
  all-GUI test. Resolving them makes the reference computable: three of the
  four flips revert to `gameplay`, `interactUI` is legitimately `mixed` on
  real evidence (54 resolved paths). Names that resolve to nothing are
  recorded as `static_references` and never feed the ratio.
- **`_STANDARD_GUI_RE` tightened** to Ren'Py's actual variant convention
  (numeric or `_screen`). The permissive `_\w+` classified `save_room`,
  `load_game`, `help_custom` and friends as canonical screens — none exist
  in this title, so the fix is portability, not a behavior change here.
- **`action_classes` re-snapshotted after widget evaluation.** Two screens
  (`bgDesk`, `monsterTarget10`) had grounded actions in their states and an
  empty snapshot, so the classifier saw no evidence protecting them.
- **Reporting:** the strip and the emptied composites are counted in the run
  output; the non-renderable record says why ("every component is a gui/
  asset: stripped by the components half of the gui filter (mode=assets,
  N components)"); the filter mode is stamped into every `gui` verdict.
- **Hygiene:** the mode is normalized once in `plan_composites` (a
  programmatic `ASSETS` used to filter without stripping) and validated in
  `generator.run` before the multi-minute introspection; `all` is documented
  as the alias it is (the module docstring and CLI help still described a
  removed screens-vs-images split); `STANDARD_GUI_SCREENS` is a frozenset;
  `classify_and_filter` uses `dataclasses.replace`.

Full run (`--clean --mode both --gui-filter assets`): 7,216 states across
417 composites, 0 render errors, 90 filtered composites / 116 states,
132 components stripped across 19 composites, 12 composites emptied,
parity **18/18**, 122 tests.

Known remaining gaps, deliberately not taken in this round: `use`d
sub-screen actions are not scanned (no `SLUse` traversal); `RENDER_ACTIONS`
does not cover `SetScreenVariable`/`SetLocalVariable`/`SetDict`/`Function`
(`Function` occurs once in this shard); playthrough states are merged after
the strip, so they keep their gui/ layers; the static fallback classifies
with less evidence (now recorded as `gui_evidence` in its manifest); the
run summary counts composites by list, so the two duplicated names in this
shard (`peXS1`, `q1cg3`) make "across N composites" exceed the distinct
count by two.

## 22. Round 19 — generality, engine floor and robustness (review-driven)

A second external review covered the whole package. Its two S1 findings and
four of its S2 findings were already fixed in rounds 16-18 (it read a
pre-#81 snapshot); this round takes the remaining ones. Two of its claims
were corrected by measurement:

- **The engine floor is Ren'Py 8.x, not 7.6+.** The review's version table
  said "7.6+ (Py3)"; renpy.org: *"Ren'Py 7.6 is a feature release that
  retains support for Python 2.7"*. Python 3 arrived with 8.0, so the
  Python-3 hook means NO 7.x engine can run the pipeline — stricter than
  the review stated. `require_python3_runtime` now fails fast with that
  explanation (`runtime_version` < 8, or an interpreter path without the
  Ren'Py 8 `lib/py3-` marker), and the package README states the floor.
- **The dedupe is already manifest-visible.** 1,147 states carry
  `duplicate_of`; the review's "record duplicate_of per state instead of
  only rewriting output_path" was already implemented. The output_path
  rewrite contract is now documented at the dedupe site.

Also corrected by measurement: `build_file_index` already filters to image
extensions; the `part_of` cascade from a filtered owner has zero impact
here (the two cascaded parts are themselves pure-GUI `assets`); no
component carries a negative x/y, so content-box canvases always start at
game (0,0); and the two screens the review could have cited for the
`action_classes` snapshot gap (`bgDesk`, `monsterTarget10`) actually got
their actions from a CO-VISIBLE screen's click pool, not from their own
widgets — their own snapshot is correctly empty.

Implemented:

- **Engine floor**: `require_python3_runtime` (version + interpreter
  layout), called by both the introspection and the playthrough runners;
  floor documented in the package README and the module docstrings.
- **Hook compile test**: both 5k-line hook bodies are compiled as Python 3
  in CI (the playthrough body needs its `@@GUI_SCREEN_NAMES@@` placeholder
  substituted first). A syntax error now fails in a second, not after a
  20-minute run.
- **`SLUse` traversal**: `use some_screen` statements descend into the used
  screen's AST with the parent's attribution and a cycle guard. This game's
  used children are all template screens, so no classification changed —
  the fix is for the general case the review described.
- **`RENDER_ACTIONS` extended** to the screen-state actions
  (`SetScreenVariable`, `ToggleScreenVariable`, `SetLocalVariable`,
  `SetDict`, `ToggleField`) and, conservatively, `Function`. `Show`/`Hide`
  stay OUT (navigation, like the menu-closing `Return`). No filter verdict
  changed on this shard (its screens carry none of the added actions).
- **Archive-isolation crash marker**: the isolation writes
  `archives-isolated.json` into the report dir and the next run recovers
  from it before isolating, so a hard-killed run can no longer leave the
  game silently missing its extracted copies.
- **Shared deadline**: the three phase budgets (0.30/0.40/0.74 of the
  introspect timeout — 1.44×, which is how a slow walk starved the screen
  phase) now run until `min(own cap, shared end)`, with the shared end at
  0.95 of the timeout.
- **`used_suffixes` keyed by record**, not name: this shard yields two
  `peXS1` and two `q1cg3` composites, so the name key lost the first
  record's reserved suffixes.
- **`validate_parity`** redirects the engine's saves out of the live game
  tree and takes the workdir from a module-level constant; the parity
  comparison no longer risks the live game's save data.
- **Hygiene**: the dedupe `output_path`/`duplicate_of` contract documented;
  the canvas sizing contract documented (content box, origin at game
  (0,0), validated by the parity gate); `unknown` documented as always
  rendered; `kind` documented as intentionally unread;
  `manifest.write_json` uses a plain import; `config.PROJECT_ROOT` carries
  its src-layout assumption in a comment; the definition index warns when
  it is empty (a game staged without decompile); the playthrough records
  `candidates_truncated` when its 24-action clamp fires.

Full run: 7,216 states across 417 composites, 0 render errors, parity
**18/18**, 129 tests, ruff and mypy clean.

Deliberately not taken: `runtime_probe.py` (a second, engine-uninitialised
bootstrap feeding an opt-in static path — fix-or-delete is a separate
decision), the static pipeline's classification parity (now labelled
`gui_evidence: static`), and a py2 port of the hooks (the floor is 8.x).

## 23. Round 20 — guarded screen actions, scene-entry stores

The user spot-checked four Emma composites and reported them wrong:

- `emXS1V1__v_emXS1Penis_1_emXS1Stage_2_photoUIActive_False.webp`
- `emXS1V1__v_emXS1Penis_1_emXS1Stage_3_photoUIActive_False.webp`
- `emXS1V1__v_emXS1Penis_2_emXS1Stage_2_photoUIActive_False.webp`
- `emXS1V1__v_emXS1Penis_2_emXS1Stage_3_photoUIActive_False.webp`

All four show a penis sprite over Emma's clothed stage (`inPants.png` /
`inPanties.png`). The investigation found two real guard-resolver defects
and a separate replay-entry policy issue: values left over from an earlier
viewing were being treated as independent variants of a fresh replay.

### Ground truth

`screen emXS1V1` (`game/xxx.rpy:166`) draws the stage and penis layers
independently:

```
if emXS1Stage == 1: add inPockets.png     # ... 2 inPants, 3 inPanties,
if emXS1Stage == 4: add naked.png          #     5 onPanties
if emXS1Penis == 1: add penis1.png
elif emXS1Penis == 2: add penis2.png
if photoUIActive:
    imagebutton:                          # the ARM button
        if   emXS1Stage == 1: action SetVariable("emXS1Stage", 2)
        elif emXS1Stage == 2: action SetVariable("emXS1Stage", 3)
        elif emXS1Stage == 3: action SetVariable("emXS1Stage", 4)
        elif emXS1Stage == 4: action SetVariable("emXS1Stage", 5), SetVariable("emXS1Penis", 0)
        else:                   action SetVariable("emXS1Stage", 1)
    if emXS1Stage == 4:                    # the COCK button
        imagebutton:
            if   emXS1Penis == 0: action SetVariable("emXS1Penis", 1)
            elif emXS1Penis == 1: action SetVariable("emXS1Penis", 2)
            else:                   action SetVariable("emXS1Penis", 0)
```

The cock button exists only at stage 4, and the arm button resets the
penis when it leaves stage 4. Those constraints make the old stage-5 /
penis-1 photo-UI state a real chimera. The stage-2/3 states have a
different source: the replay label's carried entry store.

### Defect 1 — the guard-aware static scan was dead

`_ce_scan_screen_actions` walked each screen's AST and collected actions
with their enclosing branch conditions, but required the keyword value to
be a string:

```python
expr = pair[1]
if not isinstance(expr, str):
    continue
```

Ren'Py parses screen-language keyword values into parser AST nodes
(`renpy.ast.PyExpr` for a simple expression), not plain strings. The engine
compiles them with `ccache.ast_eval` and `slast.compile_expr`. The string
test therefore skipped every action and the guard-aware scan registered
nothing.

After the fix, the same screen produces the transitions with their guards:

```
{'emXS1Penis': '1'}  GUARDS: ['photoUIActive', 'emXS1Stage == 4', 'emXS1Penis == 0']
{'emXS1Stage': '5', 'emXS1Penis': '0'}  GUARDS: ['photoUIActive', 'emXS1Stage == 4']
{'photoUIActive': 'False'}  GUARDS: ['photoUIActive']
```

With the scan dead, every click transition came from the evaluated widget
tree, which has no branch context: the tree had already been filtered by
the branch conditions, so the transition was recorded unguarded and could
be applied at every state of the screen.

A second defect hid behind it: `_ce_register_action` inherited static
guards by matching only the variable set and requiring unanimity. Emma's
photo UI has two buttons over the same variables with different values
(arm: stage 2..5, cock: penis 1/2), so no candidate set was unanimous and
no guard was inherited. Inheritance now matches the exact
`(variables, values)` signature first, with the unanimous variable-set
match retained as fallback.

### Defect 2 — a branch-enabling click could leave the branch

When a guard failed, `_ce_guards_resolve` searched the click pool for a
click that could establish the missing value. For the cock button's
`emXS1Penis == 0` guard it accepted the arm button (`emXS1Stage = 5`,
`emXS1Penis = 0`) even though that click leaves the cock button's
`emXS1Stage == 4` branch. The resulting stage-5 / penis-1 state is not
reachable.

`_ce_guard_chain_holds` now evaluates the candidate against ALL guards of
the button being applied. As before, an unjudgeable guard is not treated
as a veto.

### Source 3 — a fresh replay inherited the previous viewing's residue

The four stage-2/3 x penis-1/2 states from `emGropeReplay` were not
click-derived (`grounded_by` was null). They came from the store carried
by the replay button:

1. `emGropeReplay` sets `emXS1Stage = 2` and shows `emXS1V1` at
   `eventReplays.rpy:581-582`; it sets `emXS1Stage = 3` at line 590.
2. It assigns `emXS1Penis` only later, at lines 635/645/650.
3. The label finishes with `emXS1Penis = 1` and jumps to `endReplay`,
   which opens the photo album (line 8356).
4. A later replay click can therefore carry the earlier viewing's penis
   value back into the opening stages.

Ren'Py can retain those ordinary store values in a live session, but that
does not make them independent scene-authored variants for this export.
The user confirmed that these residual states are unwanted. The seed now
drops a carried value when the target label's own script produces that
exact value: the scene establishes it itself, so the earlier viewing must
not add another opening-state variant. The click's own assignments always
win, and values the target never produces (a caller-established body or
outfit, for example) remain carried. The regression test is
`test_carried_seed_drops_scene_owned_residue`.

### Implemented (hook v11.2)

- **Screen-language keyword evaluation**: parser AST nodes are compiled
  the way the engine compiles them (`ccache.ast_eval` ->
  `slast.compile_expr` -> `renpy.python.py_eval_bytecode`), so the static
  scan registers the screen's real guarded transitions.
- **Exact-signature guard inheritance** for evaluated widget actions.
- **Whole-chain guard validation** for branch-enabling clicks.
- **Guard-aware carried seeding**: a carry site is rejected only when the
  site's known values contradict the button's guards. Unknown variables
  and pure-persistent progress gates do not veto.
- **Scene-entry carry stores**: scene-owned residue is removed from a fresh
  replay's seed; caller-established values the scene never produces remain
  carried, and the click's own assignments are never dropped.
- **Per-screen cap measurement**: the album carries moved the
  photo-UI screens past the old 256-state cap (`arXS2` 86 -> 278; `scXS1`
  96 -> 535). The cap is now **1024** by default; any remaining truncation
  is reported loudly.

Full run (`--clean --mode both --gui-filter all`): **7,766 states** across
**417 composites**, 0 render errors, no coverage-truncation warnings,
parity **18/18**, **134 tests**, ruff and mypy clean. The final Emma
composite has exactly
the seven scene-authored states: stages 1-5, plus stage 4 with penis 1
and 2. All four reported stage-2/3 files and the unreachable stage-5 /
penis / photo-UI file are gone.

## 24. Round 21 — defaults-only phantom states (hook v11.3)

The user spot-checked three Samantha composites and reported them wrong:

- `sa__sb3.webp`
- `sa__se0.webp`
- `sa__se3_sm3.webp`

All three render four arm shapes: the two bare-arm layers plus the two
sleeves painted into `hoodieL.png`. The compositor is faithful — every
layer and z-order matches `characters.rpy:7113-7489` — but the STATE is
one no playthrough displays.

### Ground truth

`layeredimage sa` draws the arm layers from store variables:

- `samaArmL/R` 1-11 select bare-arm images; 100 (the reset default)
  selects none — the hoodie's painted sleeves are the arms.
- `hoodieL.png` is a full hoodie with both sleeves; `sleeve3.png` adds
  an extra short sleeve.

The script's own discipline never produces bare arms under the hoodie:
`samaResetDefault` sets `samaArmL/R = 100` with `samaHoodie = True`
(`characters.rpy:7491-7510`), `undressSama` sets `samaHoodie = False`
with arms 1 (`7522-7524`), and the shop scene sets arms to 100
(`quests.rpy:5942-5944`) immediately before the only `show sa se3 sm3`
(`5951`). The DECLARED class defaults, however, are `samaArmL/R = 1`
with `samaHoodie = True` (`7096-7107`) — exactly the invalid
combination.

### Mechanism

The observed-attribute-set pass resolves each attribute set the walk
recorded with the store's declared defaults for every dimension the set
does not mention. `sa se3 sm3` (grounded at arms=100 by the shop site)
also existed as a defaults-resolved twin with bare arms; both were
published. Worse, different attribute sets resolved to the SAME wrong
pixels: `sa__sb3.webp` was the shared output of the `(sb3, sm2)`,
`(se9, sb3)` and `(sb3)` defaults states.

A per-label walk cannot see across labels (q6's store is shaped by the
earlier shop scene, gated by `q1Stage >= 30`), so those site snapshots
cannot ground the arm dimensions — which is why the phantom was
attached to the q6/q12 say-sites' attribute sets too.

### Implemented (hook v11.3)

- **Grounding verdict on every state**: `grounding: "site"` when at
  least one dimension was grounded from a walked site snapshot,
  `grounding: "defaults"` otherwise. The field survives the merge into
  `composites.json`, so a consumer can refuse a defaults state in favor
  of a grounded one.
- **Phantom suppression (P0.11)**: a defaults-resolved state whose
  attribute set is a subset of a complete site-grounded state's set is
  dropped, and any other defaults state rendering the same pixel stack
  (same sources, order and transforms, ignoring group metadata) is
  dropped with it. The game-start base state is always kept (it is the
  completeness gate's baseline), unresolved records are never dropped,
  and every suppression is counted in
  `state_budget.defaults_states_suppressed` with samples.

For `sa` this removed 15 of 19 defaults states (13 superseded, 2
same-visual), leaving the base state, three uncovered attribute sets
now explicitly marked `grounding: "defaults"`, and the 14 grounded
states. All three reported files are gone.

Full run (`--clean --mode both --gui-filter all`): **6,551 states**
rendered across **417 composites** (6,587 planned; 1,215 phantom states
fewer than v11.2), 0 render errors, no coverage-truncation warnings,
parity **18/18**, **141 tests**, ruff and mypy clean. Emma's `emXS1V1`
still has exactly the seven scene-authored states.

## 25. Round 22 — unresolved-state resolution and review file (hook v11.4)

The user asked for an analysis of the states the export records but never
renders, a resolution pass over everything resolvable, and a durable
diagnosis for the rest.

### Root causes (v11.3 shard)

- **Clear-the-CG leftovers (124 states, 33 composites)**: a run of
  0/False assignments followed by a show makes the walk mark every
  un-cleared dim of that image UNKNOWN — the store value is a leftover of
  the previous scene, unknowable from a fresh-seed path. Rendering with
  defaults or values borrowed from other sites would fabricate a state.
- **Condition-coupled defaults (19 states)**: an ungrounded dim's declared
  default provably suppresses a layer the site's own condition family
  selects (assumption evidence present).
- **Random dims**: `randomPuzzle = renpy.random.randint(1, 3)` poisoned
  every tile composite (`tile1`-`tile7`, `tileEnd`) with UNKNOWN.
- **Comment-suffixed aliases**: `$ amberBra = amberDefaultBra  # Amber
  bra` fell through the alias regex to the opaque-assignment branch and
  poisoned the variable after every reset label.
- **Missing source files**: 33 states reference files absent from the
  staged game and its extracted archives (defined-but-unused or cut art);
  14 further states render WITHOUT their missing layers (hazel `boobs1`,
  isaXS3 `eyesC`, ...) — the renderer already omits-and-annotates, and
  the manifest records the omission per state.
- **Screen errors**: `_image_attributes` is Ren'Py's own developer screen
  (reads a scene layer that does not exist headless — not a game asset);
  `dndInteractionUI` raises NameError on `dndCurrentAdventure`, defined
  only after an adventure starts.

### Implemented (hook v11.4)

- **Random candidates**: `renpy.random.randint(a, b)` (span ≤ 16) and
  `renpy.random.choice(<literal>)` (≤ 8 items) resolve to bounded
  candidate sets; the site pass emits one state per candidate combination
  (≤ 8 per site, truncation counted). Every candidate is a state a real
  playthrough reaches — faithful, unlike a guessed single value.
- **Alias regex accepts trailing comments**; compound assignments strip a
  comment-only RHS tail (quote-aware).
- **`unresolved_review.json`** (reports dir): every unresolved state with
  its dims, cause (`store-value-unknown` / `condition-coupled-default`),
  evidence and sites; every screen error with a human diagnosis; every
  missing-component state (`rendered-without` / `skipped-all-components-
  missing`); and the condition-only composites whose default state has no
  visible layers.

### Result

Clean `--gui-filter all` run: **6,570 states** rendered across **417
composites**, 0 render errors, no coverage-truncation warnings. The tile
composites resolve into three candidate states each (kept in the manifest
as GUI-filtered — they are `gui/tilePuzzle` assets); unresolved states
dropped 148 -> **143** across 44 -> **33 tags**; screen errors 3 -> **2**
(`_image_attributes`, `dndInteractionUI` — both diagnosed in the review
file). Parity 18/18; 146 tests; ruff and mypy clean. Emma's `emXS1V1`
keeps its seven states and Samantha's phantom files stay gone.

## 26. Round 23 — the playthrough clicker and Path C cross-label grounding

### The playthrough could not click anything

The user reported the Mode 2 playthrough stalling on the intro bus
hotspot screen. The shard proved the clickable-screen bypass was DEAD
CODE: `renpy.current_screen()` is a push/pop global that is only valid
INSIDE a screen's update, so from the periodic callback it is None or
stale. The playthrough advanced dialogue, choices and inputs (direct
`get_screen` lookups) but never clicked a hotspot. Fixes, each found by
reading the shard the previous run wrote:

- **Enumerate the showing screens** (`get_showing_tags("screens")`) and
  click the first one with untried candidates.
- **Semantic action keys**: `repr(action)` embeds the instance address,
  which changes on every re-render — the tried-set never filled and the
  bypass re-clicked the same actions forever (922 clicks on one HUD
  button). Keyed on class + label/target/varname instead.
- **Retry-after-progress**: each action gets three blind tries, all
  re-opened whenever a NEW visual state is captured — hotspot screens
  legitimately repeat, and one-try-only trapped the player on
  fully-explored screens.
- **Ambient animations are not progress**: butterfly/lake-FX ATL frames
  produced a fresh fingerprint every frame (471 captures of one
  butterfly), perpetually re-opening the tried-set. Per-tag captures are
  capped at 24 and only a tag's first 8 count as progress.
- **Quit propagation**: `renpy.quit()` from the callbacks was swallowed
  by the blanket `except Exception` — the game hung with a closed shard
  after finishing.
- A dynamic playthrough tag quoting its source expression produced an
  illegal Windows filename; the renderer strips quotes.

### Path C — cross-label grounding

The static walk seeds every label FRESH, so the clear-the-CG leftovers
(`_ce_consume_clear_run`) marked un-cleared dims UNKNOWN: the walk's
store had no game-start baseline. Fixes, in dependency order:

- **Phase 2 enters with the game-start store**: the engine applies every
  `default` at init, so a variable the path never assigns HOLDS ITS
  DEFAULT — a fact, not a guess. The seed enters through its own claim
  namespace (phase 1's fresh arrivals had filled every per-context slot).
- **The carried seeding re-runs after phase 2**, deduped by
  (pair, projection values, GROUNDING MARKER): the projection covers only
  the click's hub-state variables, which are often IDENTICAL between a
  fresh phase-1 site and a grounded phase-2 site, so the grounded seed's
  key equaled the fresh one and was silently skipped. The node-claims
  loop guard became per-namespace for the same reason.
- Budgets raised for the doubled walk (introspect 1800 s, walk 40%,
  carried cap 16000).

### Result

Clean `--gui-filter all --playthrough` run: **7,376 states** rendered
across 417 composites, 0 render errors, parity **18/18**, **162 tests**,
ruff and mypy clean. The playthrough navigates bus -> gate -> camp ->
cabins -> home -> trophies and captures 30+ engine-resolved states with
clean stop criteria.

Three further mechanisms completed the grounding after the first
seeded run:

- **Screen-site dedupe includes the grounding marker** — the screen
  fingerprint covers only the screen's rendering variables, which are
  often identical between a fresh and a game-start-seeded snapshot; the
  grounded store was deduped away before the screen resolver saw it.
- **UNKNOWN is never carried**: a clear-the-CG leftover marked UNKNOWN in
  the original scene's store poisons every site snapshot it flows
  through (scene -> photo album -> replay carries); carried seeds strip
  it so the replay's own assignments ground the variable.
- The carried-seed grounding marker (snapshot size vs the seeded start
  store) distinguishes fresh from grounded projections, which the
  click's hub-state projection alone cannot.

**113 of the 145 unresolved records now have grounded, renderable
twins**. The review file lists only what still needs human attention:
twinned states are excluded (counted as
`resolved_by_grounded_twin`), so it now carries the 32 genuine
remainders (pe 20, amB 4, teBlowjobReplay 4, em 2, kat 1,
miningMinigame 1 — later shows inside the same labels whose branch
paths the budgets did not reach) plus the two screen-evaluation errors
and the missing-component states, for human review or override.

## 27. Round 24 — the game-art-gap detector (hook v11.6)

The user reported `amXS1V1__..._eyes_3_..._head_1_...webp` as "seems to be
incorrect": Amber's face has no eyes. Investigation proved the composite
FAITHFUL — an independent recomposition of the manifest component list
matched the rendered webp at RMS 3.08 (webp q75 noise), the component list
is engine-derived (`_ce_eval_screen_tree` runs the screen's compiled
function), and the screen has NO branch for `(head=1, eyes=3)`: there is
no `h1eyes3.png`. The state is engine-resolved and player-reachable: the
pool scene leaves `amXS1_eyes = 3` in the store, the journal photo album
carries it, the album's Replay button jumps to `amSex1Replay`, and that
label resets `amXS1_head` but NOT `amXS1_eyes` — so frames 0-3 render the
blank-eyed face. The game author knew about the hazard (the photo UI's
body button resets eyes when switching head 2->1); the replay label forgot.

That class — a rendered state whose dim value has art elsewhere in the
same screen but satisfies no guard that draws it — was previously
invisible (resolved states are not reviewed). Hook v11.6 adds the
detector:

- **`_ce_collect_art_guards`** statically maps every `add`/`image` to its
  enclosing `if`/`showif` guards, parsed into simple atoms
  (`==`/`!=`/truthy/falsy) via Python's `ast`. Conditions too complex to
  attribute (or-chains, `>=`, calls) make the art under them
  unattributable, and `else` branches carry only the outer conditions —
  never flag a gap that cannot be justified. `flag == True/False` is
  normalized to a truthy/falsy MODE atom, not an enumerated value.
- **`_art_gap_findings`** (host) flags a state when it holds a value of a
  dimension that some guard draws art for (that art rendered in another
  observed state of the screen) while the state's OWN component list
  contains no art from any guard carrying that value atom. Suppression is
  RENDER-grounded: a state whose overrides projection omits a variable
  still contains the art the eval store drew, so untracked leftovers do
  not fire. Guards blocked only by truthy/falsy atoms are excluded (bra
  off, zoom off — intended mode switching).
- The review file (schema 2) gains the `art_gaps` section: one aggregated
  row per (tag, art, guard, blocker) with value dims, blockers, state
  count, example tags and produced_by sites.

### Result

Validated run (defaults: `--mode both --clean --gui-filter all
--playthrough`): **7,376 states / 417 composites, 0 render errors**, no
walk-truncation warning (walk budget raised to 0.50 of
`--introspect-timeout` after a loaded machine hit the 0.40 cap at 811 s),
parity **18/18**, **167 tests**, ruff and mypy clean.

The detector reports **51 findings across 81 states**, all of the same
honest shape — e.g. `amXS1V1 h2eyes3.png for eyes==3 blocked by head==2
(x16 states)`, `q1cg5Cor penisHard.png for penis==2 blocked by head==1`,
`scXS1 cumOutside.png for cum==1 blocked by penis==1 (x15)`. Each row is
a game-art decision for a human: the renders are faithful, and the fix
belongs to the game scripts (or is accepted as-is).

## 28. Round 25 — part_of recovery and honest skip reasons (v11.7)

The user-supplied audit of `unresolved_review.json` was verified line by
line and found accurate: 102 of the 118 `skipped_no_visible_layers` entries
were `part_of` composites, and 67 of those had NO rendered pixels anywhere
(alchemy drag items, interior props/NPC idles, the non-Cor haXS2 set, all
makeup variants, the closed-drawer idles). Two independent causes were
confirmed: `part_of` suppression never checked whether a parent actually
renders the part, and the generator collapsed five different skip
decisions into one "no visible layers" message (including
`dndInteractionUI`, whose real cause is the `dndCurrentAdventure`
NameError in `screen_errors`).

Implemented:

- **`part_of` only suppresses parts with NO planned states of their own**
  (merge.py `plan_composites`). A part with planned states ships
  standalone: the game's registry references the tag (imagebutton idle,
  drag child, nested layer), so runtime substitution needs the file even
  where a parent also bakes the pixels in. The content dedupe collapses
  true duplicates (butterfly2Purp, haXS2MissStage2/3 became aliases).
- **The zero-state reason is recorded at plan time**: `screen_eval_failed`
  (carries the exception line) vs `all_states_unresolved` vs genuine
  no-visible-layers.
- **`_skip_reason` (generator) reports all five decisions**:
  gui-emptied / screen-eval-failed / all-states-unresolved / part-of /
  genuine no-visible-layers.
- **The review file gains `part_of_skipped`** (composite + parents +
  reason); `skipped_no_visible_layers` now means exactly what it says.

### Result

Default run: **518 renderable composites** (+101), **7,457 rendered
states** (+81), 0 render errors, no truncation warning, parity **18/18**,
**172 tests**, ruff and mypy clean. Of the 101 previously-uncovered parts:
**44 rendered directly + 3 content-dedupe aliases**, 33 stay gui-filtered
(by design), 20 haXS2 parts reference files the game never shipped (only
the Cor variants exist - e.g. `brow2.png` missing while `brow2Cor.png`
exists), and `teXS1Eyes` has no default sources. The review file now lists
15 genuine no-layers composites, 1 part_of skip (teXS1Eyes), and the 20
haXS2 gaps as honest `missing_component_states` (47 -> 67). The +101
composite delta reconciles exactly: 47 newly rendered + 34 covered parts
now standalone + 20 missing-file parts planned but skipped.

## 29. Round 26 — the audit's P0 correctness gates (hook v11.7)

A read-only audit of the pipeline was verified line by line and found
accurate on every checkable claim. Four P0 defects were confirmed and
fixed; the fifth (parity) was hardened and immediately surfaced a real
finding.

- **P0 playthrough captured nothing** (three runs, ~110 s each): the
  hook's state dict was missing `tag_counts` (plus `tries`,
  `stall_ticks`, `last_new_fp_at`); the first new showing tag raised
  KeyError. The old test only grepped the hook source for the string.
  Fixed: complete schema, a brace-counting schema-completeness test that
  asserts every `_st[...]` key is initialized, an engine-backed smoke
  test (`RUN_ENGINE_SMOKE=1`, 13 s) asserting >= 1 captured state,
  capture errors surfaced in summary.json, and `--playthrough-strict`
  failing the run when a requested capture does not complete.
- **P0 all-unresolved composites fell through to registry-default
  planning**: teBlowjobReplay (all four walked states unresolved) rendered
  a fabricated defaults `__base`. Fixed: `plan_states` never re-enters
  registry planning when worker states existed; unresolved/empty states
  are first-class non-renderable manifest records with dims and
  provenance, and the skip record keeps them.
- **P0 coverage lied**: the final meta hardcoded `partial: false` while
  16k carried-seed caps and 1,217 per-site cap hits fired on every run.
  Fixed: one derived `coverage` block (every bounded search that hit a
  limit), `partial` computed from it, the host refusing a shard whose
  only meta is the partial bootstrap or that carries a `fatal` record,
  and summary.json publishing the block verbatim.
- **P0 Say attributes leaked across paths**: the Say branch never
  installed the path state before `apply_attributes` merged against the
  SHARED container, so the worklist's interleaving computed cumulative
  attributes from the previously processed path. Fixed (install before
  record), with a source-order regression test.
- **Parity gate hardened**: exact dimensions, a silhouette-difference
  fraction gate, a minimum comparison-coverage gate, deterministic
  composite matching, and eight negative controls (identical/shifted/
  missing/extra/cropped/resized/no-coverage/missing-file). The old gate
  cropped mismatches, compared only both-opaque pixels, and returned
  RMS 0.0 on an empty mask.
- **Fidelity fixes folded in**: `zoom_y` now survives the generator's
  placement tuple into the renderer; `_ce_follow_jump` reads `.label`
  (screen actions) as well as `.target` (AST nodes).
- **Phase 0 harness**: `compare_shards` diffs two runs by ORDERED
  component stacks (reorderings are visible), unresolved records,
  usages, and review sections — the semantic judge for every future
  optimization.

### Result

Validated run: playthrough **34 states / 0 errors** (was 0/10 across
three runs) in 54 s; teBlowjobReplay's fabricated render gone (dims
preserved); `partial: true` derived from the carried caps with walk
step/time budgets explicitly NOT exceeded. The Say fix reshaped the
character state space exactly as the audit predicted (+1,089 / -1,481
states; `you` -314 net — contaminated cumulative-attribute states
removed, correct ones added; usages +0/-0). Honest baseline: **7,098
states across 519 composites, 0 render errors**; 150 unresolved records
(49 needing human attention, 101 with grounded twins). Parity: **16/18**
— the two failures are `bgLake`, whose composite paints an opaque
1109-px right strip (x 2731-3839) that the engine probe renders
transparent: a real placement-fidelity discrepancy the old interior-only
mask was structurally blind to, scheduled for investigation. 185 tests +
1 gated smoke; ruff and mypy clean.

## 30. Round 27 — self-benchmarking walk and the first safe optimizations (v11.8)

The audit's sequence: instrument before optimizing. The walk now measures
itself on every run, and the four semantics-preserving optimizations the
audit named as safe landed behind a semantic diff.

- **Instrumentation**: the final meta carries `walk_guard_eval_s`,
  `walk_state_fp_s`, `walk_carried_seed_s`, `walk_max_trail_len`,
  `walk_max_queue_len`, `walk_queue_released` and `peak_rss_mb` (the
  OS-maintained peak working set, read via explicitly-typed ctypes after
  the default c_int restype truncated the process handle). Optional
  `RENPY_EXPORT_PROFILE=1` writes a cProfile top-40 next to the shard.
- **Trail bounded to 14 entries** (`trail0[-13:] + entry`): the only
  consumers slice `trail[-14:]`, and the unbounded concat copied the whole
  trail per step of every path. `walk_max_trail_len` = 14 confirms the
  bound.
- **Processed-queue prefix release**: the append-only queue retained all
  3.3M processed items (state + call stack + trail each) until the walk
  ended; the drain releases the prefix every 262k entries
  (`walk_queue_released` = 3,145,728).
- **Condition-variable projection**: `_ce_walk_cond` canonicalized the
  ENTIRE path store per evaluation; it now projects only
  `_ce_cond_vars_all(cond)` PLUS the `persistent.X` keys
  (`_ce_guard_env` reads both; the identifier scan never yields
  persistent keys - omitting them collapsed the walk to 24k sites).
- **Duplicate If-evaluation removed**: the branch decision re-evaluated
  the identical (condition, store) pair the falseness check had just
  judged; `_res_own` is reused (re-judged only when branch assumptions
  change the store).
- **A new structural gate**: every `_ce_*` helper the hook calls must be
  defined. The compile test stayed green while a scoping slip (the timing
  wrapper consumed the `def _ce_cond_vars_all` line) NameError-ed 224
  layered-image defs and collapsed the walk to 232 states - the shard
  meta (defs 642->418, sites 91k->24k) caught it in minutes.

### Result

Two validated runs, both introspect ~376 s (from 859 s and 909 s under
comparable machine load; the counters make future comparisons exact):
`walk_state_fp_s` = 106, `walk_carried_seed_s` = 98, `walk_guard_eval_s`
= 41 - fingerprinting and carried-seed discovery are the two measured
Phase 4 targets, and `peak_rss_mb` = 12,030 makes memory a first-class
one. Semantic diff vs the pre-optimization baseline: +220/-222 with
`walk_steps` IDENTICAL (3,321,342) and usages +0/-0 - the churn is the
walk's pre-existing hash-order cap-eviction nondeterminism, now
documented as the noise floor. 7,09x states across 519 composites, 0
render errors; 190 tests + 1 gated smoke; ruff and mypy clean.

## 31. Round 28 — carried-seed restructure and the Zobrist fingerprint (v11.9)

Phase 4 of the audit. The correctness fixes landed and validated; the
performance frontier they exposed required the audit's "longer-term"
answer (the incremental fingerprint) to close.

- **`_seen_proj` removed** (the audit's correctness concern): the per-pass
  projection dedupe was blind to the grounding marker and blocked a
  GROUNDED site twin behind a fresh one. The grounding-aware pair key
  subsumes it. **Unresolved states fell 150 -> 94** (43 need human
  attention, 51 covered by grounded twins) - the replay chains' dims now
  ground from carried grounded stores.
- **Pair keys claimed only when enqueued**: a cap-rejected pair was burned
  (never re-seedable) because the key was added before the cap checks.
- **Carried-seed discovery indexed**: sites grouped by label (rebuilt on a
  site-census watermark), the projection cached per (target, assignments,
  census), and the guard veto cached by the guard plus the site values it
  reads - preserving the knowledge rule (`_ce_guard_veto`).
- **A walk-driver exception marks the shard partial** (the first Phase 4
  run crashed the driver and reported `partial: false` with half the
  phases never run - the coverage contract now catches it).
- **MEASURED OUT, with data**: the normalized-store dedupe (its
  per-candidate canonical key cost more than the twin walks it saved:
  carried seeding 105 -> 202 s) and budget tuning (the fingerprint cost
  GREW super-linearly with budget: 781 s at 1800s timeout, 1012 at 2400,
  2088 at 3600 - more budget explored more big-store carried paths).
- **The Zobrist rolling fingerprint** (the audit's "longer-term" answer,
  forced by that data): the state's 6th field is a 128-bit XOR digest of
  per-item keys (blake2b-derived, cached); mutations compose O(delta)
  from the parent digest instead of rebuilding an O(vm) canonical tuple
  per claim. cProfile is impossible in Ren'Py's Python (no `_lsprof`) -
  the opt-in profiler is a `sys._current_frames` sampling thread.

### Result

Validated run: **`walk_state_fp_s` 2088 -> 50 s (41x)**, the walk
COMPLETED its queue for the first time since the grounded-twin fixes
(`walk_time_budget_exceeded: false`), peak RSS 25.5 -> 10.7 GB. Semantic
diff vs the post-P0 baseline: +1,708/-2,139 - the seed composition
changed by design (grounded twins seed; fresh-store carries and burned
pairs no longer shape the space), unresolved improved 150 -> 94, usages
+108/-51 (more say/show sites recorded along the new carried paths).
The carried caps remain the explicit limit (16k seeds, 1,217 site hits;
`partial: true`). 193 tests + 1 gated smoke; ruff and mypy clean.

## 32. Round 29 — content-keyed caches and playthrough capture reduction (v12.0)

Phase 5 + 6 of the audit: the biggest warm-run win is avoiding unchanged
work altogether.

- **Introspection shard cache**: a content key (hook version, the
  semantic option, the introspect timeout, the engine identity, and a
  (path, size, mtime_ns) census of the runtime gamedir minus volatile
  directories) addresses a cached shard under
  `composite-cache/introspect/` — OUTSIDE the `--clean`-wiped tree. A hit
  copies the cached shard into place and skips the engine run; the
  cached shard's meta TRAVELS (a budget/cap-limited exploration stays
  marked partial in the summary - never passed off as complete
  coverage), and a different timeout is a different key that re-runs.
  The store gate is PHASE INTEGRITY (no fatal, no walk-driver crash,
  image defs present), not coverage: cap-limited explorations cache with
  their limits stated.
- **Render cache**: per-state content key (ordered placements, layer
  file identities, output profile, cache version) under
  `composite-cache/render/`. A hit points the state's output at the
  cached file (no render); a miss renders then hardlinks the output into
  the cache (copy on link failure). The cache survives `--clean`;
  output_dir is fully repopulated either way.
- **Playthrough capture reduction**: the per-tag ambient throttle moved
  BEFORE the expensive displayable flattening (capped ATL animations no
  longer flatten at all), and the tick callback's two tail snapshots
  removed (the tick snapshots once, at its top; the stalled/no-click
  tails re-snapshotted the same tick).

### Result

A warm run (caches populated) skips the introspection engine run and the
render pool entirely: **introspect 0.30 s (cache hit), 6,191 render-cache
hits, the full pipeline in 20.2 s** (from ~2,500 s cold - a ~120x warm-run
speedup), with the playthrough the only re-executed stage. The cached
shard's limits stay explicit in the summary (`coverage_partial`,
`walk_truncated` travel with the meta), and the phase-integrity gate
rejects stale shards (an engine run re-stores a clean one under the same
key). 196 tests + 1 gated smoke; ruff and mypy clean.

## 33. Round 30 — the bgLake investigation: a probe artifact, named (v12.1)

The parity gate's standing 2 failures (bgLake, silh 0.2888) investigated
to root cause:

- The ENGINE's probe render contains the CORRECT panorama at 1:1
  (RMS 1.1 vs the source art) but CLIPPED at x=2731 - the probe's
  `render_to_file` bounds its surface by the window (the headless
  window's physical size), and bgLake is a 3840x2160 layeredimage on a
  1920x1080 screen. The composite is FAITHFUL: the full panorama at 1:1
  plus the layers at the definition's positions, verified against the
  source art.
- **The render cache's copy-through contract** (found by the same
  investigation): cache-hit states must populate their NORMAL output
  path in output_dir (hardlink, copy on link failure, with the parent
  directory created) - pointing into the cache store left holes for
  every directory-scanning consumer (the parity checker's "NO
  COMPOSITE").
- **The parity probe renders two-pass**: pass 1 discovers the
  displayable's virtual size from the PNG header; pass 2 offers that
  full size. bgLake's content is still clipped by the window surface -
  a Ren'Py `render_to_file` limitation for displayables larger than the
  window, documented rather than worked around.
- **The parity gate reports PROBE-CLIPPED** as its own status: verified
  within the engine surface, the composite extending beyond it - named,
  never a silent pass. `parity: 16 passed, 0 failed, 2 probe-clipped`.

### Result

196 tests + 1 gated smoke; ruff and mypy clean; the render-cache holes
closed (output_dir fully populated, 0 errors); the bgLake failures
resolved to a named probe limitation.

## 34. Round 31 — the reported ghXS1 regression: mid-scene fresh carries (v12.2)

The user reported `ghXS1__v_ghXS1Cock_0_ghXS1Eyes_2_ghXS1Head_1_...webp`
rendering head-only: the state's tag had NO `ghXS1Body` — the variable
that gates every body layer (the exact variable earlier rounds fought
over: `ghSamReplay` never resets it; the originating scene sets it to 1
before the screen is shown).

Root cause: the carried seeding ran BEFORE phase 2 (the start-store
walk), where the grounding marker is meaningless - so the BASE pass
seeded from EVERY site snapshot, including FRESH mid-scene ones: a
phase-1 path started at a label mid-scene holds an EMPTY vm (the scene's
earlier `ghXS1Body = 1` assignment never ran on it), and its ghXS1 show
site carried that Body-less store into `ghSamReplay`. The screen's body
branches read the unset variable's default (0) and rendered head-only.
9 of ghXS1's 28 states were these thin carries.

- **The carried seeding now runs entirely AFTER phase 2**: the grounding
  marker (snapshot size vs the start-store size) is meaningful
  throughout, the start-store walk grounds the tracked defaults first,
  and the carried fixed-point (8 iterations) chains off the grounded
  album sites. The fallback (labels no screen ever showed) moved after
  the grounded passes too.
- A structural gate pins the order: no `_ce_seed_carried()` CALL before
  the start-store enqueue (the function definition remains).

### Result

ghXS1: **19 states, all with `ghXS1Body` - all with Body=1** (the
scene-faithful value); the reported thin state GONE. Walk: 3.38M steps,
89.2k sites, NO truncation, `walk_state_fp_s` 56 s, peak RSS 9.2 GB.
Rendered **6,727 states across 519 composites** (baseline 7,098/519 -
the seed-composition change; unresolved 94). The carried seeding's
discovery cost rose (166 s - more pairs post-phase-2), the fingerprint
cost stayed at 56 s (the Zobrist digest). 196 tests + 1 gated smoke;
ruff and mypy clean.
