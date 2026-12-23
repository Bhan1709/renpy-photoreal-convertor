"""Typed downstream substitution and application records."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

SubstitutionStatus = Literal[
    "covered",
    "definition-dispatch",
    "direct-file",
    "game-missing",
    "nested-parent",
    "non-visual-noop",
    "native-retained",
    "gui-filtered",
    "blocked-state",
    "blocked-output",
    "blocked-integrity",
    "blocked-asset",
    "unsupported",
]

_OUTPUT_REQUIRED = frozenset({"covered", "definition-dispatch", "direct-file", "game-missing", "nested-parent"})
_ACCEPTED = _OUTPUT_REQUIRED | {"non-visual-noop", "native-retained", "gui-filtered"}


@dataclass(frozen=True)
class SubstitutionRecord:
    usage_id: str
    definition_id: str | None
    state_id: str | None
    source_file: str
    source_line: int
    label: str | None
    statement: str
    raw_name: str
    attributes: tuple[str, ...]
    cumulative_attrs: tuple[str, ...]
    status: SubstitutionStatus
    strategy: str
    output_path: str | None
    layer: str | None = None
    zorder: float | None = None
    behind: tuple[str, ...] = ()
    at_list: tuple[str, ...] = ()
    dynamic_expression: str | None = None
    transition_expr: str | None = None
    reason: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def from_json(payload: dict[str, Any]) -> SubstitutionRecord:
        return SubstitutionRecord(
            usage_id=str(payload["usage_id"]),
            definition_id=payload.get("definition_id"),
            state_id=payload.get("state_id"),
            source_file=str(payload["source_file"]),
            source_line=int(payload["source_line"]),
            label=payload.get("label"),
            statement=str(payload["statement"]),
            raw_name=str(payload.get("raw_name") or ""),
            attributes=tuple(str(value) for value in payload.get("attributes") or ()),
            cumulative_attrs=tuple(str(value) for value in payload.get("cumulative_attrs") or ()),
            status=payload["status"],
            strategy=str(payload["strategy"]),
            output_path=payload.get("output_path"),
            layer=payload.get("layer"),
            zorder=payload.get("zorder"),
            behind=tuple(str(value) for value in payload.get("behind") or ()),
            at_list=tuple(str(value) for value in payload.get("at_list") or ()),
            dynamic_expression=payload.get("dynamic_expression"),
            transition_expr=payload.get("transition_expr"),
            reason=payload.get("reason") or {},
        )

    @property
    def render_origin(self) -> tuple[int, int]:
        raw = self.reason.get("render_origin") or {}
        if not isinstance(raw, dict):
            raise TypeError(f"invalid render origin for {self.usage_id}")
        try:
            return int(raw.get("x", 0) or 0), int(raw.get("y", 0) or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid render origin for {self.usage_id}") from exc

    @property
    def apply_eligible(self) -> bool:
        if self.status not in _ACCEPTED:
            return False
        return self.status not in _OUTPUT_REQUIRED or self.output_path is not None

    @property
    def requires_output(self) -> bool:
        return self.status in _OUTPUT_REQUIRED

    def output(self) -> Path | None:
        return Path(self.output_path) if self.output_path else None
