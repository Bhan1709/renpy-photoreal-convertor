"""Shared visual and execution identity helpers.

Pixel identity is order-preserving and contains only visual fields. Execution
identity adds the inputs needed to distinguish dispatch states. Neither function
sorts components by source: equal-zorder stacking order is significant.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any

_VISUAL_FIELDS = (
    "x",
    "y",
    "flip_x",
    "flip_y",
    "alpha",
    "zoom",
    "zoom_y",
    "crop",
    "xanchor",
    "yanchor",
)


def _value(component: Any, field: str) -> Any:
    if isinstance(component, Mapping):
        return component.get(field)
    return getattr(component, field, None)


def _zorder(component: Any) -> float:
    value = _value(component, "zorder")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _source(component: Any) -> str:
    source = str(_value(component, "source") or "").replace("\\", "/")
    source = re.sub(r"/+", "/", source)
    return os.path.normcase(source)


def _visual_row(component: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"source": _source(component)}
    for field in _VISUAL_FIELDS:
        value = _value(component, field)
        if field in ("x", "y", "xanchor", "yanchor"):
            value = 0 if value is None or value == 0 else value
        elif field in ("flip_x", "flip_y"):
            value = bool(value)
        elif field == "alpha":
            value = 1.0 if value is None or float(value) >= 1.0 else float(value)
        elif field == "zoom":
            value = 1.0 if value is None else float(value)
        row[field] = value
    if row["zoom_y"] is None:
        row["zoom_y"] = row["zoom"]
    else:
        row["zoom_y"] = float(row["zoom_y"])
    return row


def ordered_visual_components(components: Iterable[Any]) -> list[dict[str, Any]]:
    """Return visual components in the renderer's stable stacking order.

    Adjacent OPAQUE repeats are redundant even when their numeric zorders
    differ. Translucent repeats are retained: drawing the same translucent
    layer twice double-blends, so ``A(0.5), B, A(0.5)`` differs from
    ``A(0.5), B`` — and even two adjacent translucent draws differ from one.
    Non-adjacent repeats are always retained for the same reason.
    """
    ordered = sorted(enumerate(components), key=lambda pair: (_zorder(pair[1]), pair[0]))
    rows: list[dict[str, Any]] = []
    for _index, component in ordered:
        row = _visual_row(component)
        if rows and rows[-1] == row and row["alpha"] >= 1.0:
            continue
        rows.append(row)
    return rows


def pixel_fp(components: Iterable[Any]) -> str:
    """Hash the exact ordered visual stack without execution-only metadata."""
    payload = json.dumps(ordered_visual_components(components), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def runtime_fingerprint_source() -> str:
    """Return the exact host implementation for injection into Ren'Py hooks.

    The hooks are standalone generated scripts, not importers of this package.
    Keeping one implementation and serializing it prevents planner/playthrough
    fingerprint semantics from drifting apart again.
    """
    import inspect
    import sys

    source = inspect.getsource(sys.modules[__name__])
    start = source.index("_VISUAL_FIELDS =")
    end = source.index("\ndef runtime_fingerprint_source", start)
    imports = (
        "import hashlib\n"
        "import json\n"
        "import os\n"
        "import re\n"
        "from collections.abc import Iterable, Mapping\n"
        "from typing import Any\n\n"
    )
    return imports + source[start:end].rstrip() + "\n"


def identity_fp(
    components: Iterable[Any],
    *,
    attrs: Iterable[Any] = (),
    overrides: Mapping[str, Any] | None = None,
    produced_by: Iterable[Mapping[str, Any]] = (),
) -> str:
    """Hash visual content plus the execution inputs that select it."""
    payload = {
        "components": ordered_visual_components(components),
        "attrs": sorted({str(value) for value in attrs}),
        "overrides": sorted(
            (str(key), str(value)) for key, value in (overrides or {}).items()
        ),
        "produced_by": [
            {
                key: site.get(key)
                for key in ("file", "line", "label")
                if site.get(key) is not None
            }
            for site in produced_by
        ],
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]


def composite_identity(
    name: str,
    kind: str,
    defined_at: Mapping[str, Any] | None,
    ordinal: int,
) -> str:
    """Return a stable short identity for duplicate definition names/sites."""
    payload = {
        "name": name,
        "kind": kind,
        "file": (defined_at or {}).get("file"),
        "line": (defined_at or {}).get("line"),
        "ordinal": int(ordinal),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
