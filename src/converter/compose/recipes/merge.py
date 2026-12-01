"""Source-level merge of adjacent expression overlays into single composites.

Two ``show expression "path"`` statements that always appear together can be
rendered as one composite instead of two: the merged image carries the layers
of every member in show order, and the live script shows that one image
instead of the individual overlays.

The analysis is deliberately strict, because a merge changes what the game
draws:

* every member must be a plain ``show expression "path"`` statement: a
  statement with an ``at``/``as``/``onlayer``/``zorder``/``behind`` clause, an
  ATL block, or a ``with`` transition is never merged, because the clause
  would then apply to the whole merged sprite;
* the members of one group must always be shown together, in the same order,
  and always be hidden together: a member that is ever shown on its own keeps
  its own composite;
* every member must have a published composite, and all members must share
  one canvas size, because the merged canvas has to place every member exactly
  where the original sprite placed it.

The result is a group per merged overlay set, with the statements that have
to change.  The caller turns a group into a merged recipe and rewrites the
statements.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..runtime_manifest.schema import RuntimeManifest

_EXPRESSION_RE = re.compile(
    r'^(?P<indent>[ \t]*)(?P<verb>show|hide)[ \t]+expression[ \t]+'
    r'"(?P<path>[^"]+)"(?P<rest>.*)$'
)

_MERGE_PREFIX = "compose"
_MERGE_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class MergeStatement:
    """One ``show``/``hide expression`` statement of a merge group."""

    script: str
    line: int
    path: str
    indent: str


@dataclass(frozen=True)
class MergeGroup:
    """One set of expression overlays that can be merged into one composite."""

    group_id: str
    paths: tuple[str, ...]
    shows: tuple[tuple[MergeStatement, ...], ...]
    hides: tuple[tuple[MergeStatement, ...], ...]
    merged_key: str

    @property
    def fallback_path(self) -> str:
        """Return the asset the merged proxy falls back to."""

        return self.paths[0]


def merged_key_for(paths: Sequence[str]) -> str:
    """Return the registry key that publishes one merged composite."""

    digest = hashlib.sha256("\n".join(paths).encode("utf-8")).hexdigest()[:12]
    return f"{_MERGE_PREFIX}_merged_{digest}"


def plan_for_group(group: MergeGroup) -> tuple[tuple[str, str, tuple[tuple[int, str, bool], ...]], ...]:
    """Return the recorded statement plan of one merge group.

    Every entry is ``(script, kind, ((line, path, primary), ...))``: one
    entry per show or hide block.  The plan is stored in the manifest so a
    later compose run keeps the same merged composite even after the live
    scripts were rewritten.
    """

    plan: list[tuple[str, str, tuple[tuple[int, str, bool], ...]]] = []
    for kind, blocks in (("show", group.shows), ("hide", group.hides)):
        for block in blocks:
            entries = tuple(
                (statement.line, statement.path, index == 0)
                for index, statement in enumerate(block)
            )
            plan.append((block[0].script, kind, entries))
    return tuple(plan)


def group_from_plan(
    group_id: str,
    members: Sequence[str],
    plan: Iterable[tuple[str, str, tuple[tuple[int, str, bool], ...]]],
) -> MergeGroup:
    """Return the merge group recorded in a manifest."""

    shows: list[tuple[MergeStatement, ...]] = []
    hides: list[tuple[MergeStatement, ...]] = []
    for script, kind, entries in plan:
        statements = tuple(
            MergeStatement(
                script=script,
                line=line,
                path=path,
                indent="",
            )
            for line, path, _primary in entries
        )
        if kind == "show":
            shows.append(statements)
        else:
            hides.append(statements)
    return MergeGroup(
        group_id=group_id,
        paths=tuple(members),
        shows=tuple(shows),
        hides=tuple(hides),
        merged_key=merged_key_for(members),
    )


def groups_from_manifest(
    manifest: RuntimeManifest,
    published: Collection[str] | None = None,
) -> tuple[MergeGroup, ...]:
    """Return the merge groups recorded in a manifest.

    Apply rewrites the live scripts of a merged group, so a later compose run
    no longer finds those statements in the sources.  The recorded plan keeps
    the merged composite stable across such a run.

    ``published`` optionally names the assets that have a published
    composite; a group with an unpublished member is skipped.
    """

    groups: list[MergeGroup] = []
    for recipe in manifest.recipes:
        if recipe.guards.get("merged_stack") is not True:
            continue
        members = recipe.guards.get("merge_members")
        plan = recipe.guards.get("merge_plan")
        if not isinstance(members, (list, tuple)) or not isinstance(plan, (list, tuple)):
            continue
        paths = tuple(item for item in members if isinstance(item, str))
        if not paths:
            continue
        if published is not None and any(path not in published for path in paths):
            continue
        entries: list[tuple[str, str, tuple[tuple[int, str, bool], ...]]] = []
        valid = True
        for item in plan:
            if not isinstance(item, (list, tuple)) or len(item) != 3:
                valid = False
                break
            script, kind, statements = item
            if not isinstance(script, str) or kind not in ("show", "hide"):
                valid = False
                break
            if not isinstance(statements, (list, tuple)):
                valid = False
                break
            block: list[tuple[int, str, bool]] = []
            for statement in statements:
                if not isinstance(statement, (list, tuple)) or len(statement) != 3:
                    valid = False
                    break
                line, path, primary = statement
                if (
                    not isinstance(line, int)
                    or isinstance(line, bool)
                    or not isinstance(path, str)
                    or not isinstance(primary, bool)
                ):
                    valid = False
                    break
                block.append((line, path, primary))
            if not valid:
                break
            entries.append((script, kind, tuple(block)))
        if not valid:
            continue
        group_id = recipe.image_name.rsplit("/", 1)[-1]
        groups.append(group_from_plan(group_id, paths, entries))
    return tuple(groups)


@dataclass(frozen=True)
class _Block:
    """One run of consecutive expression statements."""

    script: str
    paths: tuple[str, ...]
    statements: tuple[MergeStatement, ...]


def _blocks(
    script: str,
    text: str,
) -> tuple[list[_Block], list[_Block]]:
    """Return the show and hide blocks of one script."""

    show_blocks: list[_Block] = []
    hide_blocks: list[_Block] = []
    current: list[MergeStatement] = []
    current_verb = ""

    def flush() -> None:
        nonlocal current, current_verb
        if current:
            block = _Block(
                script=script,
                paths=tuple(item.path for item in current),
                statements=tuple(current),
            )
            if current_verb == "show":
                show_blocks.append(block)
            else:
                hide_blocks.append(block)
        current = []
        current_verb = ""

    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _EXPRESSION_RE.match(line)
        if match is not None and not match.group("rest").strip():
            verb = match.group("verb")
            if current_verb and current_verb != verb:
                flush()
            current_verb = verb
            current.append(
                MergeStatement(
                    script=script,
                    line=number,
                    path=match.group("path"),
                    indent=match.group("indent"),
                )
            )
            continue
        flush()
    flush()
    return show_blocks, hide_blocks


def analyze_merge_groups(
    scripts: Iterable[str],
    game_root: str | Path,
    published: Mapping[str, object],
) -> tuple[MergeGroup, ...]:
    """Return every group of expression overlays that can be merged.

    *published* maps an asset path to the recipe that publishes it.  Only
    paths with a published recipe are mergeable, and every member of a group
    must share one canvas size.
    """

    root = Path(game_root).resolve()
    show_blocks: list[_Block] = []
    hide_blocks: list[_Block] = []
    for script in scripts:
        path = root / Path(script)
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        blocks_show, blocks_hide = _blocks(script, text)
        show_blocks.extend(blocks_show)
        hide_blocks.extend(blocks_hide)

    candidates: dict[tuple[str, ...], list[_Block]] = {}
    for block in show_blocks:
        if len(block.paths) < 2:
            continue
        candidates.setdefault(block.paths, []).append(block)

    groups: list[MergeGroup] = []
    for paths, blocks in sorted(candidates.items()):
        members = set(paths)
        if not _co_visible(paths, members, show_blocks):
            continue
        if not _co_hidden(members, hide_blocks):
            continue
        sizes = {
            _canvas_size(published[path])
            for path in paths
            if path in published
        }
        if len(paths) != len(members):
            continue
        if any(path not in published for path in paths):
            continue
        if len(sizes) != 1 or None in sizes:
            continue
        group_id = hashlib.sha256(
            "\n".join(paths).encode("utf-8")
        ).hexdigest()[:12]
        key = merged_key_for(paths)
        if not _MERGE_KEY_RE.fullmatch(key):
            continue
        shows = tuple(block.statements for block in blocks)
        hides = tuple(
            block.statements
            for block in hide_blocks
            if set(block.paths) == members
        )
        groups.append(
            MergeGroup(
                group_id=group_id,
                paths=paths,
                shows=shows,
                hides=hides,
                merged_key=key,
            )
        )
    return tuple(groups)


def _co_visible(
    paths: tuple[str, ...],
    members: set[str],
    show_blocks: Sequence[_Block],
) -> bool:
    """Return whether every member is only ever shown with the whole group."""

    for block in show_blocks:
        if members & set(block.paths) and block.paths != paths:
            return False
    return True


def _co_hidden(
    members: set[str],
    hide_blocks: Sequence[_Block],
) -> bool:
    """Return whether every member is only ever hidden with the whole group."""

    for block in hide_blocks:
        if members & set(block.paths) and set(block.paths) != members:
            return False
    return True


def _canvas_size(recipe: object) -> tuple[int, int] | None:
    """Return the canvas size of one published recipe."""

    size = getattr(recipe, "size", None)
    if isinstance(size, (list, tuple)) and len(size) == 2:
        first, second = size
        if isinstance(first, int) and isinstance(second, int):
            return (first, second)
    return None


__all__ = [
    "MergeGroup",
    "MergeStatement",
    "analyze_merge_groups",
    "group_from_plan",
    "groups_from_manifest",
    "merged_key_for",
    "plan_for_group",
]
