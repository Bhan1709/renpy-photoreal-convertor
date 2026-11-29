"""Shared immutable result type for host-side runtime resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from ...utility.immutability import JsonValue, freeze_mapping
from ..runtime_manifest.schema import RecipeLayer, Renderer


@dataclass(frozen=True)
class ResolutionResult:
    """One deterministic, host-resolved displayable stack.

    A result never guesses pixels.  ``renderer`` is ``"unresolved"`` unless the
    resolver can prove a concrete producer, and ``guards`` carries the evidence
    used to make that decision.
    """

    layers: tuple[RecipeLayer, ...] = ()
    size: tuple[int, int] | None = None
    guards: Mapping[str, JsonValue] = field(default_factory=dict)
    diagnostics: tuple[str, ...] = ()
    renderer: Renderer = "unresolved"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "guards",
            freeze_mapping(dict(self.guards)),
        )


__all__ = ["ResolutionResult"]
