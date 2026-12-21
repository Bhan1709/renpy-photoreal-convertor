"""Static consumption evidence for composite definitions.

Runtime usages only capture statements the bounded walk actually executed.
Definitions can also be consumed from paths the walk never reached:

- display statements (``show``/``scene``, including ``show expression
  "name"`` and ``renpy.show("name")`` python calls),
- screen statements (``show screen``/``call screen``/``use``),
- screen/ATL ``add`` statements, which resolve names through the image
  registry even when the screen stays native.

This module scans the script corpus (callers pass the same paths the
generator parses, so extracted archive directories are already excluded)
and returns the candidate names those statements reference. The
generation pruner treats them as consumption roots so statically
reachable composites stay eligible for rendering and script application
instead of being skipped as unused.

The scan is deliberately strict: only statement-shaped lines count, so a
name mentioned inside dialogue text or a comment is never evidence.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

_COMMENT_RE = re.compile(r"\s*#.*$")
_STRING_RE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\'\\]*(?:\\.[^\'\\]*)*)\'')
_SHOW_RE = re.compile(r"^\s*(?:show|scene)\s+(.+?)\s*(?::\s*)?$")
_SCREEN_TARGET_RE = re.compile(r"^screen\s+([A-Za-z_][\w.]*)")
_EXPRESSION_RE = re.compile(r"^expression\b")
_ADD_RE = re.compile(r"^\s*add\s+(.+?)\s*(?::\s*)?$")
_USE_RE = re.compile(r"^\s*use\s+([A-Za-z_][\w.]*)")
_CALL_SCREEN_RE = re.compile(r"^\s*call\s+screen\s+([A-Za-z_][\w.]*)")
_RENPY_DISPLAY_RE = re.compile(r"\brenpy\.(?:show|scene)\(\s*(['\"])(.+?)\1")
_TOKEN_RE = re.compile(r"[A-Za-z_][\w.]*")


def _strip_comment(line: str) -> str:
    return _COMMENT_RE.sub("", line)


def _quoted(text: str) -> str | None:
    match = _STRING_RE.match(text)
    if match is None:
        return None
    return match.group(1) or match.group(2) or ""


def consumption_from_lines(lines: Iterable[str]) -> set[str]:
    """Names referenced by display and screen statements in script lines.

    The per-line core of :func:`consumption_names`, exposed so the
    generator's fused corpus scan (consumption + definition provenance in
    one read pass) shares exactly this implementation.
    """
    candidates: set[str] = set()
    for raw in lines:
        line = _strip_comment(raw)
        if not line.strip():
            continue
        show = _SHOW_RE.match(line)
        if show is not None:
            target = show.group(1)
            if _EXPRESSION_RE.match(target):
                for match in _STRING_RE.finditer(target):
                    value = match.group(1) or match.group(2) or ""
                    if value:
                        candidates.add(value)
            else:
                screen_target = _SCREEN_TARGET_RE.match(target)
                if screen_target is not None:
                    candidates.add(screen_target.group(1))
                else:
                    token = _TOKEN_RE.match(target)
                    if token is not None:
                        candidates.add(token.group(0))
            continue
        add = _ADD_RE.match(line)
        if add is not None:
            target = add.group(1)
            if target.startswith(("\"", "'")):
                value = _quoted(target)
                if value:
                    candidates.add(value)
            else:
                token = _TOKEN_RE.match(target)
                if token is not None:
                    candidates.add(token.group(0))
            continue
        use = _USE_RE.match(line)
        if use is not None:
            candidates.add(use.group(1))
            continue
        call_screen = _CALL_SCREEN_RE.match(line)
        if call_screen is not None:
            candidates.add(call_screen.group(1))
            continue
        for match in _RENPY_DISPLAY_RE.finditer(line):
            candidates.add(match.group(2))
    return candidates


def consumption_names(script_paths: Iterable[Path]) -> set[str]:
    """Names referenced by display and screen statements in the scripts."""
    candidates: set[str] = set()
    for path in script_paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        candidates |= consumption_from_lines(text.splitlines())
    return candidates
