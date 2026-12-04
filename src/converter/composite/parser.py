"""Best-effort static parser for Ren'Py scripts.

This parser extracts image definitions, character definitions, and usage
information needed for composite generation and manifests. It is intentionally
conservative: when a construct cannot be fully resolved statically, it records
enough metadata for reporting and runtime-assisted resolution.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from .models import CharacterDef, ComponentRef, CompositeUsage, ImageDef, ImageKind

_IMAGE_RE = re.compile(r"^image\s+(?P<name>[A-Za-z0-9_. -]+?)(?:\s*=\s*(?P<expr>.+))?\s*$")
_LAYERED_RE = re.compile(r"^layeredimage\s+(?P<name>[A-Za-z0-9_. -]+?)(?:\s*:)?\s*$")
_DEFINE_CHAR_RE = re.compile(
    r'^define\s+(?P<var>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*Character\((?P<args>.*)\)\s*$'
)
_SHOW_RE = re.compile(r"^(?P<stmt>show|scene|hide)\s+(?P<name>[A-Za-z0-9_.-]+)(?:\s+(?P<rest>.*))?$")
_DIALOGUE_RE = re.compile(r'^(?P<speaker>[A-Za-z_][A-Za-z0-9_]*)\s+"')
_STRING_RE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\'\\]*(?:\\.[^\'\\]*)*)\'')


@dataclass
class ScriptParseResult:
    images: list[ImageDef]
    characters: list[CharacterDef]
    usages: list[CompositeUsage]


def _strip_comment(line: str) -> str:
    out: list[str] = []
    in_sq = False
    in_dq = False
    escape = False
    for ch in line:
        if escape:
            out.append(ch)
            escape = False
            continue
        if ch == "\\":
            out.append(ch)
            escape = True
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == "#" and not in_sq and not in_dq:
            break
        out.append(ch)
    return "".join(out)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _norm_name(name: str) -> str:
    return " ".join(name.strip().split())


def _extract_strings(expr: str) -> list[str]:
    vals: list[str] = []
    for m in _STRING_RE.finditer(expr):
        vals.append(m.group(1) if m.group(1) is not None else m.group(2))
    return vals


def _parse_character_args(args: str) -> dict[str, str | None]:
    display_name = None
    m = _STRING_RE.search(args)
    if m:
        display_name = m.group(1) if m.group(1) is not None else m.group(2)
    image_tag = None
    im = re.search(r'image\s*=\s*["\']([^"\']+)["\']', args)
    if im:
        image_tag = im.group(1)
    return {"display_name": display_name, "image_tag": image_tag}


def _collect_block(lines: list[str], start_idx: int, parent_indent: int) -> tuple[list[str], int]:
    block: list[str] = []
    i = start_idx
    while i < len(lines):
        raw = lines[i]
        stripped = _strip_comment(raw).rstrip("\n\r")
        if not stripped.strip():
            block.append(stripped)
            i += 1
            continue
        ind = _indent(raw)
        if ind <= parent_indent:
            break
        block.append(stripped)
        i += 1
    return block, i


def _parse_layeredimage(name: str, source_file: str, line_no: int, block: list[str]) -> ImageDef:
    idef = ImageDef(name=_norm_name(name), kind="layeredimage", source_file=source_file, line=line_no)
    idef.raw = "\n".join(block)
    current_group: str | None = None
    current_attribute: str | None = None
    current_attribute_indent: int = -1
    consumed: set[int] = set()
    for idx, raw in enumerate(block):
        if idx in consumed:
            continue
        stripped = _strip_comment(raw).strip()
        if not stripped:
            continue
        ind = _indent(raw)
        # leaving attribute block
        if current_attribute is not None and ind <= current_attribute_indent:
            current_attribute = None
        gm = re.match(r'^group\s+([A-Za-z0-9_]+)\s*(?::)?', stripped)
        if gm:
            current_group = gm.group(1)
            current_attribute = None
            if current_group not in idef.groups:
                idef.groups.append(current_group)
            continue
        am = re.match(r'^attribute\s+([A-Za-z0-9_]+)', stripped)
        if am:
            attr = am.group(1)
            is_default = " default" in stripped.split(":", 1)[0] or stripped.endswith(" default") or " default " in stripped
            current_attribute = attr
            current_attribute_indent = ind
            if attr not in idef.attributes:
                idef.attributes.append(attr)
            rest = stripped[am.end():].strip()
            if rest.startswith("default"):
                is_default = True
                rest = rest[len("default"):].strip()
            if is_default:
                idef.metadata.setdefault("default_attributes", {})
                if current_group:
                    idef.metadata["default_attributes"].setdefault(current_group, attr)
            if rest.startswith(":"):
                rest = rest[1:].strip()
            srcs = _extract_strings(rest)
            for ssrc in srcs:
                p = _extract_pos(rest)
                idef.components.append(ComponentRef(source=ssrc, kind="file" if "/" in ssrc or "." in ssrc else "image", group=current_group, attribute=attr, x=p[0] if p else 0, y=p[1] if p else 0))
            if not srcs:
                # may have indented displayable lines below
                j = idx + 1
                base_ind = ind
                found = False
                while j < len(block):
                    ns = _strip_comment(block[j]).strip()
                    if not ns:
                        j += 1; continue
                    if _indent(block[j]) <= base_ind:
                        break
                    consumed.add(j)
                    for ssrc in _extract_strings(ns):
                        if "/" in ssrc or "." in ssrc:
                            idef.components.append(ComponentRef(source=ssrc, kind="file" if "/" in ssrc or "." in ssrc else "image", group=current_group, attribute=attr))
                            found = True
                    j += 1
                if not found:
                    idef.components.append(ComponentRef(source=f"attr:{attr}", kind="displayable", group=current_group, attribute=attr))
            continue
        if stripped.startswith("always"):
            rest = stripped[len("always"):].strip().lstrip(":").strip()
            srcs = _extract_strings(rest)
            if srcs:
                idef.components.append(ComponentRef(source=srcs[0], kind="file" if "/" in srcs[0] or "." in srcs[0] else "image", layer="always"))
            j = idx + 1
            base_ind = _indent(raw)
            while j < len(block):
                ns = _strip_comment(block[j]).strip()
                if not ns:
                    j += 1
                    continue
                if _indent(block[j]) <= base_ind:
                    break
                consumed.add(j)
                for ssrc in _extract_strings(ns):
                    if "/" in ssrc or "." in ssrc:
                        idef.components.append(ComponentRef(source=ssrc, kind="file" if "/" in ssrc or "." in ssrc else "image", layer="always"))
                j += 1
            continue
        if stripped.startswith(("if ", "elif ")):
            cond = stripped.split(":", 1)[0].strip()
            if cond.startswith("if "):
                cond = cond[3:].strip()
            elif cond.startswith("elif "):
                cond = cond[5:].strip()
            if cond not in idef.conditions:
                idef.conditions.append(cond)
            tail = stripped.split(":", 1)[1].strip() if ":" in stripped else ""
            srcs = _extract_strings(tail)
            for ssrc in srcs:
                idef.components.append(ComponentRef(source=ssrc, kind="file" if "/" in ssrc or "." in ssrc else "image", condition=cond, group=current_group))
            j = idx + 1
            base_ind = _indent(raw)
            while j < len(block):
                ns = _strip_comment(block[j]).strip()
                if not ns:
                    j += 1
                    continue
                nind = _indent(block[j])
                if nind <= base_ind:
                    break
                consumed.add(j)
                for ssrc in _extract_strings(ns):
                    if "/" in ssrc or "." in ssrc:
                        idef.components.append(ComponentRef(source=ssrc, kind="file" if "/" in ssrc or "." in ssrc else "image", condition=cond, group=current_group))
                j += 1
            continue
        if stripped.startswith("else"):
            cond = "else"
            if cond not in idef.conditions:
                idef.conditions.append(cond)
            j = idx + 1
            base_ind = _indent(raw)
            while j < len(block):
                ns = _strip_comment(block[j]).strip()
                if not ns:
                    j += 1
                    continue
                nind = _indent(block[j])
                if nind <= base_ind:
                    break
                consumed.add(j)
                for ssrc in _extract_strings(ns):
                    if "/" in ssrc or "." in ssrc:
                        idef.components.append(ComponentRef(source=ssrc, kind="file" if "/" in ssrc or "." in ssrc else "image", condition=cond, group=current_group))
                j += 1
            continue
        srcs = _extract_strings(stripped)
        if srcs and not stripped.startswith(("pass", "default", "variant", "auto", "prefix", "elif ", "else")):
            for ssrc in srcs:
                if "/" in ssrc or re.search(r"\.(png|webp|jpe?g|avif)$", ssrc, re.IGNORECASE):
                    idef.components.append(ComponentRef(source=ssrc, kind="file", group=current_group, attribute=current_attribute))

    seen: set[tuple] = set()
    deduped: list[ComponentRef] = []
    for c in idef.components:
        key = (c.source, c.kind, c.layer, c.group, c.attribute, c.condition)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)
    idef.components = deduped
    return idef

def _kind_for_source(src: str) -> Literal["file", "image", "displayable", "expression", "color", "unknown"]:
    return "file" if "/" in src or "." in src else "image"


def _extract_pos(expr: str) -> tuple[int, int] | None:
    # crude: pos (x,y), xpos/ypos, xoffset/yoffset in Transform(...)
    m = re.search(r"\bpos\s*\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)", expr)
    if m:
        return int(m.group(1)), int(m.group(2))
    mx = re.search(r"\bx(?:pos|offset|anchor)?\s*=\s*(-?\d+)", expr)
    my = re.search(r"\by(?:pos|offset|anchor)?\s*=\s*(-?\d+)", expr)
    if mx or my:
        x = int(mx.group(1)) if mx else 0
        y = int(my.group(1)) if my else 0
        if mx or my:
            return x, y
    return None


def _classify_image_expr(expr: str) -> tuple[str, list[ComponentRef], list[str], list[dict]]:
    expr = expr.strip()
    components: list[ComponentRef] = []
    conditions: list[str] = []
    variants: list[dict] = []
    low = expr.lower()
    if low.startswith("layeredimage"):
        return "layeredimage", components, conditions, variants
    if low.startswith(("composite(", "livecomposite(")):
        tokens = re.findall(r"\((\s*-?\d+\s*,\s*-?\d+\s*)\)|\"([^\"]+)\"|'([^']+)'", expr)
        pos = (0, 0)
        seen_size = False
        for tup, dq, sq in tokens:
            if tup and not seen_size:
                seen_size = True
                continue
            if tup and seen_size:
                try:
                    x, y = [int(v.strip()) for v in tup.split(",")]
                    pos = (x, y)
                except (ValueError, TypeError):
                    pos = (0, 0)
                continue
            src = dq if dq else sq
            if not src:
                continue
            components.append(ComponentRef(source=src, kind=_kind_for_source(src), x=pos[0], y=pos[1]))
            pos = (0, 0)
        if not components:
            for ssrc in _extract_strings(expr):
                components.append(ComponentRef(source=ssrc, kind=_kind_for_source(ssrc)))
        return "composite", components, conditions, variants
    if low.startswith("conditionswitch("):
        conds = re.findall(r'"([^"]+)"\s*,\s*"([^"]+)"', expr)
        conds += re.findall(r"'([^']+)'\s*,\s*'([^']+)'", expr)
        if conds:
            for cond, img in conds:
                conditions.append(cond)
                components.append(ComponentRef(source=img, kind=_kind_for_source(img), condition=cond))
                variants.append({"condition": cond, "image": img})
        else:
            for s in _extract_strings(expr):
                components.append(ComponentRef(source=s, kind="unknown"))
        return "conditionswitch", components, conditions, variants
    if low.startswith("dynamicdisplayable("):
        for s in _extract_strings(expr):
            components.append(ComponentRef(source=s, kind="expression"))
        return "dynamicdisplayable", components, conditions, variants
    strings = _extract_strings(expr)
    if strings and re.match(r'^["\']', expr):
        src = strings[0]
        components.append(ComponentRef(source=src, kind=_kind_for_source(src)))
        return "simple", components, conditions, variants
    if strings:
        for s in strings:
            components.append(ComponentRef(source=s, kind=_kind_for_source(s) if ("/" in s or "." in s) else "unknown"))
        return "simple", components, conditions, variants
    return "unknown", components, conditions, variants


def parse_script(path: Path, game_root: Path | None = None) -> ScriptParseResult:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines(keepends=True)
    rel = str(path.relative_to(game_root)).replace("\\", "/") if game_root and path.is_relative_to(game_root) else path.name

    images: list[ImageDef] = []
    characters: list[CharacterDef] = []
    usages: list[CompositeUsage] = []

    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = _strip_comment(raw).rstrip("\n\r")
        s = stripped.lstrip(" ")
        if not s:
            i += 1
            continue

        lm = _LAYERED_RE.match(s)
        if lm and _indent(raw) == 0:
            name = lm.group("name")
            block, next_i = _collect_block(lines, i + 1, _indent(raw))
            idef = _parse_layeredimage(name, rel, i + 1, block)
            images.append(idef)
            i = next_i
            continue

        im = _IMAGE_RE.match(s)
        if im and _indent(raw) == 0:
            name = im.group("name")
            expr = im.group("expr")
            if expr is None:
                block, next_i = _collect_block(lines, i + 1, _indent(raw))
                idef = ImageDef(name=_norm_name(name), kind="atl", source_file=rel, line=i + 1, raw="\n".join(block))
                for b in block:
                    for src in _extract_strings(_strip_comment(b)):
                        if "/" in src or re.search(r"\.(png|webp|jpe?g|avif)$", src, re.IGNORECASE):
                            idef.components.append(ComponentRef(source=src, kind="file"))
                seen: set[tuple] = set()
                ded = []
                for c in idef.components:
                    k = (c.source, c.kind)
                    if k not in seen:
                        seen.add(k)
                        ded.append(c)
                idef.components = ded
                if _norm_name(name).lower().startswith("side "):
                    idef.kind = "side"
                images.append(idef)
                i = next_i
                continue
            # Handle multi-line expressions like ConditionSwitch( ... )
            expr_full = expr
            paren_balance = expr.count("(") - expr.count(")")
            bracket_balance = expr.count("[") - expr.count("]")
            brace_balance = expr.count("{") - expr.count("}")
            j = i + 1
            while j < len(lines) and (paren_balance > 0 or bracket_balance > 0 or brace_balance > 0):
                nraw = lines[j]
                ns = _strip_comment(nraw).rstrip("\n\r")
                if not ns.strip():
                    j += 1
                    continue
                if _indent(nraw) <= _indent(raw) and j != i + 1:
                    break
                expr_full += "\n" + ns.strip()
                paren_balance += ns.count("(") - ns.count(")")
                bracket_balance += ns.count("[") - ns.count("]")
                brace_balance += ns.count("{") - ns.count("}")
                j += 1
            kind, comps, conds, variants = _classify_image_expr(expr_full)
            idef = ImageDef(
                name=_norm_name(name), kind=cast(ImageKind, kind), source_file=rel, line=i + 1, raw=expr_full.strip(),
                components=comps, conditions=conds, variants=variants,
            )
            if _norm_name(name).lower().startswith("side "):
                idef.kind = "side"
            images.append(idef)
            i = max(i + 1, j)
            continue

        cm = _DEFINE_CHAR_RE.match(s)
        if cm and _indent(raw) == 0:
            info = _parse_character_args(cm.group("args"))
            characters.append(
                CharacterDef(
                    variable=cm.group("var"),
                    display_name=info["display_name"] or cm.group("var"),
                    image_tag=info["image_tag"],
                    source_file=rel,
                    line=i + 1,
                )
            )
            i += 1
            continue

        sm = _SHOW_RE.match(s)
        if sm:
            usages.append(
                CompositeUsage(
                    composite_name=sm.group("name"),
                    source_file=rel,
                    line=i + 1,
                    statement=sm.group("stmt"),
                    context=sm.group("rest") or "",
                )
            )
            i += 1
            continue

        dm = _DIALOGUE_RE.match(s)
        if dm:
            usages.append(
                CompositeUsage(
                    composite_name=f"__speaker__:{dm.group('speaker')}",
                    source_file=rel,
                    line=i + 1,
                    statement="dialogue",
                    speaker=dm.group("speaker"),
                )
            )
            i += 1
            continue

        i += 1

    return ScriptParseResult(images=images, characters=characters, usages=usages)


def parse_scripts(paths: Iterable[Path], game_root: Path | None = None) -> ScriptParseResult:
    images: list[ImageDef] = []
    characters: list[CharacterDef] = []
    usages: list[CompositeUsage] = []
    for p in paths:
        r = parse_script(p, game_root=game_root)
        images.extend(r.images)
        characters.extend(r.characters)
        usages.extend(r.usages)
    return ScriptParseResult(images=images, characters=characters, usages=usages)
