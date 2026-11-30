# Ren'Py Photoreal VN Converter

[![AI Ready](https://img.shields.io/badge/AI--Ready-yes-brightgreen?style=flat)](https://github.com/johnpapa/ai-ready)

This project is intended to be a toolkit to convert Ren'Py based games and visual novels from 2D format to photorealistic versions using local Ollama and free open-source models.

## 🎮 Features

- **Decompile** Ren'Py `.rpyc`/`.rpymc` scripts to readable `.rpy` source
- **Extract** Ren'Py `.rpa`/`.rpi` archive files into directory structures
- **Cache** game folder relative paths for use by other converter subpackages
- **Introspect** the game inside the bundled Ren'Py runtime: resolve displayables with `_duplicate()`, walk displayable trees, harvest `Show`/`Scene` combinations from `renpy.game.script.all_stmts`, and slice conditions by the variables they actually depend on — no pixel rendering in this phase
- **Deduplicate** by a hash of `(canvas_size, normalized layer stack)` before any render is attempted
- **Render** only unique stacks through a deterministic capability router: Tier 1 uses a host NumPy/Pillow compositor (premultiplied/uint blending, integer offsets/crop/alpha/zoom, WebP, `ProcessPoolExecutor`, cache by stack hash); Tier 2 uses a targeted Ren'Py proof renderer for transforms/ATL/matrixcolor/movie/text/Live2D
- **Adopt** composites through attribute-aware generated `DynamicDisplayable` lookup proxies that fall back to the original displayable, so dynamic `show eileen sad` keeps working
- **Dry-run** without probing: report cached versus unrendered stacks, write no configured outputs, and touch no live script
- **Restore** modified `.rpy` and safe `*_ren.py` files through a journaled archive transaction or staged, junction-safe source-tree publication
- **Integrated** with `mise + uv` project management
- **Extracted files** preserved alongside `.rpa` files for easier path mapping

## 📦 Quick Start

### Prerequisites

- Python 3.14+ (recommended via [mise](https://mise.jdx.dev/) or `pyenv`)
- [Ollama](https://ollama.com/) installed and running locally
- (Optional) NVIDIA API key if you want to use NVIDIA hosted models via the rate‑limit proxy
- Git (for version control)

### Installation

1. **Clone the repository** (or download the source):

   ```bash
   git clone https://github.com/your-org/renpy-photoreal-vn-converter.git
   cd renpy-photoreal-vn-converter
   ```

2. **Install dependencies** (using uv, recommended):

   ```bash
   uv sync
   ```

   Or with `pip`:

   ```bash
   pip install -e .
   ```

3. **Set up Ollama models** (see the `agent/README.md` for detailed Modelfile instructions):

   - Pull or build the desired Ollama models, e.g.:

     ```bash
     ollama pull qwen3-vl-32k
     # or build from a Modelfile:
     ollama create qwen3-vl-32k -f src/agent/Modelfiles/qwen3vl32
     ```

   - Verify the model is available:

     ```bash
     ollama list
     ```

4. **(Optional) Set NVIDIA API key** if using NVIDIA models:

   ```bash
   export NVIDIA_API_KEY=your_key_here
   ```

5. **Run the agent** with a profile of your choice:

   ```bash
   python -m agent <profile>
   ```

   Example:

   ```bash
   python -m agent qwen-3-vl-32k
   ```

   Or via mise:

   ```bash
   mise run agent qwen-3-vl-32k
   mise run agent nvidia-glm
   ```

   This will:
   - Write the profile configuration to `opencode.json` (or `opencode.jsonc`).
   - Start the ConversationMonitor to back up conversation state.
   - Launch OpenCode through the NVIDIA proxy (if applicable) or directly via Ollama.

6. **Decompile and extract Ren'Py games**:

   ```bash
   python -m converter.decompile
   ```

   Or via mise:

   ```bash
   mise run decompile
   ```

   This produces `src/converter/config.json` (the GameConfig used by compose/apply).

7. **Compose photoreal composites** (after decompile):

   ```bash
   mise run compose
   ```

   Compose is an inverted two-phase pipeline. First, an in-Ren'Py probe performs
   introspection only: it resolves displayables, walks their trees, harvests
   `Show`/`Scene` combinations, slices conditions, and deduplicates stacks by
   hash — it renders no pixels. Second, the host-side capability router renders
   only unique stacks: the NumPy/Pillow compositor handles integer geometry,
   crop/alpha/zoom, premultiplied/uint blending and WebP output with cached
   results and parallel workers; a targeted Ren'Py renderer proves the few
   stacks that need transforms, ATL, matrixcolor, movie, text, or Live2D.

   `compose --dry-run` is probe-free: it reads the existing manifest and reports
   which unique stacks are cached and which remain unrendered.

   Explicit commands:

   ```bash
   python -m converter.compose compose [--dry-run] [--clean] [--clean-cache]
   python -m converter.compose probe
   python -m converter.compose verify
   python -m converter.compose apply
   python -m converter.compose review
   python -m converter.compose restore [--dry-run]

   # Full pipeline: stage → decompile → compose (apply deferred)
   # The source game is not modified; compose uses the config from this run.
   python -m converter.pipeline
   ```

## 📁 Project Structure

```
.
├── README.md                # this file
├── opencode.json            # OpenCode project config (auto‑generated)
├── pyproject.toml           # package configuration
├── uv.lock                  # lock file for uv
├── .gitignore
├── .python-version
├── mise.toml                # tool version management + task definitions
├── .agents/
│   └── skills/              # git‑commit, context‑map, gh‑attach skill definitions
├── src/
│   ├── agent/               # OpenCode orchestration (top-level `agent` package)
│   │   ├── __init__.py
│   │   ├── __main__.py      # python -m agent <profile>
│   │   ├── cli.py           # profile launcher, proxy, Ollama/NVIDIA integration
│   │   ├── config.json      # bundled model profiles
│   │   ├── config.py        # profile loading/validation
│   │   ├── constants.py     # proxy constants (host, port, etc.)
│   │   ├── monitor.py       # context‑window monitor & backup
│   │   ├── Modelfiles/      # Ollama Modelfiles (qwen3vl128, qwen3vl64, …)
│   │   ├── nvidia_proxy.py  # rate‑limit reverse proxy for NVIDIA APIs
│   │   └── README.md        # agent subpackage documentation
│   ├── cli/                 # Shared CLI presentation and interaction helpers
│   ├── converter/           # Ren'Py conversion toolkit (top-level `converter` package)
│   │   ├── __init__.py      # Entry point (main())
│   │   ├── pipeline.py      # End-to-end staged decompile → compose pipeline
│   │   ├── config.json      # Decompile-generated versionless GameConfig
│   │   ├── py.typed
│   │   ├── utility/         # Atomic publication, scoped locks, manifest paths, safe-path rules
│   │   ├── decompile/       # Ren'Py decompile/extract subpackage
│   │   │   ├── config.py    # write_config, load_config
│   │   │   ├── discovery.py # Context-local game-folder discovery
│   │   │   ├── extract.py   # extract_rpa_file
│   │   │   ├── flow.py      # prepare_game, process_game, process_all_games
│   │   │   ├── scan.py
│   │   │   ├── staging.py
│   │   │   └── README.md    # This subpackage documentation
│   │   ├── compose/         # Two-phase compose: introspect → route → render → adopt
│   │   │   ├── cli.py       # compose / probe / verify / apply / review / restore
│   │   │   ├── config.py    # Strict versionless GameConfig (policy `capability`)
│   │   │   ├── character_map.json # Editable curated character/alias identities
│   │   │   ├── character_map.py   # Strict curated map loader and probe payload
│   │   │   ├── errors.py    # Compose error hierarchy
│   │   │   ├── models.py    # Immutable domain models
│   │   │   ├── runtime_probe/   # Disposable workspace + injected Ren'Py introspection probe
│   │   │   ├── runtime_manifest/ # Strict versionless schema, read/write/validate
│   │   │   ├── reachability/ # Show/Scene harvesting, condition slicing, stack dedupe
│   │   │   ├── resolution/   # `_duplicate` resolution and displayable-tree walking
│   │   │   ├── render/       # Tier 1 host compositor, Tier 2 Ren'Py renderer, hashes
│   │   │   ├── recipes/      # Canonical stack identity and generated declarations
│   │   │   ├── compose_pass/ # Introspection/routing/render orchestration and verify
│   │   │   ├── apply_pass/   # Generated-declaration publication
│   │   │   ├── manifest/     # Runtime manifest loading
│   │   │   ├── review/       # Read-only manifest review
│   │   │   └── README.md     # This subpackage documentation
│   │   └── restore/         # Journaled archive and staged source-tree restoration
│   │       ├── __init__.py
│   │       ├── errors.py
│   │       └── restore.py
│   └── renpy_game/          # User places Ren'Py games here (gitignored except .gitkeep)
│       ├── CampMourningWood-0.25.0.1-pc/
│       │   └── game/
│       │       ├── *.rpyc   # Compiled scripts (decompiled to *.rpy)
│       │       ├── archive.rpa # Extracted alongside
│       │       └── ...
│       └── sample_visual_novel/
│           └── game/
│               └── dialogue.rpy   # Sample decompiled file
```

## 🔧 Pipeline Overview

1. **Decompile** `.rpyc` files and extract `.rpa` archives using the `src/converter/decompile/` subpackage (writes a versionless `src/converter/config.json`).
2. **Introspect in the runtime** in `src/converter/compose/`. The injected probe
   resolves displayables through `_duplicate()`, walks displayable trees into
   normalized layer stacks, harvests `Show`/`Scene` combinations from
   `renpy.game.script.all_stmts`, collects runtime-backed character evidence,
   slices conditions by their dependencies, and deduplicates by
   `(canvas_size, normalized layer stack)` hash. It renders no pixels and emits
   one strict versionless runtime manifest.
3. **Route and render** unique stacks only. The single `capability` policy
   selects the deterministic router: Tier 1 composites supported integer
   geometry, crop/alpha/zoom and premultiplied/uint blends in numpy + Pillow,
   writes WebP, uses `ProcessPoolExecutor` with configured workers, and caches
   by stack hash. Tier 2 asks the targeted Ren'Py proof renderer for
   transforms/ATL, matrixcolor, movie, text, and Live2D. Anything else is
   reported as an unresolved stack, never guessed.
4. **Adopt composites** by verifying the manifest and publishing generated
   attribute-aware `DynamicDisplayable` lookup proxies in
   `game/zz_generated_composites.rpy` plus an adoption report in one
   compare-and-swap transaction. The proxies fall back to the original
   displayable, so dynamic image tags and attributes keep working; live `.rpy`
   lines are untouched and no `composite_id` is added.
5. **(Optional) Restore** modified `.rpy` and safe `*_ren.py` files using `src/converter/restore/`: archive members are restored in one journaled compare-and-swap transaction, while source-tree recovery uses staged, junction-safe directory publication.

All stages are config-driven via `src/converter/config.json`; none require a `--game` argument.

## 📚 Recent Additions

### Compose Subpackage (`src/converter/compose/`)

The compose subpackage is organized around a strict runtime manifest and a capability router:

- **`GameConfig` / `load_config`** — strict versionless config with the active script set, runtime executable/base, probe limits, the single `capability` policy, output format, workers/cache settings, and output/report paths. Obsolete fields are rejected, not aliased.
- **`character_map.json` / `character_map.py`** — editable curated identities for speakers with no runtime `Character` object, loaded strictly and recorded as provenance in the manifest.
- **`runtime_probe/`** — copies active scripts and required runtime files into a disposable workspace, injects the probe, resolves displayables, walks trees, harvests `Show`/`Scene` statements, character/speaker evidence, and condition dependencies, and emits one strict versionless manifest. No pixels are rendered in this phase.
- **`runtime_manifest/`** — strict versionless schema, reader, writer, and validator. IDs are stable and content-derived; there are no aliases, split bundles, or optional legacy sections.
- **`reachability/` / `resolution/`** — `Show`/`Scene` harvesting from `renpy.game.script.all_stmts`, condition dependency slicing, `_duplicate` resolution, displayable-tree walking, and deduplication by `(canvas_size, normalized layer stack)` hash.
- **`render/` / `recipes/`** — deterministic capability routing, the Tier 1 numpy/Pillow compositor (premultiplied/uint blending, integer offsets/crop/alpha/zoom, WebP, `ProcessPoolExecutor`, stack-hash cache), the Tier 2 targeted Ren'Py proof renderer, hashes, and canonical stack identity.
- **`Composer.compose()`** — runs introspection, routing, rendering, and publication. `--dry-run` performs no probe and writes no configured outputs; it reports cached versus unrendered unique stacks.
- **`Applier.apply()`** — verifies the manifest, then publishes attribute-aware generated `DynamicDisplayable` lookup proxies and an adoption report in one compare-and-swap transaction. Proxies fall back to the original displayable; live `.rpy` lines are untouched.
- **`review/` / `restore/`** — read-only manifest review and sibling game-folder restoration that keeps generated composites.

Publication rejects a third-party change observed by its expected-content
checks. Filesystem replacement is not a cross-platform compare-and-swap
primitive, so an uncooperating writer can still mutate a target in the final
interval between the last check and `os.replace`.

See `src/converter/compose/README.md` for full documentation.

### Decompile Subpackage (`src/converter/decompile/`)

New subpackage for handling Ren'Py script decompilation and RPA archive extraction:

- **`find_game_folder()`** - Locates the first `\game` folder under `src\renpy_game\`; `find_game_folders()` is a backward-compatible single-game wrapper
- **`get_game_folder_rel_path()` / `set_game_folder_rel_path()`** - Context-local path caching for other subpackages
- **`decompile_rpyc_files()` / `decompile_rpyc_file()`** - Decompile `.rpyc`/`.rpymc` scripts using rpa-toolkit
- **`extract_rpa_file()`** - Extract `.rpa` archives into a directory alongside the archive, preserving relative path structure
- **`prepare_game()`** - Canonical workflow: stage → extract → decompile → scan → write config, without modifying the source game
- **`process_all_games()`** - Backward-compatible wrapper that processes the first game found

Example extraction path structure:
```
.src\renpy_game\CampMourningWood-0.25.0.1-pc\
  └─ CampMourningWood-0.25.0.1-pc\game\
      ├─ archive.rpa          # Original file preserved
      ├─ archive/             # Extracted directory (named after .rpa stem)
      │  ├─ bgs/
      │  ├─ chars/
      │  ├─ gui/
      │  └─ xxx/
      ├─ audio/
      ├─ *.rpy                # Decompiled .rpy files
      └─ ...
```

### Package Management

- **rpa-toolkit** installed via: `uv add git+https://github.com/regiellis/rpa-toolkit.git@435f202e7cb9aeeaf6c006cf928d9661f8830e6e`
- Added to `pyproject.toml` dependencies
- Integrated with `mise` through `mise.toml` scripts section

## 🛠️ Usage Patterns

### Decompile Specific Files

```python
from rpatool import decompile_rpyc_file
from pathlib import Path

result = decompile_rpyc_file(
    Path("src/renpy_game/my_game/game/script.rpyc"),
    output_path=Path("src/renpy_game/my_game/game/script.rpy")
)
```

### Extract Specific .rpa

```python
from converter.decompile import extract_rpa_file
extract_rpa_file(Path("src/renpy_game/my_game/archive.rpa"))
# Extracted to: src/renpy_game/my_game/archive/
```

### Using Cached Path in Other Subpackages

```python
from converter.decompile import get_game_folder_rel_path, prepare_game

result = prepare_game()  # Stages the game and caches the path in this context
cached = get_game_folder_rel_path()
if cached:
    game_dir = f"src/{cached}"
    # Process files in game_dir
```

### Compose + Apply (via Python import)

```python
from converter.compose.config import load_config
from converter.compose.compose_pass import Composer
from converter.compose.apply_pass import Applier

config = load_config("src/converter/config.json")

# 1. Compose → introspect, route, render unique stacks, publish WebP + v2 manifest
manifest = Composer(config).compose(dry_run=False)

# 2. Apply → publish generated lookup proxies (live scripts are not edited)
result = Applier(config).apply()
```

## Testing

Run the automated suite with:

```bash
mise run test
```

CI runs the same pytest suite together with Ruff and mypy. Tests cover the
strict versionless manifest schema and validation, config parsing, the compose
contract (stack dedupe, capability routing, host compositing, character
associations, generated declarations, apply), decompile/config flow, path
safety, atomic publication, transactional restore, CLI behavior, and
operation-scoped module-state guards. Tests use
strict manifest fixtures and mocked boundaries; **no real Ren'Py runtime is
available in CI**, so there is no bootable end-to-end probe/render fixture.
Tests must not read or write `src/renpy_game/`.

## 🚧 Roadmap

- [x] **Add decompilation utilities** for `.rpyc`/`.rpa` extraction ✅
- [x] **Add compose/apply subpackage** for photoreal composites ✅
- [x] **Invert compose into runtime introspection + capability-based rendering** ✅
- [ ] Add a synthetic Ren'Py runtime fixture so Tier 2 rendering can be exercised in CI
- [ ] Integrate ComfyUI local API driver
- [ ] Provide example workflow JSON for ComfyUI
- [ ] Expand Modelfiles for additional context sizes and models
- [x] **Document CI/CD and testing setup** ✅

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to raise contributions and open pull requests. All changes must be made on a dedicated branch (Conventional Branch naming) and use Conventional Commits. Before opening a PR, run `mise run test`, `uv run ruff`, and `uv run mypy src/` and confirm all checks pass.

Feel free to open issues or contribute new profiles, Modelfiles, or pipeline steps.
