# Two-phase compose pipeline

The compose pipeline converts a Ren'Py visual novel into deterministic,
photoreal composites. Its contract is one immutable, versionless runtime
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
                             ├─ Character/store/speaker and image-tag evidence
                             ├─ condition dependency slicing
                             └─ dedupe by (canvas_size, normalized layer stack) hash
                             │
                             v
                  strict runtime manifest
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

The manifest has no version field. Strict validation accepts only the current
key sets and rejects obsolete fields instead of aliasing or migrating them. It
contains runtime and game identity, hashes and the active script set, an additive
`probe_inputs` contract with separate `fingerprint` and `assets_fingerprint`
values, resolved displayable trees and normalized layer stacks with canvas
sizes, `Show`/`Scene` usage combinations, sliced condition dependencies, stack
hashes, routing decisions, diagnostics, and stats. Verification recomputes both
probe-input fingerprints when called independently; a compose run computes them
once at run start and threads that contract through probe, receipt, and
verification. Drift fails closed; active script set drift itself is reported as
an advisory in verification and the compose report, while script byte drift and
stale probe contracts remain fatal diagnostics. Tier 2 proofs also carry
`proof_sha256`, the byte hash of the runtime PNG, so recipe construction and
caching do not have to read the artifact again. `stats.timings_ms` carries both
host and in-runtime stage laps for staging, Ren'Py boot, graph extraction,
proof generation, usage replay, binding, and manifest validation. Manifest JSON
is compact canonical UTF-8: keys are sorted, insignificant whitespace is
omitted, and atomic publication byte digests use those exact bytes.

An expression proof normally records the runtime-observed `output_size`. For a
single manifest-proven asset whose displayable exposes no size, the probe records
the asset's intrinsic pixel size and recipe construction can recover the same
size from that asset when replaying an older manifest. The fallback is recorded
with a `source_size` guard and a provenance diagnostic; multi-source and
unproven expressions remain unresolved.

Runtime-backed character associations are first-class manifest sections:
`characters`, `character_aliases`, and `speaker_observations`. Character objects
come from `renpy.python.store_dicts`, speaker tokens are resolved through
`renpy.ast.eval_who` and `Say.who`/attributes, image tags are confirmed through
Ren'Py's image-tag APIs, and every record carries provenance. Ambiguous aliases
are marked, not auto-mapped. Identities with no runtime object are supplied by
an editable character map: the bundled `character_map.json` beside this README
by default, or the strict map named by the optional top-level
`character_map_path` config key. Entries are always emitted with `curated:`
provenance, their content is bound into the probe validity fingerprint, and the
host verifies that the probe preserved them.

A separate, strictly validated character manifest is published at the configured
`character_manifest_path` (default `composites/reports/character_manifest.json`).
It has no version field. It copies the runtime character records, aliases, and
speaker observations verbatim, and adds one association per character with the
confirmed image tags, image names, source assets, recipe IDs, generated
declaration names, output images, usage counts, say counts, and provenance.
`source_manifest_sha256` binds it to the exact runtime manifest content;
downstream consumers can use `validate_character_manifest_binding()` when both
files are available. The `probe` command emits the character data early, and
`compose` overwrites it with the complete recipe/output associations.

All paths are normalized relative to the game directory. All identifiers are
stable and content-derived. There are no compatibility aliases, split bundles,
JSONL fallbacks, or optional legacy sections. The generated `config.json` has
no schema field and uses one render policy, `capability`; output format is
WebP, and worker count and cache settings are wired into the render phase. The
scripted-play audit is opt-in through `probe.script_play_audit`; generated
configs default it to `false` with a 64-statement budget via
`probe.script_play_audit_max_statements`.

## Phase 1: runtime introspection

`run_probe` copies the configured active scripts and required runtime files into
a disposable workspace, injects `injected_probe.py`, runs the bundled
interpreter, and parses exactly one emitted runtime manifest. On Windows, the
`renpy/` and `lib/` runtime trees are staged with `mklink /J` directory junctions
and fall back to the existing staging chain if that fails. Staged game assets
always use a symlink, then a hardlink, then a copy, so Windows hosts without
symlink privileges do not copy the whole game. Workspace cleanup removes
symlinks and junctions without traversing their targets, including kept probe
workspaces. Inside the runtime:

- layered-image states are resolved with `LayeredImage._duplicate()`;
- each resolved displayable tree is walked into a normalized layer stack
  (source assets, offsets, crop, alpha, zoom);
- `Show` and `Scene` combinations are harvested from
  `renpy.game.script.all_stmts`, including attribute-qualified statements;
- a `Scene` image whose assets miss every configured `background_prefixes`
  emits a non-fatal `scope_scene_excluded_by_background_prefixes` diagnostic so
  partial scope coverage remains visible in reports;
- character objects, speaker aliases, say-statement evidence, and confirmed
  image tags are harvested from the runtime and active AST, with curated
  identities coming from the configured character map;
- conditions are sliced to the store/flag variables they actually depend on,
  so no Cartesian product of attributes or unrelated state is enumerated;
- literal Python assignments immediately preceding a `show` are captured from
  `PyCode.source` and forwarded as a store projection hint for variables the
  image's conditions read (runtime defaults and the real displayable resolution
  remain authoritative);
- threshold conditions are parsed with a strict AST subset before proposing
  store values: only literal comparisons joined by `and` produce typed domains
  and adjacent boundary values, bounded by per-image and per-variable budgets;
  unsupported expressions emit `unsupported_threshold_condition` and contribute
  no guessed state, while the runtime still decides which layers actually
  display;
- when explicitly enabled, a scripted-play audit replays a bounded active-script
  sequence after authoritative usage capture. Rollback checkpointing is
  suspended for the replay, store/scene/context state is restored, and hooked
  calls are excluded from manifest usages. It only compares observed displayable
  states with already-proven candidates and emits nonfatal
  `script_play_audit_*` diagnostics; it never becomes the primary enumerator;
- usage replay resolves each candidate tag with
  `renpy.exports.default_layer(None, tag)` and shows it on that explicit layer,
  so custom-layer games bind to the layer Ren'Py would use while default games
  stay on `master`;
- stacks are keyed by the hash of `(canvas_size, normalized layer stack)`
  before any renderer is invoked.

Host-capable stacks need no runtime pixel proof: their pixels are recomputed by
the host from the resolved stack and validated source hashes. Only Tier 2 stacks
that the host cannot reproduce are rasterized into proof PNGs. A layered image
whose runtime `fixed_args` set `xfit`/`yfit` uses the selected layers' bounding
box as its canvas; the screen size is only the available area and is never
passed to the host compositor as the proven canvas. No configured composite
output is written here. The probe is an explicit command; `--dry-run` does not
launch it.

Interactive `compose` and `probe` runs show a checkpointed progress bar for the
probe: graph extraction, renderer startup, AST candidate harvesting, proof
generation, usage replay, the optional scripted-play audit, and host-side
validation all report into the same 0–100 display. Every checkpoint carries a `detail` label, and checkpoints that
do not supply a label keep the previous one, so a later integer update cannot
erase the stage that identified a stall. A pause can therefore be attributed
to a specific operation even when the percent is unchanged. Proof and usage
checkpoints are front-loaded so large candidate sets do not sit at one integer
percent for hundreds of candidates. The curve is display-only and does not
change which candidates are proven. Redirected logs still print the
`[timing] probe` line and the detailed manifest timings.

## Phase 2: capability routing and rendering

The router consumes only unique stacks and applies one deterministic policy,
`capability`:

- **Tier 1 (host):** NumPy/Pillow composites into WebP with integer offsets,
  crop, alpha, and zoom. Stacks with no runtime proof use the configured
  premultiplied blend policy; stacks bound to a proof use the bit-exact pygame
  blit path so overlapping layers reproduce the runtime image. Work is
  distributed with `ProcessPoolExecutor` using the configured worker count, and
  results are cached by stack hash, recipe source-byte hashes, and the host
  blend contract version so repeated stacks are never rendered twice without
  reusing stale pixels.
  Host-vs-proof comparison uses the canonical decoded form, which ignores RGB
  hidden under fully transparent alpha; visible pixels and alpha must still
  match exactly. The proof's pixel hash remains the authoritative binding.
  Repeated source occurrences are preserved in the resolved stack because the
  runtime accumulates alpha for every draw.
- **Tier 2 (Ren'Py):** a targeted proof renderer handles only the capabilities
  the host compositor cannot faithfully reproduce: transforms/ATL, matrixcolor,
  movie, text, and Live2D. These jobs use the same worker pool and are cached by
  the runtime proof's `proof_sha256`.

Recipe construction normalizes asset hashes and proof pixel ids once, evaluates
guards once per stack group, and reuses deterministic path normalization. Host
render workers receive only the source hashes for that recipe's layers, not the
whole manifest hash map, which keeps IPC payloads small as games grow. File
digests are memoized in each worker's byte-bounded LRU, where the budget charges
hashed source bytes rather than the small digest strings. Entries are keyed by
the resolved path, the file's stat signature, and the hash kind, and are retained
only when a second stat check confirms the file did not change while it was
hashed. Decoded RGBA sources use a separate byte-bounded LRU in the same
per-worker context: its key adds the file digest, its budget charges
`width * height * 4` bytes, and a second stat check after decode prevents
retaining a changed source. Each lookup returns a private copy, so cropping or
editing alpha cannot change the cached source.
Verification still checks every binding, so memoization changes only repeated
reads, never coverage. The runtime probe uses the same memoized hasher for its
source and workspace bindings, but clears the cache at `run_probe()` start so no
entry from an earlier stage can satisfy a probe binding. The render pool is
already parallel; these serial hot paths are now cheap enough that further
worker fan-out would add complexity without a meaningful gain.

The probe constructs the Ren'Py `Interface()` so displayable resolution has a
live runtime draw target, but defers `interface.start()` until the first stack
that actually needs a runtime pixel proof. When every stack is host-resolved or
evidence-skipped, the run stays in `resolution_only` mode. The mode and
interface/renderer flags are bound into manifest guards and capabilities, and
verification rejects a `resolution_only` manifest that claims retained proof
pixels or whose guards and capabilities disagree.

The resolved stack now carries each node's runtime placement tuple in its
content hash. Candidates with different placements cannot be deduplicated, and
a stack whose placement needs more than the host compositor's integer offsets
is kept out of Tier 1 by the `placement_valid` guard. Only exact
`ConditionSwitch`-shaped wrappers are resolved, through the runtime under the
active store projection; other dynamic displayables remain Tier 2 work. The
`condition_switch_resolved` guard marks those stacks. During validation their
runtime pixel proofs are still rendered, and Tier 1 output is compared against
that proof before the skip guard may be enabled.

`render.validation_mode` is `validate` by default and is bound into the probe
request, manifest determinism, manifest guards, and verification. The probe
records how many resolved `ConditionSwitch` proofs were retained, reused,
skipped, or failed. The compose report adds a four-way outcome taxonomy —
proof-backed host matches, host-only renders, Ren'Py proof transcodes, and
unresolved stacks — plus a `condition_switch_validation` receipt with a
probe-input fingerprint, validated stack hashes, match count, and mismatch
count. A receipt is accepted only from a `validate` run that produced at least
one proof-backed host match and zero mismatches. In `optimized` mode, a resolved
`ConditionSwitch` stack skips its runtime proof only when the accepted receipt
still matches the canonical fingerprint, covers that exact stack hash, and the
probe is running in `optimized` mode. The receipt fingerprint binds both the
probe-validity fingerprint and the mutable asset fingerprint, so scripts,
runtime and launcher bytes, determinism, scope, character map, budgets, store
defaults, renderer policy, strict proofs, output settings, the proof/receipt
code version, and current game assets all invalidate evidence. Switching
`validation_mode` alone does not invalidate it. Any drift, missing evidence, or
mismatch fails closed to retained proofs. If a resolved `ConditionSwitch` host
composite disagrees with its retained proof, the mismatch is counted and the
runtime proof transcode is kept as the published artifact. Declaration hashes
are recomputed from the final recipe set, so a fallback renderer change cannot
leave a stale rewrite binding.

Incremental compose reuses the previous runtime manifest only when both
`probe_inputs` fingerprints match and the manifest still verifies. Probe
validity covers scripts, runtime and launcher hashes, determinism context,
scope, character-map content, strict proofs, renderer policy, AST flags,
budgets, store defaults, and probe contract code. Mutable source assets are
tracked separately by `assets_fingerprint`; any asset change forces a fresh
probe, refreshed asset and recipe source hashes, and new cache keys. A reused
manifest is never edited in place to adopt newer asset hashes while retaining
proofs from the older bytes. The compose report records `probe_reused` and the
exact `probe_inputs` contract used for the run.

The same report includes a read-only `restyle` metric derived from the manifest:
`states` is the full candidate-state count, while `unique_layer_sources` is the
normalized set of `proof.selected_sources` linked to those candidates. The
`multiplier` is `states ÷ unique_layer_sources` (JSON `null` when no sources
exist), with `states_with_sources` showing replay coverage. Orphan proofs,
empty source strings, unsafe paths, and duplicate paths after normalization are
excluded. Partial coverage or unavailable sources emit nonfatal advisories under
`restyle.advisories`; verification output is unchanged. This metric supports the
layer-versus-composite product decision but does not choose a renderer policy or
change generated output.

On cache hits, Tier 2 output is checked against the runtime PNG proof with an
alpha-canonical pixel hash: RGB under fully transparent alpha may differ after
lossless WebP encoding, but every visible pixel must still match the proof.
Both tiers use Pillow's fastest deterministic lossless WebP method; that changes
encoded byte size only, never decoded pixels, so the manifest pixel hash remains
authoritative. Redirected logs also print the pending task mix and a
`[render] completed N` line every 100 finished jobs so a cold render can be
monitored without a TTY.

Generated rasters are grouped under `composites/recipes/characters/<slug>/` when
a recipe is associated with exactly one known character, for example
`composites/recipes/characters/hazel/<recipe_id>.webp`. Unassociated,
multi-character, and ambiguous stacks keep the source-folder layout
`composites/recipes/<source folder>/<recipe_id>.webp`, using the common parent
directory of the recipe's source assets. Recipes whose layers come from
unrelated folders fall back to the first image-name token, then to `_mixed`.
The recipe ID remains the file name, so identities are unchanged. Existing
flat outputs are not migrated in place; use the clean-only menu option or
`compose --clean` before the next compose to regenerate the new layout.

Failures and unsupported capabilities remain reported diagnostics. Tier 1
output and cache entries are keyed by the normalized stack hash from phase 1,
the recipe's source-byte hashes, and the host blend contract version; Tier 2
cache entries are keyed by the byte hash of the runtime proof. After a
successful run, compose prunes proof and render-cache files that the newly
published manifest no longer references. Cache pruning is safe across
manifests because keys are content-addressed; journals, foreign files,
link-like entries, referenced artifacts, and live scripts are never removed.

## Adoption

Apply verifies the manifest, then publishes `zz_generated_composites.rpy` and
an adoption report in one compare-and-swap transaction. Generated declarations
are attribute-aware `DynamicDisplayable` lookup proxies: an image statement such
as `show eileen sad` is resolved through the proxy and falls back to the
original displayable when no composite matches. Each proxy is installed at
init 500 after snapshotting the original image through
`renpy.get_registered_image()`, so the fallback cannot resolve back to a
previously installed proxy; current attributes are read with
`renpy.get_attributes()` and compared without relying on attribute order.
Underscores remain part of one image token, so `you ye9_3` is not emitted as
`you ye9 3`.

When one image name resolves to several runtime-proven states, the proxy also
checks the exact store projection recorded by the probe. Duplicate names are
published only when every pair has a mutually exclusive projected value;
otherwise the recipes stay unresolved. No `composite_id` attribute is added.

A `show expression "path"` statement never reaches the image registry:
Ren'Py's `easy.displayable` turns a quoted path that contains a dot straight
into `renpy.store.Image(path)`, which loads the file and bypasses
`renpy.store.images`. Apply therefore rewrites the operand of every
`show expression "path"` and `hide expression "path"` statement whose asset
has a published composite to the registry key that publishes it:

```renpy
show expression "xxx/alien/alien3Eye.png"
hide expression "xxx/alien/alien3Eye.png"
```

become

```renpy
show compose_xxx_alien_alien3Eye_png_1a2b3c4d
hide compose_xxx_alien_alien3Eye_png_1a2b3c4d
```

The key is a single identifier whose first token is unique per asset, because
Ren'Py derives a sprite tag from the first token of an image name and keeps
one sprite per tag: a path-like key such as `xxx alien alien3Eye png` would
give every `xxx/...` overlay the same tag and the overlays would stop
stacking. The `hide` form is rewritten with the `show` form so a renamed
sprite is still removed. Bare expression names and statements whose asset has
no published composite are left untouched, and the rewrite is idempotent.
Every rewritten script joins the same compare-and-swap transaction as the
declaration and the report, so a failed write leaves the game folder
unchanged. The generated proxy keeps the original asset file as its fallback,
so an overlay still renders when no composite matches the current scene.

Apply touches only the operand of an expression statement. No other live
script line is rewritten.

## Merging expression overlays

Two `show expression "path"` overlays that always appear together can be
rendered as one composite instead of two. Recipe construction finds those
groups in the live scripts and publishes one merged composite per group; the
merged image carries the layers of every member in show order, so the host
renders one image where the game used to stack several. The individual
composites of the members are not rendered any more.

The analysis is strict, because a merge changes what the game draws:

- a statement with an `at`/`as`/`onlayer`/`zorder`/`behind` clause, an ATL
  block, or a `with` transition is never merged, because the clause would
  then apply to the whole merged sprite;
- the members of a group must always be shown together, in the same order,
  and always be hidden together: a member that is ever shown on its own keeps
  its own composite, and a dialogue line between two overlays keeps them
  apart;
- every member must have a published composite, and all members must share
  one canvas size, because the merged canvas has to place every member
  exactly where the original sprite placed it;
- the bottom member must be fully opaque: the merged canvas draws the upper
  member against the bottom member, which only reproduces the runtime's
  sprite stack when the bottom member hides the background completely.

The merged composite has no runtime proof of its own, because the runtime
never drew the group as one stack. Its guards are evaluated like the guards
of every other recipe, so the capability policy decides whether it may be
published: a policy that disables the host tier leaves the group unmerged.
The merged raster is rendered with the runtime's own pygame blit arithmetic,
so it is pixel-identical to the sprite stack it replaces.

Apply rewrites the statements of a merged group: the first show becomes the
merged show, the other shows of the group become comments, and the same
happens for the hides. All members share one canvas size, so every member
sprite occupied the same screen rectangle and the merged sprite occupies that
rectangle too. The merged composite is published under its own registry key
and falls back to the first overlay of the group.

The statement plan of every merged group is recorded in the manifest, so a
later compose run keeps the same merged composite even after the live
scripts were rewritten. The merged declaration is bound to a synthetic usage
that names the first statement of the group, because the merged stack has no
runtime proof of its own.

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
python -m converter.compose compose [--dry-run] [--clean] [--clean-cache]
python -m converter.compose verify
python -m converter.compose apply
python -m converter.compose review
python -m converter.compose restore [--dry-run]
```

The interactive menu also offers "Clean generated compose output", which removes
generated rasters and reports after confirmation while preserving the render
cache. It does not run a compose or touch live scripts, and it works even when
`config.json` is absent: without a config it cleans the default
`src/renpy_game/game/composites` folder. `compose --clean` likewise preserves the
cache and then reruns the full pipeline, so it requires a config produced by
decompile. Pass `--clean-cache` when the cache must also be deleted; it can be
used with or without `--clean`.

`review` is read-only: it prints provenance, unresolved stacks, character
associations, and diagnostics from the runtime manifest.
