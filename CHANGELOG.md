# Changelog

All notable changes to the Ren'Py Photoreal VN Converter are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this project adheres
to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0-decompile] - 2026-11-30

> **Current-state note:** the converter is currently a decompile-stage
> toolkit. `python -m converter.decompile` (or `mise run decompile`) finds the
> first `game` folder under `src/renpy_game`, stages the relevant files into
> `src/renpy_game/game`, extracts every `.rpa` alongside itself, decompiles
> every `.rpyc`/`.rpymc` into a sibling readable script, scans the staged tree
> for source scripts and image categories, and writes
> `src/converter/config.json` atomically. The source game is never modified.
> The generated config carries exactly nine keys: `game_folder`, `source_path`,
> `runtime_base`, `runtime_executable`, `runtime_version`, `launcher_name`,
> `active_script_set`, `output_dir`, and `report_dir`.
> The photoreal conversion pipeline has been removed and is expected to be
> rebuilt on top of the decompile stage.

### Added

- `docs/codebase/` — codebase knowledge documentation (stack, structure, architecture, conventions, integrations, testing, concerns).
- `.github/copilot-instructions.md` — pointer to `AGENTS.md`.
- `.github/agents/spec-conformance.agent.md` and `.github/agents/blast-radius.agent.md` — reviewer agents.
- `.github/workflows/ci.yml` — ruff + mypy checks on pull requests and pushes.
- `.github/ISSUE_TEMPLATE/` — bug report and feature request forms.
- `.github/PULL_REQUEST_TEMPLATE.md` — pull request template.

### Changed

- Decompile/fix: clean now removes generated `.rpym` files that have a `.rpymc` sibling and prunes empty directories under the game folder. Source files such as `tl/None/common.rpymc` are preserved, so `tl/None` remains while it still contains compiled translation data.
- Decompile/config: the generated `src/converter/config.json` now contains exactly the nine documented keys. Compose-only fields (`probe`, `render`, `determinism_profiles`, `active_determinism_profile`, `runtime_manifest_path`, `character_manifest_path`, `declaration_path`, `report_path`) and `source_game` are no longer written or carried forward; `runtime_version`, `launcher_name`, `output_dir`, and `report_dir` are preserved from the previous config.
- Decompile/flow: the interactive follow-up no longer offers to launch the compose menu; the flow ends with a completion panel.
- Converter/utility: `converter.utility` now exports only what the decompile stage needs — tqdm progress reporting, the immutable-JSON helpers, and the portable safe-path rules.
- Documentation: README, decompile README, codebase docs, and this changelog now describe the decompile-only scope.

### Removed

- The compose package (`src/converter/compose/`) and its README: runtime introspection, reachability/resolution, the capability router, host and Ren'Py renderers, recipe generation, the apply pass, and the read-only review flow.
- `src/converter/pipeline.py` — the staged decompile → compose orchestration.
- `src/converter/restore/` — journaled archive and staged source-tree restoration for compose-modified scripts. The decompile stage keeps its own `restore_decompile`.
- Compose-only utility modules: `atomic.py`, `game_scripts.py`, `manifest_bundle.py`, and `manifest_paths.py`.
- Compose-only tests: AST harvest, character manifest, character map, expression adoption, merge groups, pipeline, restore transaction, runtime manifest contract, runtime pipeline contract, and script patch. The shared `tests/conftest.py` went with them.
- `docs/plans/compose-optimization-v2.md` — the superseded optimization plan.
- The `compose` mise task and the `converter.compose` / `converter.pipeline` CLI entry points.
- `numpy` as a production dependency; it was only used by the host compositor. Pillow remains for decompile image classification.

### Fixed

- Agent launcher: `Ctrl+C` no longer leaves the terminal (or VS Code) unresponsive when OpenCode's TUI ignores it or dies in raw console mode; the launcher stops the process tree and restores console input mode.

### Known limitations

- The photoreal conversion pipeline is not implemented; the project currently stops at the decompile stage.
- No real Ren'Py game is available in CI; tests use synthetic archives and mocked boundaries, with no end-to-end decompile fixture.

[Unreleased]: https://github.com/Bhan1709/renpy-photoreal-convertor/compare/v0.1.0-decompile...HEAD
[0.1.0-decompile]: https://github.com/Bhan1709/renpy-photoreal-convertor/releases/tag/v0.1.0-decompile

