"""Containment helpers for paths derived from archives.

Ren'Py archives contain path strings that were not necessarily produced by
the current converter.  Every such path must be treated as untrusted before
it is used to read, replace, move, or delete a live file.
"""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath


class UnsafePathError(ValueError):
    """Raised when an untrusted path escapes its approved root."""


_WINDOWS_INVALID_COMPONENT_CHARS = frozenset('<>:"|?*')
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CLOCK$",
        "CONIN$",
        "CONOUT$",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
        "COM¹",
        "COM²",
        "COM³",
        "LPT¹",
        "LPT²",
        "LPT³",
    }
)


def _is_control_character(character: str) -> bool:
    """Return whether *character* is forbidden in a portable filename."""
    codepoint = ord(character)
    return codepoint < 0x20 or codepoint == 0x7F


def _validate_portable_component(component: str, *, field_name: str) -> None:
    """Validate one path component against Windows filename rules.

    The rules are deliberately applied to POSIX paths as well.  An archive
    authored on POSIX must not become a device, alternate-data stream, or
    differently-spelled path when copied to Windows.
    """
    if not component or component in {".", ".."}:
        raise UnsafePathError(f"Unsafe {field_name}: {component!r}")
    if any(_is_control_character(character) for character in component):
        raise UnsafePathError(f"Unsafe {field_name}: {component!r}")
    if any(character in _WINDOWS_INVALID_COMPONENT_CHARS for character in component):
        raise UnsafePathError(f"Unsafe {field_name}: {component!r}")
    if component.endswith((".", " ")):
        raise UnsafePathError(f"Unsafe {field_name}: {component!r}")

    # Device names are reserved with or without an extension (``CON.txt``
    # has the same device semantics as ``CON`` on Windows).
    stem = component.split(".", 1)[0].casefold()
    if stem in _WINDOWS_RESERVED_DEVICE_NAMES:
        raise UnsafePathError(f"Unsafe {field_name}: {component!r}")


def safe_relative_path(value: str | Path, *, field_name: str = "path") -> Path:
    """Return one portable relative path after rejecting unsafe syntax.

    Both POSIX and Windows path syntax are checked so a value authored on one
    platform cannot escape its intended root when consumed on another.
    Absolute paths, drive-qualified paths, UNC/rooted paths, empty paths,
    NUL characters, and any ``..`` component are rejected.
    """
    raw = os.fspath(value)
    if not isinstance(raw, str):  # pragma: no cover - os.fspath contract
        raise TypeError("path must be a string or path-like object")
    if not raw.strip() or "\x00" in raw:
        raise UnsafePathError(f"Unsafe {field_name}: {raw!r}")

    normalized = raw.replace("\\", "/")
    native = Path(normalized)
    windows = PureWindowsPath(normalized)
    if (
        native.is_absolute()
        or native.anchor
        or windows.is_absolute()
        or windows.drive
        or windows.root
        or not native.parts
        or ".." in native.parts
    ):
        raise UnsafePathError(f"Unsafe {field_name}: {raw!r}")
    for component in native.parts:
        _validate_portable_component(component, field_name=field_name)
    return native


def resolve_under_root(
    root: str | Path,
    relative_path: str | Path,
    *,
    field_name: str = "path",
) -> Path:
    """Resolve *relative_path* under *root* and require containment.

    The returned path is fully resolved.  Existing symlinks are therefore
    followed before the containment check, preventing a link inside the root
    from redirecting a live write outside it.
    """
    root_path = Path(root).resolve()
    relative = safe_relative_path(relative_path, field_name=field_name)
    target = (root_path / relative).resolve()
    if not target.is_relative_to(root_path):
        raise UnsafePathError(
            f"Unsafe {field_name} escapes {root_path}: {relative_path!r}"
        )
    return target


__all__ = [
    "UnsafePathError",
    "resolve_under_root",
    "safe_relative_path",
]
