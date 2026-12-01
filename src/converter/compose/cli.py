"""CLI for the runtime-backed compose pipeline.

Usage::

    python -m converter.compose              # interactive menu
    python -m converter.compose compose [--dry-run]
    python -m converter.compose probe
    python -m converter.compose verify
    python -m converter.compose apply
    python -m converter.compose review
    python -m converter.compose restore

Dry runs never launch the runtime probe; they only discover candidates and
inspect the render cache.  They never publish outputs or touch live scripts.
"""

from __future__ import annotations

import sys
from contextlib import ExitStack
from pathlib import Path
from types import TracebackType
from typing import Any, Self, cast

import typer
from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from cli import (
    CYAN,
    MAUVE,
    SLATE,
    Choice,
    command,
    confirm,
    console,
    counted,
    create_app,
    error,
    info,
    is_interactive,
    kv,
    print_panel,
    progress_bar,
    rule,
    select,
    success,
    warning,
)

from ..decompile.constants import CONFIG_PATH, GAME_FOLDER
from ..restore import restore_compose_from_source
from .apply_pass import Applier
from .compose_pass import (
    Composer,
    DryRunReport,
    VerificationResult,
    clean_generated_output,
    clean_generated_output_dir,
    verify_runtime_manifest,
)
from .config import PROJECT_ROOT, GameConfig, load_config
from .errors import (
    ApplyError,
    ComposeError,
    ConfigError,
    ManifestError,
    RuntimeProbeError,
    VerificationError,
)
from .manifest import load_runtime_manifest
from .reachability import collect_store_defaults
from .review import review as review_manifest
from .runtime_manifest.schema import CandidateRecord, RuntimeManifest
from .runtime_probe import ProbeRequest, run_probe

app = create_app(
    "Create, verify, review, and apply photoreal composites.",
    invoke_without_command=True,
)


# --------------------------------------------------------------------------- #
# Shared operations                                                            #
# --------------------------------------------------------------------------- #


class ComposeProgressDisplay:
    """Turn compose stage events into stage-specific progress bars.

    The runtime probe publishes checkpointed progress as it extracts the graph,
    renders proofs, replays usages, and validates bindings, so it gets a real
    progress bar too.  Rendering uses the same display with a recipe count.
    Both are suppressed outside an interactive terminal.
    """

    def __init__(self) -> None:
        self._stack = ExitStack()
        self._stage: str | None = None
        self._bar: Any | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __call__(self, stage: str, completed: int, total: int) -> None:
        if not is_interactive():
            return
        if stage != self._stage:
            self._close_stage()
            self._stage = stage
            if stage in {"probe", "render"} and total > 0:
                description = (
                    "Probing Ren'Py runtime"
                    if stage == "probe"
                    else "Rendering composites"
                )
                unit = "step" if stage == "probe" else "recipe"
                self._bar = self._stack.enter_context(
                    progress_bar(
                        total=total,
                        desc=description,
                        unit=unit,
                    )
                )
        if stage in {"probe", "render"} and self._bar is not None:
            current = getattr(self._bar, "n", 0)
            self._bar.update(max(0, completed - current))
        if completed >= total:
            self._close_stage()

    def close(self) -> None:
        """Close any active spinner or progress bar."""
        self._close_stage()
        self._stack.close()

    def _close_stage(self) -> None:
        self._bar = None
        self._stage = None
        self._stack.close()


def load_game_config(config_path: Path) -> GameConfig | None:
    """Load a :class:`GameConfig`, printing a friendly error on failure."""
    try:
        return load_config(config_path)
    except (OSError, ConfigError) as exc:
        error(f"Could not load the game configuration from {config_path}.\n{exc}")
        info("Run 'mise run decompile' first to create it.")
        return None


def compose_game(
    config: GameConfig,
    *,
    dry_run: bool = False,
    clean: bool = False,
    clean_cache: bool = False,
) -> RuntimeManifest | DryRunReport:
    """Run probe-free planning or full resolution, rendering, and publication."""
    rule("Creating composites")
    if dry_run:
        info("Dry run: inspecting candidates and the render cache only.")
    with ComposeProgressDisplay() as display:
        result = Composer(config).compose(
            dry_run=dry_run,
            clean_output=clean,
            clean_cache=clean_cache,
            progress=display,
        )
    if dry_run:
        report = cast(DryRunReport, result)
        info(
            f"Dry run found {counted(len(report.candidates), 'candidate')}: "
            f"{counted(len(report.cached_stacks), 'cached stack')} and "
            f"{counted(len(report.unrendered_stacks), 'unrendered stack')}. "
            "No configured output was written."
        )
        return report
    manifest = cast(RuntimeManifest, result)
    declaration_count = sum(
        1
        for recipe in manifest.recipes
        if recipe.renderer in {"pillow", "renpy"} and recipe.declaration_name
    )
    success(
        f"Created {counted(len(manifest.recipes), 'recipe')} and "
        f"{counted(declaration_count, 'generated declaration')}."
    )
    manifest_determinism = getattr(manifest, "determinism", None)
    recorded_mode = (
        cast(Any, manifest_determinism).get("validation_mode")
        if hasattr(manifest_determinism, "get")
        else None
    )
    validation_mode = recorded_mode or getattr(config, "validation_mode", "validate")
    info(f"Validation mode: {validation_mode}; outcome counts are in the report.")
    if isinstance(config, GameConfig):
        paths = config.resolved_paths()
        kv("Manifest", str(paths["manifest_path"]))
        kv("Character manifest", str(paths["character_manifest_path"]))
        kv("Report", str(paths["report_path"]))
    return manifest


def probe_game(config: GameConfig, *, publish: bool = True) -> RuntimeManifest:
    """Run the runtime probe and optionally publish its manifest."""
    rule("Probing Ren'Py runtime")
    paths = config.resolved_paths()
    # Runtime AST harvesting from all_stmts is authoritative; host-side
    # global permutations are only used by the probe-free preview.
    candidates: tuple[CandidateRecord, ...] = ()
    request = ProbeRequest(
        game_base=config.runtime_base,
        game_dir=config.game_root,
        manifest_path=paths["manifest_path"] if publish else None,
        character_manifest_path=(
            paths["character_manifest_path"] if publish else None
        ),
        workspace_root=config.probe_workspace_root,
        python_executable=config.runtime_executable,
        launcher_name=config.launcher_name,
        timeout_seconds=config.probe_timeout_seconds,
        max_usages=config.probe_max_usages,
        max_candidates=config.probe_max_candidates,
        max_output_bytes=config.probe_max_output_bytes,
        script_play_audit=config.probe_script_play_audit,
        script_play_audit_max_statements=(
            config.probe_script_play_audit_max_statements
        ),
        determinism=dict(config.determinism),
        active_script_set=config.active_script_set,
        candidates=candidates,
        strict_proofs=config.strict_proofs,
        renderer_policy=config.renderer_policy,
        validation_mode=config.validation_mode,
        character_map=config.character_map_payload(),
        store_defaults=collect_store_defaults(
            config.active_script_set,
            config.game_root,
        ),
    )
    with ComposeProgressDisplay() as display:
        manifest = run_probe(request, progress=display)
    success(
        f"Probed {counted(len(manifest.images), 'image')}, "
        f"{counted(len(manifest.screens), 'screen')}, and "
        f"{counted(len(manifest.usages), 'usage')}."
    )
    if publish:
        kv("Manifest", str(paths["manifest_path"]))
        kv("Character manifest", str(paths["character_manifest_path"]))
    return manifest


def verify_game(config: GameConfig) -> VerificationResult:
    """Verify the published runtime manifest against the live source tree."""
    rule("Verifying runtime manifest")
    manifest = load_runtime_manifest(config.resolved_paths()["manifest_path"])
    result = verify_runtime_manifest(manifest, config)
    if result.ok:
        success("Runtime manifest verification passed.")
    else:
        warning(
            f"Runtime manifest verification failed with "
            f"{counted(len(result.diagnostics), 'diagnostic')}."
        )
        for diagnostic in result.diagnostics:
            console.print(f"  - {diagnostic}")
    if result.advisories:
        warning(
            f"Runtime manifest verification reported "
            f"{counted(len(result.advisories), 'advisory')}."
        )
        for advisory in result.advisories:
            console.print(f"  - {advisory}")
    return result


def apply_game(config: GameConfig) -> int:
    """Publish verified generated declarations and patch expression show operands."""
    try:
        result = Applier(config).apply()
    except (ApplyError, VerificationError, OSError) as exc:
        error(f"Apply failed: {exc}")
        return 1
    rule("Applying generated declarations")
    kv("Declaration", str(result.declaration_path))
    kv("SHA-256", result.declaration_sha256)
    success(f"Published {counted(result.recipe_count, 'generated image')}.")
    if result.patched_statements:
        kv(
            "Patched statements",
            counted(len(result.patched_statements), "expression operand"),
        )
    if result.merged_statements:
        kv(
            "Merged statements",
            counted(len(result.merged_statements), "merged overlay statement"),
        )
    return 0


def restore_game(config_path: Path, *, dry_run: bool) -> int:
    """Restore the live game folder from the original source, keeping output."""
    rule("Restoring game files from source")
    kv("Config", str(config_path))
    try:
        results = restore_compose_from_source(config_path, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        error(f"Restore failed: {exc}")
        return 1
    if not results:
        info("No files needed restoring.")
        return 0
    for path, status in sorted(results.items()):
        console.print(f"  [{status}] {path}")
    if dry_run:
        info("Dry run: no files were changed.")
    else:
        success("Game files restored from source. Generated composites were kept.")
    return 0


def print_review_instructions(config: GameConfig, config_path: Path) -> None:
    """Print the read-only runtime-manifest review summary."""
    del config_path
    summary = Table.grid(expand=False, padding=(0, 2))
    summary.add_column(style=SLATE, no_wrap=True)
    summary.add_column(style=CYAN, overflow="fold")
    paths = config.resolved_paths()
    summary.add_row(Text("Manifest"), Text(str(paths["manifest_path"])))
    summary.add_row(
        Text("Character manifest"), Text(str(paths["character_manifest_path"]))
    )
    summary.add_row(Text("Report"), Text(str(paths["report_path"])))
    summary.add_row(
        Text("Apply command"), Text("python -m converter.compose apply")
    )
    content: list[RenderableType] = [
        Text("Runtime manifest review", style="bold"),
        summary,
        Text(""),
        Text(
            "Unproven candidates remain passthroughs. Generated declarations "
            "override original image names and never add composite_id."
        ),
    ]
    print_panel(Group(*content), title="Review", style=MAUVE)


# --------------------------------------------------------------------------- #
# Commands                                                                     #
# --------------------------------------------------------------------------- #


def _require_config(config_path: Path) -> GameConfig | None:
    if not config_path.is_file():
        info(f"No game configuration was found at {config_path}.")
        command("mise run decompile")
        return None
    return load_game_config(config_path)


def _clean_compose_output(config_path: Path) -> None:
    """Clean generated compose output, even when config.json is unavailable."""

    if config_path.is_file():
        loaded = load_game_config(config_path)
        if loaded is not None:
            clean_generated_output(loaded)
            return
        info(
            "The game configuration could not be loaded; using the default "
            "compose output folder."
        )
    clean_generated_output_dir(PROJECT_ROOT / GAME_FOLDER, preserve_cache=True)


def _compose_menu(config_path: Path) -> int:
    """Run the interactive menu used by the decompile flow handoff."""

    if not is_interactive():
        info(
            "No interactive terminal detected. "
            "Run 'python -m converter.compose compose' when ready."
        )
        return 0

    choice = select(
        "Compose menu",
        choices=[
            Choice(
                title="Compose (probe, render, publish)",
                value="compose",
                shortcut_key="c",
            ),
            Choice(
                title="Clean + compose",
                value="clean",
                shortcut_key="l",
            ),
            Choice(
                title="Clean generated compose output",
                value="clean-output",
                shortcut_key="o",
            ),
            Choice(
                title="Review runtime manifest",
                value="review",
                shortcut_key="r",
            ),
            Choice(
                title="Verify manifest",
                value="verify",
                shortcut_key="v",
            ),
            Choice(
                title="Apply generated declarations",
                value="apply",
                shortcut_key="a",
            ),
            Choice(
                title="Restore live game folder",
                value="restore",
                shortcut_key="t",
            ),
            Choice(title="Exit", value="quit", shortcut_key="x"),
        ],
        default="compose",
        use_shortcuts=True,
    )
    if choice is None or choice == "quit":
        info("Exiting the compose menu.")
        return 0

    if choice == "apply" and not confirm(
        "Apply generated declarations to the live game folder?", default=False
    ):
        return 0
    if choice == "restore" and not confirm(
        "Restore the live game folder from the original source?", default=False
    ):
        return 0
    if choice == "clean-output" and not confirm(
        "Remove generated compose output without touching live scripts?", default=False
    ):
        return 0

    if choice == "clean-output":
        try:
            _clean_compose_output(config_path)
        except Exception as exc:  # noqa: BLE001
            error(f"{choice} failed: {exc}")
            return 1
        success("Generated compose output removed; render cache preserved.")
        return 0

    loaded = _require_config(config_path)
    if loaded is None:
        return 1

    try:
        if choice in {"compose", "clean"}:
            compose_game(
                loaded,
                dry_run=False,
                clean=choice == "clean",
            )
            print_review_instructions(loaded, config_path)
            return 0
        if choice == "review":
            return review_manifest(config_path)
        if choice == "verify":
            return 0 if verify_game(loaded).ok else 1
        if choice == "apply":
            return apply_game(loaded)
        if choice == "restore":
            return restore_game(config_path, dry_run=False)
    except Exception as exc:  # noqa: BLE001
        error(f"{choice} failed: {exc}")
        return 1
    return 2


@app.callback()
def _compose_root(
    ctx: typer.Context,
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
) -> None:
    """Open the interactive menu when no compose subcommand is given."""

    ctx.ensure_object(dict)["config"] = config
    if ctx.invoked_subcommand is not None:
        return
    raise typer.Exit(_compose_menu(config))


@app.command()
def compose(
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
    dry_run: bool = typer.Option(False, "--dry-run"),
    clean: bool = typer.Option(False, "--clean"),
    clean_cache: bool = typer.Option(
        False,
        "--clean-cache",
        help="Delete the render cache as well; --clean keeps it by default.",
    ),
) -> None:
    """Probe, render, and publish composites."""
    loaded = _require_config(config)
    if loaded is None:
        raise typer.Exit(1)
    try:
        compose_game(
            loaded,
            dry_run=dry_run,
            clean=clean,
            clean_cache=clean_cache,
        )
    except (ComposeError, RuntimeProbeError, ManifestError) as exc:
        error(f"Compose failed: {exc}")
        raise typer.Exit(1) from exc
    if dry_run:
        raise typer.Exit(0)
    print_review_instructions(loaded, config)
    raise typer.Exit(0)


@app.command()
def probe(
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Run the runtime probe and publish only the runtime manifest."""
    loaded = _require_config(config)
    if loaded is None:
        raise typer.Exit(1)
    try:
        probe_game(loaded, publish=not dry_run)
    except (ComposeError, RuntimeProbeError, ManifestError) as exc:
        error(f"Probe failed: {exc}")
        raise typer.Exit(1) from exc
    raise typer.Exit(0)


@app.command()
def verify(
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
) -> None:
    """Verify a runtime manifest against source hashes and proofs."""
    loaded = _require_config(config)
    if loaded is None:
        raise typer.Exit(1)
    try:
        result = verify_game(loaded)
    except (ComposeError, ManifestError) as exc:
        error(f"Verify failed: {exc}")
        raise typer.Exit(1) from exc
    raise typer.Exit(0 if result.ok else 1)


@app.command()
def apply(
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
) -> None:
    """Publish verified generated declarations into the live game folder."""
    loaded = _require_config(config)
    if loaded is None:
        raise typer.Exit(1)
    raise typer.Exit(apply_game(loaded))


@app.command()
def review(
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
) -> None:
    """Print the read-only runtime-manifest review report."""
    loaded = _require_config(config)
    if loaded is None:
        raise typer.Exit(1)
    raise typer.Exit(review_manifest(config))


@app.command()
def restore(
    config: Path = typer.Option(CONFIG_PATH, "--config"),  # noqa: B008
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Restore the live game folder from the original source."""
    raise typer.Exit(restore_game(config, dry_run=dry_run))


def run_action(action: str, config_path: Path, *, dry_run: bool = False) -> int:
    """Compatibility entry point for callers that used positional actions."""
    loaded = _require_config(config_path)
    if loaded is None:
        return 1
    normalized = action.strip().lower()
    try:
        if normalized == "compose":
            compose_game(loaded, dry_run=dry_run)
            return 0
        if normalized == "probe":
            probe_game(loaded, publish=not dry_run)
            return 0
        if normalized == "verify":
            return 0 if verify_game(loaded).ok else 1
        if normalized == "apply":
            return apply_game(loaded)
        if normalized == "review":
            return review_manifest(config_path)
        if normalized == "restore":
            return restore_game(config_path, dry_run=dry_run)
    except ComposeError as exc:
        error(f"{normalized} failed: {exc}")
        return 1
    error(f"Unknown action: {action}")
    return 2


if __name__ == "__main__":
    sys.exit(app())
