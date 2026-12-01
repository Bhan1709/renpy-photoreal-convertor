"""Apply pass for the runtime-backed compose pipeline.

Apply publishes one generated declaration file whose image declarations
override the original image names, plus a deterministic adoption report.
Both targets are replaced through a single compare-and-swap transaction.

Apply also rewrites ``show expression "path"`` and ``hide expression "path"``
operands in live game scripts to the registered image-key form so the
generated declaration's image-registry proxy can intercept them.  A
``show expression "path"`` statement bypasses ``renpy.store.images``
entirely, so without this rewrite no generated composite is ever adopted for
an expression show.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ...utility.atomic import (
    AtomicWriteError,
    atomic_write_bytes_files,
)
from ...utility.immutability import JsonValue, thaw_json
from ..compose_pass.verify import verify_runtime_manifest
from ..config import GameConfig
from ..errors import ApplyError
from ..recipes import generated_declaration_text
from ..recipes.merge import groups_from_manifest
from ..runtime_manifest import RuntimeManifest, load_runtime_manifest
from .script_patch import (
    adoption_keys_for_manifest,
    plan_expression_patches,
    plan_merge_patches,
)


@dataclass(frozen=True)
class ApplyResult:
    """The artifacts published by one apply operation."""

    declaration_path: Path
    report_path: Path
    recipe_count: int
    declaration_sha256: str
    patched_statements: tuple[str, ...] = ()
    """The ``script:line`` locations of every patched expression operand."""
    merged_statements: tuple[str, ...] = ()
    """The ``script:line`` locations of every merged overlay statement."""

    def to_dict(self) -> dict[str, JsonValue]:
        """Return a JSON-friendly representation."""
        return {
            "declaration_path": str(self.declaration_path),
            "report_path": str(self.report_path),
            "recipe_count": self.recipe_count,
            "declaration_sha256": self.declaration_sha256,
            "patched_statements": self.patched_statements,
            "merged_statements": self.merged_statements,
        }


class Applier:
    """Publish generated declarations from a verified runtime manifest."""

    def __init__(self, config: GameConfig) -> None:
        self.config = config

    def apply(self) -> ApplyResult:
        """Verify the manifest and transactionally publish generated files."""
        paths = self.config.resolved_paths()
        declaration_path = paths["declaration_path"].resolve()
        report_path = paths["report_path"].resolve()
        game_root = self.config.game_root.resolve()
        if not declaration_path.is_relative_to(game_root):
            raise ApplyError(
                f"generated declaration path is outside the game folder: "
                f"{declaration_path}"
            )
        if declaration_path == game_root:
            raise ApplyError("generated declaration path cannot be the game folder")

        manifest = load_runtime_manifest(paths["manifest_path"])
        verify_runtime_manifest(manifest, self.config, raise_on_error=True)

        declaration = generated_declaration_text(manifest).encode("utf-8")

        # Plan the merged overlay groups and the expression-operand patches
        # for the same atomic transaction.  The merge rewrite runs first: it
        # replaces the statements of a merged group with the merged show, so
        # the operand patch never sees them.
        merge_groups = groups_from_manifest(manifest)
        merge_targets, merge_expected, merged_ids = plan_merge_patches(
            merge_groups,
            game_root,
        )
        patch_targets, patch_expected, patched_ids = plan_expression_patches(
            manifest.game.active_script_set,
            adoption_keys_for_manifest(manifest),
            game_root,
            sources=merge_targets,
            expected_contents=merge_expected,
        )

        report = _adoption_report(
            manifest,
            declaration,
            declaration_path,
            patched_statements=patched_ids,
            merged_statements=merged_ids,
        )
        report_bytes = json.dumps(
            cast(dict[str, Any], thaw_json(report)),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")

        targets = (declaration_path, report_path) + tuple(
            sorted(set(merge_targets) | set(patch_targets))
        )
        expected = {path: _snapshot(path) for path in targets}
        payloads: dict[Path, bytes] = {
            declaration_path: declaration,
            report_path: report_bytes,
        }
        payloads.update(merge_targets)
        payloads.update(patch_targets)
        expected.update(merge_expected)
        expected.update(patch_expected)
        try:
            atomic_write_bytes_files(
                payloads,
                journal_path=paths["report_dir"].resolve() / ".apply_journal.json",
                allowed_paths=list(targets),
                allowed_root=game_root,
                allowed_name_suffixes=(".rpy", ".json"),
                expected_contents=expected,
            )
        except (AtomicWriteError, OSError, ValueError) as exc:
            raise ApplyError(f"could not publish generated files: {exc}") from exc

        return ApplyResult(
            declaration_path=declaration_path,
            report_path=report_path,
            recipe_count=len(manifest.recipes),
            declaration_sha256=hashlib.sha256(declaration).hexdigest(),
            patched_statements=patched_ids,
            merged_statements=merged_ids,
        )


def _snapshot(path: Path) -> bytes | None:
    if not path.exists():
        return None
    if not path.is_file():
        raise ApplyError(f"apply target is not a regular file: {path}")
    return path.read_bytes()


def _adoption_report(
    manifest: RuntimeManifest,
    declaration: bytes,
    declaration_path: Path,
    *,
    patched_statements: tuple[str, ...] = (),
    merged_statements: tuple[str, ...] = (),
) -> dict[str, JsonValue]:
    return {
        "declaration_path": str(declaration_path),
        "declaration_sha256": hashlib.sha256(declaration).hexdigest(),
        "recipe_ids": tuple(recipe.recipe_id for recipe in manifest.recipes),
        "rewritten_statements": tuple(
            rewrite.statement_id for rewrite in manifest.rewrites
        ),
        "patched_statements": patched_statements,
        "merged_statements": merged_statements,
        "diagnostics": tuple(manifest.diagnostics),
        "counts": {
            "recipes": len(manifest.recipes),
            "rewrites": len(manifest.rewrites),
            "patched_statements": len(patched_statements),
            "merged_statements": len(merged_statements),
            "passthrough_usages": sum(
                1 for usage in manifest.usages if usage.compositor == "passthrough"
            ),
        },
    }


__all__ = ["Applier", "ApplyResult"]
