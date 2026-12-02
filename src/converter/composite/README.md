# Composite generation (`src/converter/composite`)

Downstream stage for `src/converter/decompile`. It reads the decompile-generated
`src/converter/config.json`, parses staged Ren'Py scripts, and produces
composite/sprite outputs plus JSON manifests for downstream work.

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
- `report_dir/characters.json` - character manifest (variable, display name, image tag, aliases, speaker vars, dialogue count, composites)
- `report_dir/composites.json` - composite manifest (name, kind, components, usages, character association, status, output path)
- `report_dir/scenes.json` - scene/background heuristic associations (speakers/characters observed while scene active)
- `report_dir/summary.json` - run summary

## Usage

```bash
python -m converter.composite
python -m converter.composite --config src/converter/config.json
mise run composite
```

## Notes

- Static rendering is best-effort; runtime-dependent displayables are tracked in manifests.
- Composite manifests include component sources and script usages so downstream stages can replace component combinations safely.
- The stage scans staged `.rpy`/`_ren.py` files, excluding extracted archive directories next to `.rpa` files.
