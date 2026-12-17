"""CLI entry point for composite generation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from cli import console, error, kv, loading, rule, success, warning

from .generator import CompositeGenerator
from .gui_filter import GUI_FILTER_MODES
from .runtime_export import DEFAULT_TIMEOUT_S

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
        if gui_filter not in GUI_FILTER_MODES:
            error("--gui-filter must be one of: " + ", ".join(GUI_FILTER_MODES))
            raise typer.Exit(code=2)
        gen = CompositeGenerator.from_config(config)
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
    except Exception as exc:
        error(str(exc))
        raise typer.Exit(code=1) from exc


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
