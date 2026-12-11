"""GUI/UI classification for composite generation.

The NAME and DEFINITION signals here are version-general: they describe
Ren'Py's own conventions rather than a version table, so they read 7.x and
8.x game data alike.  (The runtime pipeline that FEEDS this classifier is
Python 3 and therefore requires a Ren'Py 8.x engine — see the floor
statement in :mod:`converter.composite.runtime_export`.)

There is no single runtime flag that says "this screen is GUI".  Ren'Py
ships engine screens under ``renpy/common``, the project template defines
the standard HUD/menu screens in ``screens.rpy``, and games add their own
custom menus.  A name-only denylist misses custom menus; an asset-only
filter drops real gameplay objects that happen to live under ``gui/``
(camera HUDs, DnD minigame models, ...).  This module combines independent
signals and keeps the verdict in the manifest so a filtered composite is
always visible as a decision, never a silent drop.

Signals, in priority order:

``engine``
    The screen/image is defined inside Ren'Py's own runtime tree
    (``renpy/common/...``).  Both 7.x and 8.x ship their engine screens
    there, so this works without a version table.

``standard``
    The name is one of the canonical screens the Ren'Py GUI defines
    (``say``, ``choice``, ``quick_menu``, ``navigation2``, ...) or the
    runtime recorded it from ``renpy.config`` (``overlay_screens``,
    ``always_shown_screens``, every ``config.*_screen``,
    ``store._game_menu_screen`` / ``_main_menu_screen``).

``assets``
    Every resolved component points at a GUI asset (``gui/``, ``ui/``,
    ``images/gui/`` ...).  For a screen this is only treated as GUI when
    the screen does not advance the story; a screen whose widget actions
    contain ``Jump``/``Call``/``Start`` is gameplay even when all of its
    pixels live under ``gui/`` (the wardrobe and hotspot overlays are
    exactly that case).

``mixed`` / ``gameplay``
    At least one resolved component is gameplay art.  Never filtered.

Filter modes are deliberately opt-in and additive::

    off       classify and annotate only (default; current behaviour)
    engine    drop engine/common composites
    standard  engine + canonical/config-declared GUI screens
    assets    standard + every pure-GUI composite — screens AND images.  A
              mixed composite is never dropped, but it loses its gui/ layers
              (the game draws those from the unconverted originals); a
              composite whose every state is gui/ art has nothing left and
              is recorded as a named, non-renderable decision.
    all       alias of ``assets`` (kept for CLI compatibility; the earlier
              screens-vs-images split is not implemented)

The host-side helper is pure and testable.  The runtime hook supplies the
two pieces it cannot know statically: ``gui_screen_names`` (from
``renpy.config``/``store``) and each screen's ``action_classes``.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

GUI_FILTER_MODES: tuple[str, ...] = ("off", "engine", "standard", "assets", "all")

#: Actions that move the program (story), as opposed to opening menus or
#: assigning a screen-local variable.  ``Return`` is intentionally absent:
#: in a menu it closes the screen, it does not advance the story.
STORY_ACTIONS: frozenset[str] = frozenset({"Jump", "Call", "Start"})

#: Widget actions that change what the player sees without advancing the
#: story (the photo-UI cycles, custom HUDs driven by screen-local state).
#: A screen carrying these is still gameplay: dropping it would remove
#: states the player can reach.  Deliberately ABSENT: ``Show``/``Hide``
#: (navigation, like the menu-closing ``Return``) and ``Function`` is
#: INCLUDED conservatively — it can be anything, and filtering is a drop,
#: so an unknown action protects the screen.
RENDER_ACTIONS: frozenset[str] = frozenset(
    {
        "SetVariable",
        "ToggleVariable",
        "SetField",
        "ToggleField",
        "SetDict",
        "SetScreenVariable",
        "ToggleScreenVariable",
        "SetLocalVariable",
        "Function",
    }
)

#: Canonical GUI screen names from the Ren'Py 7.x/8.x template.  Engine
#: screens are normally caught by their ``renpy/common`` definition; this
#: set is the fallback for projects that copied the template into their own
#: ``screens.rpy`` (the normal case).
STANDARD_GUI_SCREENS: frozenset[str] = frozenset(
    (
        "about",
    "bubble",
    "choice",
    "confirm",
    "file_slots",
    "game_menu",
    "gamepad_help",
    "help",
    "history",
    "input",
    "keyboard_help",
    "load",
    "main_menu",
    "mouse_help",
    "navigation",
    "notify",
    "nvl",
    "nvl_dialogue",
    "preferences",
    "quick_menu",
    "save",
    "say",
    "skip_indicator",
    "_accessibility",
    "_auto_voice",
    "_bubble_editor",
    "_bubble_window_area_editor",
    "_console",
    "_ctc",
    "_developer",
    "_game_menu",
    "_gamepad_control",
    "_gamepad_select",
    "_image_attributes",
    "_main_menu",
    "_performance",
    "_progress",
        "_trace_screen",
        "_translation_info",
    )
)

#: ``navigation2``/``quick_menu2``/``save_screen`` style variants are used
#: by real projects; match them without enumerating every suffix.  Ren'Py's
#: own convention is numeric or a literal ``_screen`` suffix — a permissive
#: ``_\w+`` would also swallow game screens whose names merely BEGIN with a
#: canonical one (``save_room``, ``load_game``, ``help_custom``).
_STANDARD_GUI_RE = re.compile(
    r"^(?:"
    + "|".join(re.escape(n) for n in STANDARD_GUI_SCREENS if not n.startswith("_"))
    + r")(?:(?:\d+|_screen))?$"
)

#: Directories that hold Ren'Py's own GUI art.  A component is a GUI asset
#: when its normalized path starts with one of these.  ``gui/`` is used by
#: the 7.x/8.x template; ``ui/``/``interface/`` cover older projects.
GUI_ASSET_ROOTS: tuple[str, ...] = (
    "gui/",
    "images/gui/",
    "ui/",
    "images/ui/",
    "interface/",
    "images/interface/",
)

#: Ren'Py's engine tree.  A definition below this path is an engine screen
#: or image in both 7.x and 8.x, independent of the game's own template.
ENGINE_ROOTS: tuple[str, ...] = ("renpy/common/", "renpy/_developer/")

_MULTI_SLASH_RE = re.compile(r"/+")


def normalize_source(source: Any) -> str:
    """Return a game-relative, forward-slash, lower-fidelity-stable path.

    Runtime components may be absolute Windows paths, archive-relative
    paths (``archive/gui/x.png``), or script paths with doubled slashes
    (``bgs//x.jpg``).  Classification only needs a stable prefix, so the
    common roots are stripped without touching the rest of the name.
    """
    text = str(source or "").replace("\\", "/").strip()
    text = _MULTI_SLASH_RE.sub("/", text).removeprefix("./")
    low = text.lower()
    for marker in ("/game/", "/renpy/"):
        idx = low.rfind(marker)
        if idx >= 0:
            text = text[idx + 1 :]
            low = text.lower()
            break
    if low.startswith("game/"):
        text = text[5:]
        low = text.lower()
    if low.startswith("archive/"):
        text = text[8:]
        low = text.lower()
    return text


def is_engine_definition(defined_at: Mapping[str, Any] | None) -> bool:
    """True when the definition file lives in Ren'Py's own runtime tree."""
    if not defined_at:
        return False
    path = normalize_source(defined_at.get("file")).lower()
    return any(path.startswith(root) for root in ENGINE_ROOTS)


def is_standard_gui_screen(name: str) -> bool:
    """True for a canonical/config-declared Ren'Py GUI screen name."""
    text = str(name or "").strip()
    if not text:
        return False
    return text in STANDARD_GUI_SCREENS or bool(_STANDARD_GUI_RE.match(text))


def is_gui_asset(source: Any) -> bool:
    """True when a component path is one of Ren'Py's GUI art roots."""
    path = normalize_source(source).lower()
    return any(path.startswith(root) for root in GUI_ASSET_ROOTS)


@dataclass(frozen=True)
class GuiVerdict:
    """What kind of composite this is, and whether a filter drops it."""

    category: str
    reason: str
    filtered: bool = False
    total_assets: int = 0
    gui_assets: int = 0
    story_actions: tuple[str, ...] = ()
    render_actions: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "reason": self.reason,
            "filtered": self.filtered,
            "total_assets": self.total_assets,
            "gui_assets": self.gui_assets,
            "story_actions": list(self.story_actions),
            "render_actions": list(self.render_actions),
            "notes": list(self.notes),
        }


def classify_composite(
    *,
    name: str,
    kind: str,
    defined_at: Mapping[str, Any] | None = None,
    sources: Iterable[Any] = (),
    action_classes: Iterable[str] = (),
    gui_screen_names: Iterable[str] = (),
    fallback_sources: Iterable[Any] = (),
    control_sources: Iterable[Any] = (),
) -> GuiVerdict:
    """Classify one composite without deciding whether to filter it yet.

    ``kind`` is the shard/registry kind (``screen``, ``layeredimage``,
    ``displayable``, ...).  ``sources`` are every resolved component path
    across all states; ``fallback_sources`` are the screen's STATIC asset
    references (``uses_images``) — the evidence for the pure-GUI screens
    whose runtime evaluation resolved no file components.  Without them
    those screens classify as ``unknown`` and no mode can reach them.
    ``action_classes`` are the widget action class names the runtime
    recorded for a screen (``Jump``, ``SetVariable``, ...).
    """
    resolved = {normalize_source(s) for s in sources if str(s or "").strip()}
    static = {normalize_source(s) for s in fallback_sources if str(s or "").strip()}
    normalized = sorted(resolved | static)
    control = {normalize_source(s) for s in control_sources if str(s or "").strip()}
    if not resolved and control and all(is_gui_asset(s) for s in control):
        # Imagebutton assets are interaction evidence, not background image
        # names used by Jump actions. Pure GUI navigation must not borrow
        # those background tags and become an unresolved composite.
        normalized = sorted(control)
    gui_sources = [s for s in normalized if is_gui_asset(s)]
    story_actions = tuple(sorted(set(map(str, action_classes)) & STORY_ACTIONS))
    render_actions = tuple(sorted(set(map(str, action_classes)) & RENDER_ACTIONS))
    declared = {str(n).strip() for n in gui_screen_names if str(n).strip()}
    notes: list[str] = []
    if static - resolved:
        notes.append(
            "classified with static asset references "
            "(runtime components did not resolve)"
        )

    if is_engine_definition(defined_at):
        category = "engine"
        reason = "defined inside Ren'Py's runtime tree"
    elif name in declared:
        category = "standard"
        reason = "screen name declared by renpy.config/store"
    elif is_standard_gui_screen(name):
        category = "standard"
        reason = "canonical Ren'Py GUI screen name"
    elif normalized and len(gui_sources) == len(normalized):
        if story_actions:
            category = "gameplay"
            reason = (
                "all resolved components are GUI art, but widget actions "
                "advance the story"
            )
            notes.append("story actions: " + ", ".join(story_actions))
        else:
            category = "assets"
            reason = "every resolved component is a GUI asset"
    elif gui_sources:
        category = "mixed"
        reason = "contains both GUI and gameplay assets"
    elif normalized:
        category = "gameplay"
        reason = "resolved components are gameplay assets"
    else:
        category = "unknown"
        reason = "no resolved components"

    return GuiVerdict(
        category=category,
        reason=reason,
        total_assets=len(normalized),
        gui_assets=len(gui_sources),
        story_actions=story_actions,
        render_actions=render_actions,
        notes=tuple(notes),
    )


def should_filter(verdict: GuiVerdict, mode: str, *, kind: str) -> bool:
    """Apply an opt-in filter mode to a classification.

    ``unknown`` is never filtered in any mode: a composite whose components
    did not resolve has no evidence it is GUI art, and the pipeline renders
    rather than drops when the evidence is absent.

    ``kind`` (``screen`` vs ``layeredimage``/``displayable``) is part of the
    signature for policy symmetry with :func:`classify_composite`; the
    current policy keys on the CATEGORY, which already separates screens
    from images, so it is intentionally unread here.
    """
    mode = str(mode or "off").strip().lower()
    if mode not in GUI_FILTER_MODES:
        raise ValueError(
            "gui filter mode must be one of: " + ", ".join(GUI_FILTER_MODES)
        )
    if mode == "off" or verdict.category in ("mixed", "gameplay", "unknown"):
        return False
    if verdict.category == "engine":
        return True
    if mode == "engine":
        return False
    if verdict.category == "standard":
        return True
    if mode == "standard":
        return False
    if verdict.category == "assets":
        # `assets` drops every pure-GUI composite, screens and images: a
        # screen with any widget action is gameplay (story actions advance
        # the plot, render actions like SetVariable change what the player
        # sees), and an image whose every component lives under Ren'Py's
        # gui/ roots is GUI art by the framework's own convention.  `all`
        # is an alias of this mode.  Per-game exceptions (this title's DnD
        # battle art under gui/, the owner accepted dropping it) belong in
        # the game's own analysis/config, not in this classifier.
        return not (verdict.story_actions or verdict.render_actions)
    return False


def classify_and_filter(
    *,
    name: str,
    kind: str,
    defined_at: Mapping[str, Any] | None = None,
    sources: Iterable[Any] = (),
    action_classes: Iterable[str] = (),
    gui_screen_names: Iterable[str] = (),
    fallback_sources: Iterable[Any] = (),
    control_sources: Iterable[Any] = (),
    mode: str = "off",
) -> GuiVerdict:
    """Classify a composite and mark whether ``mode`` drops it."""
    verdict = classify_composite(
        name=name,
        kind=kind,
        defined_at=defined_at,
        sources=sources,
        action_classes=action_classes,
        gui_screen_names=gui_screen_names,
        fallback_sources=fallback_sources,
        control_sources=control_sources,
    )
    filtered = should_filter(verdict, mode, kind=kind)
    if not filtered:
        return verdict
    return dataclasses.replace(verdict, filtered=True)
