# Ren'Py Photoreal VN Converter

[![AI Ready](https://img.shields.io/badge/AI--Ready-yes-brightgreen?style=flat)](https://github.com/johnpapa/ai-ready)

This project is intended to be a toolkit to convert Ren'Py based games and visual novels from 2D format to photorealistic versions using local Ollama and free open-source models.

## 🎮 Features

- **Decompile** Ren'Py `.rpyc`/`.rpymc` scripts to readable `.rpy` source
- **Extract** Ren'Py `.rpa`/`.rpi` archive files into directory structures
- **Cache** game folder relative paths for use by other converter subpackages
- **Classify** image folders (`bg`, `gui`, `char`, `scene`) by folder name or Pillow color mode
- **Stage** games into a clean consolidated folder without touching the source game
- **Integrated** with `mise + uv` project management
- **Extracted files** preserved alongside `.rpa` files for easier path mapping
- **Agent** launch profiles for local Ollama and hosted NVIDIA models
- **Composite** Ren'Py execution-state rendering with normalized SQLite evidence ([guide](docs/COMPOSITE.md))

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

   This produces `src/converter/config.json` describing the staged game
   folder, source/runtime paths, and the active root script set.

## 📁 Project Structure

```
.
├── README.md                # this file
├── docs/
│   ├── COMPOSITE.md         # Composite generation + SQLite storage guide
│   └── codebase/            # Architecture, SQL tables, testing, and concerns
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
│   │   ├── config.json      # Decompile-generated game configuration
│   │   ├── py.typed
│   │   ├── utility/         # Immutable JSON helpers, safe-path rules, tqdm
│   │   ├── composite/       # Runtime composite generation + normalized SQLite storage
│   │   ├── decompile/       # Ren'Py decompile/extract subpackage
│   │   │   ├── config.py    # write_config, load_config
│   │   │   ├── discovery.py # Context-local game-folder discovery
│   │   │   ├── extract.py   # extract_rpa_file
│   │   │   ├── flow.py      # prepare_game, process_game, process_all_games
│   │   │   ├── restore.py   # restore_decompile (undo decompile outputs)
│   │   │   ├── scan.py
│   │   │   ├── staging.py
│   │   │   └── README.md    # This subpackage documentation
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

The decompile stage prepares the game; the downstream composite stage renders execution-grounded images and stores normalized evidence in SQLite:

1. **Find** the first `\game` folder under `src/renpy_game`.
2. **Stage** the relevant files (`.rpa`, `.rpyc`, `.rpymc`, `.rpy`, `_ren.py`)
   into a clean consolidated `src/renpy_game/game` folder. The source game is
   never modified.
3. **Extract** every `.rpa` alongside itself (`game/archive.rpa → game/archive/`).
4. **Decompile** every `.rpyc`/`.rpymc` into a sibling `.rpy`/`.rpym` using
   `rpa-toolkit`.
5. **Scan** the staged tree for source scripts, extracted archives, and image
   category folders.
6. **Write** `src/converter/config.json` atomically with the game folder,
   source/runtime paths, active root script set, and output/report directories.
7. **Generate composites** with `mise run composite`, preserving native Ren'Py
   behavior for interactions, missing art, conflicts, and unsupported states.
8. **Query normalized evidence** in `composites/reports/matrix.sqlite`; see the
   [Composite and SQLite guide](docs/COMPOSITE.md).

All stages are config-driven via `src/converter/config.json`; none require a
`--game` argument.

## 📚 Recent Additions

### Composite Subpackage (`src/converter/composite/`)

Runtime-first composite generation with Ren'Py execution witnesses, ordered visual fingerprints, integrity/native-fallback policy, resumable NDJSON ingestion, and normalized SQLite storage. Schema v6 stores dispatch lists and aliases once per definition instead of repeating them in every usage.

- [Composite and SQLite guide](docs/COMPOSITE.md)
- [Full architecture and SQL table guide](docs/codebase/ARCHITECTURE.md)
- [Generation/resume usage](src/converter/composite/README.md)

### Decompile Subpackage (`src/converter/decompile/`)

Subpackage for handling Ren'Py script decompilation and RPA archive extraction:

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

## Testing

Run the automated suite with:

```bash
mise run test
mise run test-integration  # opt-in real Ren'Py engine tests
```

CI runs the same pytest suite together with Ruff and mypy. Tests cover
composite planning/rendering/storage/application, decompile/config flow, archive
extraction, staging, discovery, path safety, CLI behavior, and module-state
guards. Host tests primarily use temporary synthetic fixtures; opt-in
engine-backed tests use the staged Ren'Py runtime and disposable projects. See
[testing patterns](docs/codebase/TESTING.md).

## 🚧 Roadmap

- [x] **Add decompilation utilities** for `.rpyc`/`.rpa` extraction ✅
- [ ] Rebuild the photoreal conversion pipeline on top of the decompile stage
- [ ] Integrate ComfyUI local API driver
- [ ] Provide example workflow JSON for ComfyUI
- [ ] Expand Modelfiles for additional context sizes and models
- [x] **Document CI/CD and testing setup** ✅

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to raise contributions and open pull requests. All changes must be made on a dedicated branch (Conventional Branch naming) and use Conventional Commits. Before opening a PR, run `mise run test`, `uv run ruff`, and `uv run mypy src/` and confirm all checks pass.

Feel free to open issues or contribute new profiles, Modelfiles, or pipeline steps.
