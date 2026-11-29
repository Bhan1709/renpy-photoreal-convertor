# Two-phase compose pipeline

The compose pipeline converts a Ren'Py visual novel into deterministic,
photoreal composites. Its contract is one immutable `renpy-compose-runtime-v2`
manifest produced inside the bundled Ren'Py runtime. Rendering happens only
after resolution and deduplication, and only for unique displayable stacks.

## Architecture

```text
phase 1 — in-Ren'Py introspection (no pixel rendering)
active .rpy scripts ──> injected probe in a disposable workspace
                             │
                             ├─ _duplicate() resolution of layered-image states
                             ├─ displayable-tree walking → normalized layer stacks
                             ├─ Show/Scene harvesting from renpy.game.script.all_stmts
                             ├─ condition dependency slicing
                             └─ dedupe by (canvas_size, normalized layer stack) hash
                             │
                             v
                  renpy-compose-runtime-v2 manifest
                             │
phase 2 — deterministic capability router (unique stacks only)
                             v
             ┌───────────────────────┴───────────────────────┐
             v                                               v
   Tier 1: host NumPy/Pillow compositor            Tier 2: targeted Ren'Py
   premultiplied/uint blending, integer            proof renderer for:
   offsets/crop/alpha/zoom, WebP,                  transforms/ATL, matrixcolor,
   ProcessPoolExecutor, stack-hash cache           movie, text, Live2D
             └───────────────────────┬───────────────────────┘
                                     v
                 WebP composites + generated declarations + reports
```

The runtime is the authority for identity and displayable structure; the host
never guesses a stack. Capabilities the router cannot prove are reported as
unresolved stacks, never invented pixels.

## Manifest

`schema` is `renpy-compose-runtime-v2`; the probe declares revision
`renpy-runtime-probe-v14`. The manifest contains runtime and game identity,
hashes and the active script set, resolved displayable trees and normalized
layer stacks with canvas sizes, `Show`/`Scene` usage combinations, sliced
condition dependencies, stack hashes, routing decisions, diagnostics, and
stats. Tier 2 proofs also carry `proof_sha256`, the byte hash of the runtime
PNG, so recipe construction and caching do not have to read the artifact again.
`stats.timings_ms` carries both host and in-runtime stage laps for staging,
Ren'Py boot, graph extraction, proof generation, usage replay, binding, and
manifest validation.

All paths are normalized relative to the game directory. All identifiers are
stable and content-derived. There are no compatibility aliases, split bundles,
JSONL fallbacks, or optional legacy sections. The generated `config.json` uses
schema `3` with one render policy, `capability`; output format is WebP, and
worker count and cache settings are wired into the render phase.

## Phase 1: runtime introspection

`run_probe` copies the configured active scripts and required runtime files into
a disposable workspace, injects `injected_probe.py`, runs the bundled
interpreter, and parses exactly one emitted v2 manifest. Staged assets use a
symlink, then a hardlink, then a copy, so Windows hosts without symlink
privileges do not copy the whole game. Inside the runtime:

- layered-image states are resolved with `LayeredImage._duplicate()`;
- each resolved displayable tree is walked into a normalized layer stack
  (source assets, offsets, crop, alpha, zoom);
- `Show` and `Scene` combinations are harvested from
  `renpy.game.script.all_stmts`, including attribute-qualified statements;
- conditions are sliced to the store/flag variables they actually depend on,
  so no Cartesian product of attributes or unrelated state is enumerated;
- literal Python assignments immediately preceding a `show` are captured from
  `PyCode.source` and forwarded as a store projection hint for variables the
  image's conditions read (runtime defaults and the real displayable resolution
  remain authoritative);
- stacks are keyed by the hash of `(canvas_size, normalized layer stack)`
  before any renderer is invoked.

Host-capable stacks need no runtime pixel proof: their pixels are recomputed by
the host from the resolved stack and validated source hashes. Only Tier 2 stacks
that the host cannot reproduce are rasterized into proof PNGs. No configured
composite output is written here. The probe is an explicit command; `--dry-run`
does not launch it.

Interactive `compose` and `probe` runs show a checkpointed progress bar for the
probe: graph extraction, proof generation, usage replay, and host-side
validation all report into the same 0–100 display. Redirected logs still print
the `[timing] probe` line and the detailed manifest timings.

## Phase 2: capability routing and rendering

The router consumes only unique stacks and applies one deterministic policy,
`capability`:

- **Tier 1 (host):** NumPy/Pillow composites premultiplied/uint blending,
  integer offsets, crop, alpha, and zoom into WebP. Work is distributed with
  `ProcessPoolExecutor` using the configured worker count, and results are
  cached by stack hash so repeated stacks are never rendered twice.
- **Tier 2 (Ren'Py):** a targeted proof renderer handles only the capabilities
  the host compositor cannot faithfully reproduce: transforms/ATL, matrixcolor,
  movie, text, and Live2D. These jobs use the same worker pool and are cached by
  the runtime proof's `proof_sha256`.

Recipe construction normalizes asset hashes and proof pixel ids once, evaluates
guards once per stack group, and reuses deterministic path normalization. The
render pool is already parallel; these serial hot paths are now cheap enough
that further worker fan-out would add complexity without a meaningful gain.

On cache hits, Tier 2 output is checked against the runtime PNG proof with an
alpha-canonical pixel hash: RGB under fully transparent alpha may differ after
lossless WebP encoding, but every visible pixel must still match the proof.

Generated rasters are grouped under `composites/recipes/<source folder>/` using
the common parent directory of the recipe's source assets, for example
`composites/recipes/chars/hazel/corrupt/<recipe_id>.webp`. Recipes whose layers
come from unrelated folders fall back to the first image-name token, then to
`_mixed`. The recipe ID remains the file name, so identities are unchanged.
Existing flat outputs are not migrated in place; use the clean-only menu option
or `compose --clean` before the next compose to regenerate the new layout.

Failures and unsupported capabilities remain reported diagnostics. Tier 1
output and cache entries are keyed by the normalized stack hash from phase 1;
Tier 2 cache entries are keyed by the byte hash of the runtime proof. After a
successful run, compose prunes proof files that the newly published manifest no
longer references; referenced proofs and live scripts are never removed.

## Adoption

Apply verifies the manifest, then publishes `zz_generated_composites.rpy` and
an adoption report in one compare-and-swap transaction. Generated declarations
are attribute-aware `DynamicDisplayable` lookup proxies: an image statement such
as `show eileen sad` is resolved through the proxy and falls back to the
original displayable when no composite matches. Live script lines are not
rewritten and no `composite_id` attribute is added.

Restore remains a sibling capability that removes the generated declarations
and recovers the original game folder from source. It is never run by compose
or apply.

## Dry run

`compose --dry-run` is probe-free: it reads the existing manifest and reports
which unique stacks are already cached and which remain unrendered. It launches
no Ren'Py process, writes no configured output, and touches no live script.

## CLI

```bash
python -m converter.compose                       # interactive menu
python -m converter.compose probe                 # runtime introspection, no rendering
python -m converter.compose compose [--dry-run] [--clean]
python -m converter.compose verify
python -m converter.compose apply
python -m converter.compose review
python -m converter.compose restore [--dry-run]
```

The interactive menu also offers "Clean generated compose output", which removes
only the generated composites folder after confirmation. It does not run a
compose or touch live scripts, and it works even when `config.json` is absent:
without a config it cleans the default `src/renpy_game/game/composites` folder.
`compose --clean` still cleans and then reruns the full pipeline, so it requires
a config produced by decompile.

`review` is read-only: it prints provenance, unresolved stacks, and diagnostics
from the v2 runtime manifest.
