"""CLI entry point for composite generation."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import typer

from cli import (
    Choice,
    confirm,
    console,
    error,
    info,
    is_interactive,
    kv,
    loading,
    rule,
    select,
    success,
    warning,
)

from .generator import CompositeGenerator
from .gui_filter import GUI_FILTER_MODES
from .runtime_export import DEFAULT_TIMEOUT_S
from .workflow import clean_generated, print_run_review, replay_sources

app = typer.Typer(add_completion=False, help="Generate composites/sprites from staged Ren'Py game scripts.")


@app.command()
def main(
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to src/converter/config.json"),  # noqa: B008
    runtime_probe: bool = typer.Option(False, "--runtime-probe", help="Run optional Ren'Py runtime probe for image introspection."),
    output_format: str = typer.Option("webp", "--format", help="Output image format: webp (default) or png."),
    clean: bool = typer.Option(True, "--clean/--no-clean", help="Remove previous composite output/report directories before generating (default on)."),
    mode: str = typer.Option(
        "both",
        "--mode",
        help="Generation mode: both (runtime render + manifests, default), introspect (runtime shard), static (parser fallback).",
    ),
    workers: int = typer.Option(
        16,
        "--workers",
        help="Render process pool size (per-sprite decode-once, memory compositing). "
        "Benchmarked on the reference machine: 8 workers 131 ms/state, 12 -> 102, "
        "16 -> 97 (memory-bandwidth capped; 16 is the measured best).",
    ),
    playthrough: bool = typer.Option(
        True,
        "--playthrough/--no-playthrough",
        help="Interactive playthrough capture alongside init-time resolution (default on).",
    ),
    playthrough_strict: bool = typer.Option(
        False,
        "--playthrough-strict/--no-playthrough-strict",
        help=(
            "Fail the run (exit 1) when the requested playthrough capture "
            "did not complete, instead of warning and continuing."
        ),
    ),
    max_interactions: int = typer.Option(20000, "--max-interactions", help="Playthrough interaction budget."),
    playtime: float = typer.Option(1500, "--playtime", help="Playthrough wall-clock budget in seconds."),
    target_labels: list[str] = typer.Option(  # noqa: B008
        [],
        "--target-label",
        help="Optional label to witness; repeat for independent full-store captures.",
    ),
    target_assignments: list[str] = typer.Option(  # noqa: B008
        [],
        "--target-set",
        help=(
            "Per-target store precondition, LABEL:NAME=JSON_VALUE; repeat as "
            "needed. Applied after game defaults, before the target label, and "
            "recorded in the witness shard. Example: q21Skip1:reformPoints=150"
        ),
    ),
    playthrough_shards: list[Path] = typer.Option(  # noqa: B008
        [],
        "--playthrough-shard",
        help=(
            "Merge an existing playthrough NDJSON witness into the composites; "
            "repeat as needed. Useful to resume rendering without recapture."
        ),
    ),
    quality: int = typer.Option(
        75,
        "--quality",
        help="WebP quality for the output profile (default 75, fast).",
    ),
    effort: int = typer.Option(
        0,
        "--effort",
        help="WebP encoder effort 0-6 (default 0, fast).",
    ),
    enumerate_unobserved: bool = typer.Option(
        False,
        "--enumerate-unobserved",
        help=(
            "Also render combinations no execution path produces "
            "(per-group singletons + pairwise sweeps, tagged "
            "unobserved-constructible). Off by default."
        ),
    ),
    gui_filter: str = typer.Option(
        "all",
        "--gui-filter",
        help=(
            "GUI/UI filtering mode: all (assets + GUI-only image composites, "
            "default), assets (standard + GUI-only screens with no story "
            "actions), standard (engine + canonical Ren'Py GUI names), "
            "engine (Ren'Py common screens), off (classify only). Filtered "
            "composites stay in the manifest with status 'filtered'."
        ),
    ),
    bench: int = typer.Option(
        0,
        "--bench",
        help="Render only the N heaviest sprites with per-stage timing (measurement harness).",
    ),
    introspect_timeout: float = typer.Option(
        DEFAULT_TIMEOUT_S,
        "--introspect-timeout",
        help="Subprocess timeout for one introspection run in seconds. Must exceed the "
        "hook's internal budgets (walk + state resolution + screens), which are derived "
        "from this value. Defaults to runtime_export.DEFAULT_TIMEOUT_S.",
    ),
    introspection_shard: Path | None = typer.Option(  # noqa: B008
        None,
        "--introspection-shard",
        help=(
            "Reuse a trusted introspection NDJSON shard instead of launching "
            "the Ren'Py walk. The shard is content-staged before --clean; its "
            "coverage limits remain explicit. Use only when the game and "
            "exploration model match."
        ),
    ),
    export_json: bool = typer.Option(
        False,
        "--export-json/--no-export-json",
        help="Write legacy JSON manifests/reports for inspection (default off; SQLite is authoritative).",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help="Replay the current run's preserved introspection and witness shards.",
    ),
    review: bool = typer.Option(
        False,
        "--review",
        help="Review errors, associations, and usage gaps without generating.",
    ),
    clean_only: bool = typer.Option(
        False,
        "--clean-only",
        help="Remove generated composites/reports without generating.",
    ),
    cold: bool = typer.Option(
        False,
        "--cold",
        help="Also remove composite-cache before generating (cannot be combined with --resume).",
    ),
    allow_static_fallback: bool = typer.Option(
        False,
        "--allow-static-fallback/--no-allow-static-fallback",
        help=(
            "Permit the old static parser pipeline when the runtime worker fails. "
            "Default off: a runtime failure is loud (exit 1) instead of silently "
            "producing unfaithful static output."
        ),
    ),
) -> None:
    try:
        if len(sys.argv) == 1 and is_interactive():
            raise typer.Exit(_interactive(config))
        if resume and cold:
            raise typer.BadParameter("--resume and --cold cannot be used together")
        if resume and (introspection_shard is not None or playthrough_shards):
            raise typer.BadParameter(
                "--resume supplies preserved shards; do not also pass shard options"
            )
        if cold and (introspection_shard is not None or playthrough_shards):
            raise typer.BadParameter("--cold does not reuse evidence shards")
        if review and clean_only:
            raise typer.BadParameter("--review and --clean-only cannot be used together")
        gen = CompositeGenerator.from_config(config)
        if review:
            print_run_review(gen.config.report_dir / "matrix.sqlite")
            return
        if clean_only:
            removed = clean_generated(gen.config, include_cache=cold)
            if removed:
                success(f"Removed {len(removed)} generated location(s)")
                for path in removed:
                    info(str(path))
            else:
                info("No generated composite output needed cleaning")
            return
        if cold:
            clean_generated(gen.config, include_cache=True)
            info("Removed previous composite outputs/reports and cold-run caches")
        if resume:
            preserved = replay_sources(gen.config)
            introspection_shard = preserved.introspection_shard
            playthrough_shards = list(preserved.playthrough_shards)
            playthrough = False
            info(
                f"Resume mode: replaying {len(playthrough_shards)} preserved witness shard(s); "
                "no new playthrough capture"
            )
        elif cold:
            info("Cold mode: generating without previous outputs or caches")
        else:
            info("Warm mode: reusing compatible caches and captured evidence")
        if gui_filter not in GUI_FILTER_MODES:
            error("--gui-filter must be one of: " + ", ".join(GUI_FILTER_MODES))
            raise typer.Exit(code=2)
        target_stores = _parse_target_assignments(target_assignments)
        if introspection_shard is not None and mode != "both":
            error("--introspection-shard requires --mode both")
            raise typer.Exit(code=2)
        if mode == "introspect":
            _run_introspection(
                gen, enumerate_unobserved=enumerate_unobserved, timeout=introspect_timeout
            )
            return
        if mode not in ("static", "both"):
            error("--mode must be one of: static, introspect, both")
            raise typer.Exit(code=2)
        summary = gen.run(
            mode=mode,
            runtime_probe=runtime_probe,
            output_format=output_format,
            clean=clean,
            introspect_timeout=introspect_timeout,
            workers=workers,
            playthrough=playthrough,
            playthrough_strict=playthrough_strict,
            max_interactions=max_interactions,
            playthrough_timeout=playtime,
            playthrough_targets=tuple(target_labels or ()) or None,
            playthrough_target_stores=target_stores,
            playthrough_shards=tuple(playthrough_shards or ()),
            quality=quality,
            effort=effort,
            enumerate_unobserved=enumerate_unobserved,
            bench=bench,
            allow_static_fallback=allow_static_fallback,
            gui_filter=gui_filter,
            introspection_shard=introspection_shard,
            export_json=export_json,
        )
        if summary.get("engine") == "runtime-bench":
            _print_bench(summary)
            return
        if summary.get("composites_errored") or summary.get("engine") == "runtime-failed":
            raise typer.Exit(code=1)
        if summary.get("playthrough_strict_failed"):
            raise typer.Exit(code=1)
    except typer.Exit:
        # Deliberate exits (e.g. known missing-art errors) carry no message;
        # re-raise as-is instead of printing an empty [ERROR] line.
        raise
    except Exception as exc:
        error(str(exc))
        raise typer.Exit(code=1) from exc


def _generation_exit_code(summary: dict[str, Any]) -> int:
    if summary.get("engine") == "runtime-bench":
        _print_bench(summary)
        return 0
    if summary.get("composites_errored") or summary.get("engine") == "runtime-failed":
        return 1
    return int(bool(summary.get("playthrough_strict_failed")))


def _interactive(config: Path | None) -> int:
    """Task-oriented menu matching the decompile CLI's interaction style."""
    gen = CompositeGenerator.from_config(config)
    rule("Composite")
    choice = select(
        "Choose an action",
        choices=[
            Choice(
                title="Resume/replay preserved evidence (fast)",
                value="resume",
                shortcut_key="r",
            ),
            Choice(title="Generate with current caches", value="warm", shortcut_key="w"),
            Choice(title="Review latest run", value="review", shortcut_key="v"),
            Choice(
                title="Clean outputs and caches, then cold regenerate",
                value="cold",
                shortcut_key="c",
            ),
            Choice(title="Clean generated outputs only", value="clean", shortcut_key="d"),
            Choice(title="Exit", value="quit", shortcut_key="x"),
        ],
        default="resume",
        use_shortcuts=True,
    )
    if choice is None or choice == "quit":
        info("Cancelled. No composite action was started.")
        return 0
    if choice == "review":
        print_run_review(gen.config.report_dir / "matrix.sqlite")
        return 0
    if choice == "clean":
        approved = confirm(
            "Remove generated composites and reports (caches will be kept)?",
            default=False,
        )
        if not approved:
            info("Cancelled. No generated files were removed.")
            return 0
        removed = clean_generated(gen.config)
        success(f"Removed {len(removed)} generated location(s)")
        return 0

    gui_filter = select(
        "GUI filtering mode",
        choices=list(GUI_FILTER_MODES),
        default="all",
    )
    if gui_filter is None:
        info("Cancelled. No composite action was started.")
        return 0
    if choice == "cold":
        approved = confirm(
            "Remove generated composites/reports AND all cold-run caches?",
            default=False,
        )
        if not approved:
            info("Cancelled. No generated files or caches were removed.")
            return 0
        clean_generated(gen.config, include_cache=True)

    introspection_shard = None
    witnesses: tuple[Path, ...] = ()
    if choice == "resume":
        preserved = replay_sources(gen.config)
        introspection_shard = preserved.introspection_shard
        witnesses = preserved.playthrough_shards
    info(
        f"Starting {choice} generation with GUI filter '{gui_filter}'"
        + (f" and {len(witnesses)} preserved witness shard(s)" if choice == "resume" else "")
    )
    summary = gen.run(
        mode="both",
        clean=True,
        workers=16,
        playthrough=choice != "resume",
        playthrough_shards=witnesses,
        gui_filter=gui_filter,
        introspection_shard=introspection_shard,
        export_json=False,
    )
    return _generation_exit_code(summary)


def _parse_target_assignments(
    assignments: list[str],
) -> dict[str, dict[str, Any]]:
    """Parse repeated ``LABEL:NAME=JSON_VALUE`` target preconditions."""
    parsed: dict[str, dict[str, Any]] = {}
    for assignment in assignments:
        label, sep, remainder = assignment.strip().partition(":")
        if not sep or not label.strip() or not remainder:
            raise ValueError(
                f"--target-set must be LABEL:NAME=JSON_VALUE, got {assignment!r}"
            )
        name, equals, raw_value = remainder.partition("=")
        if not equals or not name.strip():
            raise ValueError(
                f"--target-set must be LABEL:NAME=JSON_VALUE, got {assignment!r}"
            )
        try:
            value = json.loads(raw_value)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"--target-set value must be valid JSON ({assignment!r}): {exc.msg}"
            ) from exc
        parsed.setdefault(label.strip(), {})[name.strip()] = value
    return parsed


def _print_bench(summary: dict) -> None:
    """Print the --bench per-stage timing table (Phase 0 measurement)."""
    rule("Render benchmark (heaviest sprites)")
    kv("WebP profile", str(summary.get("webp_profile")))
    for row in summary.get("bench", []):
        kv(
            row["sprite"],
            (
                f"{row['states']} states / {row['layers']} layers / "
                f"{row['placements']} placements | wall {row['wall_s']:.2f}s "
                f"(decode {row['decode_s']:.3f}s, composite+encode "
                f"{row['composite_encode_s']:.2f}s) | {row['s_per_state']:.3f} s/state"
            ),
        )


def _run_introspection(
    gen: CompositeGenerator,
    *,
    enumerate_unobserved: bool = False,
    timeout: float = 900.0,
) -> None:
    from .runtime_export import run_introspection

    out_dir = gen.config.report_dir / "shards"
    with loading("Running Ren'Py runtime introspection (headless worker)"):
        result = run_introspection(
            gen.config,
            out_dir,
            enumerate_unobserved=enumerate_unobserved,
            timeout=timeout,
        )
    rule("Runtime introspection")
    if not result.ok:
        warning(
            f"Introspection failed (returncode={result.returncode}, timed_out={result.timed_out}, "
            f"duration={result.duration_s:.1f}s)"
        )
        for err in result.errors[:5]:
            error(err)
        if result.worker_log_tail:
            console.print(result.worker_log_tail)
        raise typer.Exit(code=1)
    success(f"Introspection shard written in {result.duration_s:.1f}s")
    kv("Shard", str(result.shard_path))
    for rtype in ("image_def", "usage", "character", "error"):
        kv(rtype, str(result.record_counts.get(rtype, 0)))
    if result.meta:
        kv("Ren'Py", str(result.meta.get("renpy_version")))
        kv(
            "Screen",
            f"{result.meta.get('screen_width')}x{result.meta.get('screen_height')}",
        )
        kv("AST nodes", str(result.meta.get("node_count")))
        kv("Labels", str(result.meta.get("label_count")))


if __name__ == "__main__":
    app()
