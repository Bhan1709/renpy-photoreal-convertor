# Composite generation (`src/converter/composite`)

Downstream stage for `src/converter/decompile`. It reads the decompile-generated
`src/converter/config.json`, parses staged Ren'Py scripts, and produces
composite/sprite outputs plus JSON manifests for downstream work.

## Engine requirement

**Ren'Py 8.x.** The runtime hooks (introspection and playthrough capture) are
Python 3 — f-strings and PEP 526 annotations — and every Ren'Py 7.x runs
Python 2.7 (7.6 included), so a 7.x engine cannot compile them.
`require_python3_runtime` checks `runtime_version` / the interpreter layout
before the run and fails with that explanation. The name/definition
classification in `gui_filter.py` is version-general and reads 7.x data
alike, but the pipeline that feeds it is not.

## What it handles

- **LayeredImage**: parsed into attributes/groups/conditions/components; renders a
  static base composite from unconditional file components.
- **Composite / LiveComposite**: file components extracted; representative image rendered.
- **ConditionSwitch**: conditions/variants captured; variant images rendered when resolvable.
- **DynamicDisplayable**: recorded in manifests as runtime-dependent (not statically rendered).
- **Side images**: detected by `side ...` image names and included in manifests.
- **ATL/simple image blocks**: file references extracted; simple stacks rendered when possible.

## Outputs

Written under `output_dir` and `report_dir` from `config.json`:

- `output_dir/<Character-or-shared>/<image>.png` - rendered composites/sprites
- `report_dir/matrix.sqlite` - authoritative normalized run/state/usage/evidence store

Runtime generation is SQL-first by default. The in-memory composite manifest is
ingested directly into SQLite; `composites.json` is not needed as a handoff.
Run metrics and finalization status are stored in `runs.metrics_json`.

Legacy JSON reports are available only with `--export-json`:

- `characters.json`, `composites.json`, `scenes.json`
- `unresolved_review.json`, `summary.json`, `usage_index.json`

Raw `shards/*.ndjson` files remain replay/recovery evidence, not optional
inspection exports.

## Usage

```bash
python -m converter.composite                 # interactive task menu
python -m converter.composite --resume        # fast replay of preserved evidence
python -m converter.composite --review        # errors/associations/usage gaps
python -m converter.composite --clean-only    # remove outputs, keep caches
python -m converter.composite --cold          # clear outputs and caches, then generate
python -m converter.composite --config src/converter/config.json
mise run composite
```

The interactive menu mirrors the decompile CLI: resume/replay, warm generation,
review, cold regeneration, and output-only cleanup. GUI filtering is a
first-class prompt (`all`, `assets`, `standard`, `engine`, `off`). Resume stages
report-local witness shards before `--clean`, so cleanup cannot delete evidence
before it is replayed.

Rich presentation uses the shared Catppuccin theme: spinners for evidence
planning, SQL ingestion/finalization, review loading, and cleanup; progress bars
for witness staging, hashing, replay, and ingestion. Non-TTY runs keep plain,
script-friendly logs without animated output.

### Fast regeneration and resume

The normal content caches live under `composite-cache/` beside the output
folder and survive `--clean`. Keep them for ordinary regeneration; use a fresh
empty render cache only when deliberately measuring or validating a cold run.
The renderer uses Q75/effort 0 and 16 workers by default; higher worker counts
have not improved the measured memory-bandwidth-limited render stage.

When the game and exploration model are unchanged, a trusted introspection
shard can skip the expensive Ren'Py abstract walk:

```bash
python -m converter.composite \
  --introspection-shard /path/to/introspect.ndjson \
  --no-playthrough \
  --playthrough-shard /path/to/witness.ndjson
```

Repeat `--playthrough-shard` for every witness in the corpus. All witness
states are read before one global merge, so later hover evidence also applies
to earlier parent captures. The introspection shard is content-staged before
`--clean`, including when its source is inside the previous report directory.
It must contain valid metadata and image definitions and no fatal walk error.

`--introspection-shard` is an explicit trust boundary, not a freshness proof:
its byte identity and phase integrity are checked, but it is not installed as a
normal semantic-cache entry. Use it only when the game, engine, and exploration
model match. The shard's `partial` coverage and capture errors remain in the
new summary; reuse never promotes a partial exploration to complete.

## Application output closure

Application reports include `matrix_json.output_closure` and a detailed
`output_resolution` ledger. Every rendered output is classified as `emitted`,
`inventory-native`, `native-missing-art`, `native-incomplete`,
`native-animation`, `native-conflict`, `native-layout`, or `application-gap`.
An unreferenced output is not automatically a defect: it may be a nested or
dynamic witness, a representative animation frame, or an exact native fallback
for missing art or conflicting execution evidence. `application-gap` is the
only unexplained classification and must remain zero for a closed application.
The ledger preserves the files and their provenance instead of pruning them to
make coverage appear complete.

## Normalized SQLite evidence

Schema v6 stores definition dispatch lists and output aliases once per definition
in `definition_dispatch_states` and `state_output_aliases`; genuinely per-usage
invalid/same-site evidence lives in `usage_state_evidence`. `reason_json` is
therefore compact rather than repeating full state-ID lists for every usage.

`substitution_matrix()` reconstructs the established public evidence shape for
debug/export consumers, including legacy v5 fallback data. Application loading
uses `include_evidence=False` so it does not expand large debug arrays. A matrix
refresh populates normalized rows and compacts legacy reason payloads; SQLite
`VACUUM` can then reclaim the freed pages.

## Notes

- Static rendering is best-effort; runtime-dependent displayables are tracked in manifests.
- Composite manifests include component sources and script usages so downstream stages can replace component combinations safely.
- The stage scans staged `.rpy`/`_ren.py` files, excluding extracted archive directories next to `.rpa` files.
