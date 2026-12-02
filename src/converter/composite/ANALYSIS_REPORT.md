# Composite Analysis Report (CampMourningWood 0.25.0.1)

Lives in the repo (survives `--clean`, which wipes `composites/reports/`).

Game:  0.25.0.1 | Ren'Py Ren'Py 8.3.2.24090902 | screen 1920x1080
AST: 88101 nodes, 2002 labels, 2258 `default` statements | hook v9-path-sensitive-walk
Path-sensitive walk: 233101 steps, 7829 grounded site states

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
