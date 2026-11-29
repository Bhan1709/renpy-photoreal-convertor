"""Errors raised by the runtime-backed compose pipeline."""

from __future__ import annotations


class ComposeError(Exception):
    """Base class for every compose error."""


class ConfigError(ComposeError):
    """The compose configuration is invalid or incomplete."""


class RuntimeProbeError(ComposeError):
    """The Ren'Py runtime probe failed or produced unusable data."""


class ManifestError(ComposeError):
    """A runtime manifest failed validation or could not be read/written."""


class ResolutionError(ComposeError):
    """A runtime state could not be resolved exactly on the host."""


class RenderError(ComposeError):
    """A recipe could not be rendered under its proven renderer."""


class ApplyError(ComposeError):
    """A verified manifest could not be applied safely."""


class VerificationError(ComposeError):
    """Manifest proofs, hashes, or source bindings failed verification."""


__all__ = [
    "ApplyError",
    "ComposeError",
    "ConfigError",
    "ManifestError",
    "RenderError",
    "ResolutionError",
    "RuntimeProbeError",
    "VerificationError",
]
