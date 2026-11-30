"""Print a runtime-manifest review report.

This review stage is intentionally read-only.  Unsupported states are reported
as passthroughs; there is no old scene/speaker mapping workflow.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import typer
from rich.table import Table

from cli import console, counted, info, kv, rule, warning

from ...utility.immutability import JsonValue
from ..config import load_config
from ..errors import ConfigError, ManifestError
from ..manifest import load_runtime_manifest
from ..runtime_manifest.validate import validate_runtime_manifest
from .report import manifest_review_report


def _print_report(report: Mapping[str, JsonValue]) -> None:
    counts = report.get("counts")
    if not isinstance(counts, dict):
        return
    table = Table(title="Runtime compose review")
    table.add_column("Category")
    table.add_column("Count", justify="right")
    for key, value in counts.items():
        table.add_row(str(key), str(value))
    console.print(table)


def review(config_path: str | Path) -> int:
    """Load and print the review report for one runtime manifest."""
    path = Path(config_path)
    try:
        config = load_config(path)
        manifest = load_runtime_manifest(config.resolved_paths()["manifest_path"])
        validate_runtime_manifest(manifest)
    except (OSError, ConfigError, ManifestError, ValueError) as exc:
        warning(f"Review unavailable: {exc}")
        return 1

    rule("Compose review")
    kv("Config", str(path))
    kv("Manifest", str(config.resolved_paths()["manifest_path"]))
    kv("Character manifest", str(config.resolved_paths()["character_manifest_path"]))
    report = manifest_review_report(manifest)
    _print_report(report)

    diagnostics = report.get("diagnostics")
    if isinstance(diagnostics, (list, tuple)) and diagnostics:
        warning(f"Manifest diagnostics: {counted(len(diagnostics), 'entry')}")
        for item in diagnostics:
            console.print(f"  - {item}")
    else:
        info("No manifest diagnostics.")

    unresolved = report.get("unresolved_candidates")
    if isinstance(unresolved, (list, tuple)) and unresolved:
        warning(f"Unresolved candidates: {counted(len(unresolved), 'candidate')}")
        for item in unresolved[:25]:
            console.print(f"  - {item}")
        if len(unresolved) > 25:
            info(f"... and {counted(len(unresolved) - 25, 'more candidate')}.")
    return 0


app = typer.Typer(help="Review runtime compose manifests.")


@app.command()
def report_command(
    config_path: str = typer.Argument(
        "src/converter/config.json",
        help="Path to the runtime compose configuration.",
    ),
) -> int:
    """Print the runtime manifest review report."""
    return review(config_path)


def main(argv: list[str] | None = None) -> int:
    """Standalone entry point."""
    result = app(args=argv, standalone_mode=False)
    return int(result) if isinstance(result, int) else 0


__all__ = ["app", "main", "review"]
