"""Statement-specific Ren'Py emitters for direct image substitutions.

The emitter never uses a global regex replacement. It handles only the direct
show/scene forms that have a single deterministic visual output; interactive
screens and definition-level dispatch are separate strategies.
"""

from __future__ import annotations

from pathlib import Path

from ..storage.db import stable_hash
from .dispatch import image_expression
from .model import SubstitutionRecord


def image_name(record: SubstitutionRecord) -> str:
    """Stable, short, legal Ren'Py image identifier for one usage/output."""
    return "ce_" + stable_hash(
        {"usage": record.usage_id, "output": record.output_path}
    )[:16]


def output_relpath(record: SubstitutionRecord, *, game_folder: Path | None = None) -> str:
    """Return a forward-slash path suitable for a Ren'Py image definition."""
    if not record.output_path:
        raise ValueError(f"no output for {record.usage_id}")
    raw = str(record.output_path).replace("\\", "/")
    if game_folder is not None:
        try:
            return Path(raw).relative_to(game_folder).as_posix()
        except ValueError:
            pass
    marker = "/composites/"
    if marker in raw:
        return "composites/" + raw.split(marker, 1)[1]
    return "composites/" + Path(raw).name


def emit_image_definition(record: SubstitutionRecord, *, game_folder: Path | None = None) -> str:
    """Emit a deterministic `image ce_* = ...` declaration."""
    if record.status not in ("covered", "direct-file", "game-missing"):
        raise ValueError(f"{record.status} cannot use direct image emission")
    if not record.output_path:
        raise ValueError(f"no output for {record.usage_id}")
    expression = image_expression(
        record.output_path, game_folder, record.render_origin
    )
    return f"image {image_name(record)} = {expression}"


def emit_site_statement(record: SubstitutionRecord) -> str:
    """Replace a direct show/scene while preserving placement and transitions."""
    if record.statement not in ("show", "scene"):
        raise ValueError(f"unsupported direct statement: {record.statement}")
    name = image_name(record)
    parts = [record.statement, name]
    if record.layer:
        parts.extend(("onlayer", record.layer))
    if record.zorder is not None:
        parts.extend(("zorder", str(record.zorder)))
    if record.behind:
        parts.extend(("behind", ", ".join(record.behind)))
    if record.at_list:
        parts.extend(("at", ", ".join(record.at_list)))
    if record.transition_expr:
        parts.extend(("with", record.transition_expr))
    return " ".join(parts)


def emit_direct_site(record: SubstitutionRecord, *, game_folder: Path | None = None) -> str:
    """Emit the declaration and the exact replacement statement."""
    return emit_image_definition(record, game_folder=game_folder) + "\n" + emit_site_statement(record)
