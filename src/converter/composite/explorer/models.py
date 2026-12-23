"""Typed records and shared policy for the Phase-2 explorer vertical slice.

Scope (``plan.md`` §7 Phase 2): ONE real route — natural ``start`` label to the
first ``call screen interactUI`` decision — plus ONE verified screen action,
executed through real SDL input events and verified by replaying the route
witness from a clean isolated start.

Everything here is host-side (Python 3.14). The engine-side adapter lives in
:mod:`converter.composite.explorer.route_hook` and only mirrors the JSON
shapes defined below; the wire format itself is versioned in
:mod:`converter.composite.explorer.protocol`.

Coverage semantics are deliberately narrow: ``complete`` may only be true when
the DECLARED slice frontier is exhausted AND every witness replayed. It never
claims full-game coverage (``game_coverage`` stays ``not-claimed`` for this
slice).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

# Wire/protocol identity — shared by engine records, witness file, and summary.
PROTOCOL_VERSION = "1.0"
SLICE_SCOPE = "vertical-slice"

# Deterministic RNG seed applied after engine init and before gameplay in BOTH
# the capture and the replay run (plan §6: "Seed after init and before
# gameplay for fresh-process witness replay").
ROUTE_SEED = 20261208

# The declared slice frontier: the route plus exactly ONE screen action.
DECLARED_ACTIONS = 1

# Temporary hook written into the staged game's game/ folder by the runner and
# removed again in a finally block (same discipline as the Phase-1 spike).
HOOK_FILENAME = "zzz_converter_route_slice.rpy"

# Store variables observed in execution observations. A fixed, route-relevant
# subset — the whole real store is not comparable (caches, displayables,
# engine bookkeeping), and projecting condition-relevant variables is the
# documented survey approach (plan §2.2).
STORE_OBS_KEYS: tuple[str, ...] = (
    "areaCode",
    "dayOfMonth",
    "day",
    "futureView",
    "gender",
    "introFrameFound",
    "introModel1Face1",
    "introModel1Head",
    "introReflection",
    "introReflectionFace",
    "introStage",
    "lolRe",
    "menu_style",
    "month",
    "playerName",
    "quick_menu",
    "tod",
    "UIDisabled",
    "_game_menu_screen",
)

# Placement fields excluded from the STRICT visual key (informational only).
# The intro bus scene runs a continuous ``introBGMove`` ATL animation
# (``xpos -1920 -> 0, linear 4.0, repeat``), so absolute positions are
# functions of wall/animation time. This is the slice's declared
# representative-animation policy (plan §6 time/ATL policy); alignment,
# anchors, zoom, alpha and component identity stay strict.
PLACEMENT_INFORMATIONAL_FIELDS: frozenset[str] = frozenset(
    {"xpos", "ypos", "xoffset", "yoffset"}
)

# Documented checkpoint-restore mechanics (plan §11 spike record): a forced
# load clears the roll-forward cache and re-attaches the after-load label, and
# internal Persistent bookkeeping drifts across the auxiliary pickle
# round-trip. A diff line is "known" only when its diff PATH ends with one of
# these field paths — everything else is a real mismatch.
KNOWN_DIVERGENCE_FIELDS: tuple[str, ...] = (
    "forward_len",
    "come_from",
    "log_entries",
    "persistent.snapshot_bytes_equal",
    "persistent.drift_keys",
)


def canonical_json(payload: Any) -> str:
    """Stable JSON text used for hashes and comparisons."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class RecordFormatError(ValueError, TypeError):
    """A record/payload has the wrong shape or value.

    Inherits both :class:`ValueError` and :class:`TypeError`: callers validate
    with ``except ValueError`` while isinstance-shaped failures remain genuine
    type errors for the linter (TRY004).
    """


def compute_model_id(hook_text: str) -> str:
    """Versioned exploration-model identity.

    Covers the declared policy (seed, frontier, store projection, placement
    policy) AND the exact engine hook text, so a hook change invalidates prior
    witnesses (plan §0: hook-content-addressed identity).
    """
    policy = {
        "declared_actions": DECLARED_ACTIONS,
        "placement_informational_fields": sorted(PLACEMENT_INFORMATIONAL_FIELDS),
        "protocol_version": PROTOCOL_VERSION,
        "route": "start -> first call screen interactUI (one verified action)",
        "scope": SLICE_SCOPE,
        "seed": ROUTE_SEED,
        "store_obs_keys": list(STORE_OBS_KEYS),
    }
    digest = hashlib.sha256()
    digest.update(canonical_json(policy).encode("utf-8"))
    digest.update(b"\x00hook:")
    digest.update(hashlib.sha256(hook_text.encode("utf-8")).hexdigest().encode("utf-8"))
    return "sha256:" + digest.hexdigest()[:40]


# ---------------------------------------------------------------------------
# Witness records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Situation:
    """Execution situation fingerprint used as a replay synchronization guard.

    Node identity (file:line) plus ordered showing tags per layer. Guard
    equality is exact; replay waits for the recorded situation before
    dispatching the next canonical event group.
    """

    node: str
    master: tuple[str, ...] = ()
    screens: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "master": list(self.master),
            "screens": list(self.screens),
        }

    @staticmethod
    def from_json(payload: Any) -> Situation:
        if not isinstance(payload, dict):
            raise RecordFormatError("situation must be an object")
        node = payload.get("node")
        master = payload.get("master", [])
        screens = payload.get("screens", [])
        if not isinstance(node, str) or not node:
            raise RecordFormatError("situation.node must be a non-empty string")
        if not isinstance(master, list) or not isinstance(screens, list):
            raise RecordFormatError("situation tags must be lists")
        if not all(isinstance(t, str) for t in master + screens):
            raise RecordFormatError("situation tags must be strings")
        return Situation(node=node, master=tuple(master), screens=tuple(screens))


@dataclass(frozen=True)
class WitnessEvent:
    """One canonical input event (real SDL input, plan §4.4)."""

    kind: str  # mouse_move | mouse_down | mouse_up | key_down | key_up
    params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.params}

    @staticmethod
    def from_json(payload: Any) -> WitnessEvent:
        if not isinstance(payload, dict):
            raise RecordFormatError("witness event must be an object")
        kind = payload.get("kind")
        if not isinstance(kind, str) or not kind:
            raise RecordFormatError("witness event missing kind")
        allowed = {
            "mouse_move": {"x", "y"},
            "mouse_down": {"button"},
            "mouse_up": {"button"},
            "key_down": {"key", "keycode", "unicode"},
            "key_up": {"key", "keycode"},
        }
        if kind not in allowed:
            raise ValueError(f"unknown witness event kind: {kind!r}")
        params = {k: v for k, v in payload.items() if k != "kind"}
        extra = set(params) - allowed[kind]
        if extra:
            raise ValueError(f"witness event {kind} has unexpected fields: {sorted(extra)}")
        return WitnessEvent(kind=kind, params=params)


@dataclass(frozen=True)
class EventGroup:
    """A semantic step plus the canonical SDL events that reproduce it."""

    ordinal: int
    kind: str  # advance | input_enter | choice_click | decision_action
    guard: Situation
    events: tuple[WitnessEvent, ...]
    note: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "kind": self.kind,
            "guard": self.guard.to_json(),
            "events": [e.to_json() for e in self.events],
            "note": self.note,
        }

    @staticmethod
    def from_json(payload: Any) -> EventGroup:
        if not isinstance(payload, dict):
            raise RecordFormatError("event group must be an object")
        ordinal = payload.get("ordinal")
        kind = payload.get("kind")
        if not isinstance(ordinal, int) or ordinal < 0:
            raise RecordFormatError("event group ordinal must be a non-negative int")
        if kind not in ("advance", "input_enter", "choice_click", "decision_action"):
            raise ValueError(f"unknown event group kind: {kind!r}")
        guard = Situation.from_json(payload.get("guard"))
        raw_events = payload.get("events")
        if not isinstance(raw_events, list) or not raw_events:
            raise RecordFormatError("event group must contain events")
        events = tuple(WitnessEvent.from_json(e) for e in raw_events)
        note = payload.get("note", "")
        if not isinstance(note, str):
            raise RecordFormatError("event group note must be a string")
        return EventGroup(
            ordinal=ordinal, kind=kind, guard=guard, events=events, note=note
        )


@dataclass(frozen=True)
class Witness:
    """The route witness: model + semantic actions + canonical event stream."""

    model_id: str
    seed: int
    route: dict[str, Any]
    actions: tuple[dict[str, Any], ...]
    groups: tuple[EventGroup, ...]
    decision_guard: Situation
    child_guard: Situation

    def to_json(self) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "model_id": self.model_id,
            "seed": self.seed,
            "route": self.route,
            "actions": list(self.actions),
            "groups": [g.to_json() for g in self.groups],
            "decision_guard": self.decision_guard.to_json(),
            "child_guard": self.child_guard.to_json(),
        }

    @staticmethod
    def from_json(payload: Any) -> Witness:
        if not isinstance(payload, dict):
            raise RecordFormatError("witness must be an object")
        model_id = payload.get("model_id")
        if not isinstance(model_id, str) or not model_id.startswith("sha256:"):
            raise RecordFormatError("witness model_id must be a sha256: string")
        seed = payload.get("seed")
        if not isinstance(seed, int):
            raise RecordFormatError("witness seed must be an int")
        route = payload.get("route")
        actions = payload.get("actions")
        if not isinstance(route, dict) or not isinstance(actions, list):
            raise RecordFormatError("witness route/actions malformed")
        if not all(isinstance(a, dict) for a in actions):
            raise RecordFormatError("witness actions must be objects")
        raw_groups = payload.get("groups")
        if not isinstance(raw_groups, list) or not raw_groups:
            raise RecordFormatError("witness must contain event groups")
        groups = tuple(EventGroup.from_json(g) for g in raw_groups)
        decision = Situation.from_json(payload.get("decision_guard"))
        child = Situation.from_json(payload.get("child_guard"))
        kinds = [g.kind for g in groups]
        if kinds.count("decision_action") != 1:
            raise ValueError(
                "witness must contain exactly one decision_action group "
                f"(found {kinds.count('decision_action')})"
            )
        if kinds[-1] != "decision_action":
            raise RecordFormatError("the decision_action group must be the last group")
        return Witness(
            model_id=model_id,
            seed=seed,
            route=route,
            actions=tuple(actions),
            groups=groups,
            decision_guard=decision,
            child_guard=child,
        )


# ---------------------------------------------------------------------------
# Observation records (parsed from engine NDJSON)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FocusEntry:
    widget: str
    action: str | None
    sensitive: bool | None
    rect: tuple[int, int, int, int]
    screen: str

    @staticmethod
    def from_json(payload: Any) -> FocusEntry:
        if not isinstance(payload, dict):
            raise RecordFormatError("focus entry must be an object")
        rect = payload.get("rect", [])
        if not isinstance(rect, list) or len(rect) != 4:
            raise RecordFormatError("focus entry rect must have 4 values")
        return FocusEntry(
            widget=str(payload.get("widget", "?")),
            action=payload.get("action"),
            sensitive=payload.get("sensitive"),
            rect=(rect[0], rect[1], rect[2], rect[3]),
            screen=str(payload.get("screen", "")),
        )


@dataclass(frozen=True)
class Component:
    """One ordered resolved component of a visual state."""

    layer: str
    index: int
    tag: str
    zorder: Any
    name: str
    kind: str
    source: str | None
    placement: dict[str, Any]
    transform: dict[str, Any]

    def identity_key(self) -> tuple[Any, ...]:
        """Strict visual-key element: identity and static properties (§4.3)."""
        return (
            self.layer,
            self.index,
            self.tag,
            self.zorder,
            self.name,
            self.kind,
            self.source,
            tuple(sorted((k, _hashable(v)) for k, v in self.transform.items())),
        )

    @staticmethod
    def from_json(payload: Any) -> Component:
        if not isinstance(payload, dict):
            raise RecordFormatError("component must be an object")
        for key in ("layer", "index", "kind"):
            if key not in payload:
                raise ValueError(f"component missing {key}")
        placement = payload.get("placement", {})
        transform = payload.get("transform", {})
        if not isinstance(placement, dict) or not isinstance(transform, dict):
            raise RecordFormatError("component placement/transform must be objects")
        return Component(
            layer=str(payload["layer"]),
            index=int(payload["index"]),
            tag=str(payload.get("tag", "") or ""),
            zorder=payload.get("zorder"),
            name=str(payload.get("name", "") or ""),
            kind=str(payload["kind"]),
            source=payload.get("source"),
            placement=placement,
            transform=transform,
        )


def _hashable(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return tuple(_hashable(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    return value


@dataclass(frozen=True)
class VisualObservation:
    """Post-draw visual state: ordered resolved components + focus + frame."""

    at: str  # decision | child
    components: tuple[Component, ...]
    focus: tuple[FocusEntry, ...]
    screens: tuple[dict[str, Any], ...]
    frame_sha256: str | None

    @staticmethod
    def from_json(payload: Any) -> VisualObservation:
        if not isinstance(payload, dict):
            raise RecordFormatError("visual state must be an object")
        at = payload.get("at")
        if at not in ("decision", "child"):
            raise ValueError(f"visual state at must be decision|child, got {at!r}")
        raw_components = payload.get("components")
        raw_focus = payload.get("focus")
        if not isinstance(raw_components, list) or not raw_components:
            raise RecordFormatError("visual state must contain ordered components")
        if not isinstance(raw_focus, list):
            raise RecordFormatError("visual state focus must be a list")
        raw_screens = payload.get("screens", [])
        if not isinstance(raw_screens, list):
            raise RecordFormatError("visual state screens must be a list")
        return VisualObservation(
            at=at,
            components=tuple(Component.from_json(c) for c in raw_components),
            focus=tuple(FocusEntry.from_json(f) for f in raw_focus),
            screens=tuple(raw_screens),
            frame_sha256=payload.get("frame_sha256"),
        )


# ---------------------------------------------------------------------------
# Comparison (execution key vs visual key — plan §4.3 keeps them separate)
# ---------------------------------------------------------------------------


def diff_exec(a: dict[str, Any], b: dict[str, Any], path: str = "exec") -> list[str]:
    """Recursive diff of execution observations with masked addresses.

    Addresses are not execution identity; the engine already masks them, so
    plain structural equality is used here.
    """
    out: list[str] = []
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b), key=str):
            if key not in a:
                out.append(f"{path}.{key} added={_short(b[key])}")
            elif key not in b:
                out.append(f"{path}.{key} removed={_short(a[key])}")
            else:
                out.extend(diff_exec(a[key], b[key], f"{path}.{key}"))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path} len {len(a)} != {len(b)}")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                out.extend(diff_exec(x, y, f"{path}[{i}]"))
    else:
        if a != b:
            out.append(f"{path} {_short(a)} != {_short(b)}")
    return out


def _short(value: Any, limit: int = 90) -> str:
    text = repr(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return text


def _is_known_diff_line(diff: str) -> bool:
    """A diff line looks like ``<path> <a> != <b>`` (or an add/remove note);
    classify it by its diff path only."""
    path = diff.split(" ", 1)[0].strip()
    return any(path == f or path.endswith("." + f) for f in KNOWN_DIVERGENCE_FIELDS)


def known_divergences(diffs: list[str]) -> list[str]:
    """Diffs fully explained by documented restore mechanics (plan §11)."""
    return [d for d in diffs if _is_known_diff_line(d)]


def unexpected_divergences(diffs: list[str]) -> list[str]:
    return [d for d in diffs if not _is_known_diff_line(d)]


@dataclass(frozen=True)
class VisualDiff:
    """Strict visual-key diffs plus declared-policy informational diffs."""

    hard: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def equal(self) -> bool:
        return not self.hard


def diff_visual(a: VisualObservation, b: VisualObservation) -> VisualDiff:
    """Compare two post-draw visual observations under the declared policy.

    Strict (hard): ordered component identity stack (layer, order, tag,
    zorder, name, kind, resolved source, static transform props), focus
    entries, and screens-layer entries. Informational (soft): absolute
    placement fields (continuous ATL animation policy) and the rendered frame
    hash (animation phase is wall-clock dependent — plan §3.2: a checkpoint is
    not an exact GPU/frame snapshot).
    """
    hard: list[str] = []
    soft: list[str] = []
    notes: list[str] = []

    if len(a.components) != len(b.components):
        hard.append(
            f"components len {len(a.components)} != {len(b.components)}"
        )
    for ca, cb in zip(a.components, b.components):
        if ca.identity_key() != cb.identity_key():
            hard.append(
                f"component[{ca.index}] {ca.identity_key()} != {cb.identity_key()}"
            )
            continue
        for key in sorted(set(ca.placement) | set(cb.placement)):
            va, vb = ca.placement.get(key), cb.placement.get(key)
            if va != vb:
                if key in PLACEMENT_INFORMATIONAL_FIELDS:
                    soft.append(
                        f"component[{ca.index}].placement.{key} {_short(va)} != {_short(vb)}"
                    )
                else:
                    hard.append(
                        f"component[{ca.index}].placement.{key} {_short(va)} != {_short(vb)}"
                    )

    if len(a.focus) != len(b.focus):
        hard.append(f"focus len {len(a.focus)} != {len(b.focus)}")
    for i, (fa, fb) in enumerate(zip(a.focus, b.focus)):
        fa_t = (fa.widget, fa.action, fa.sensitive, fa.rect, fa.screen)
        fb_t = (fb.widget, fb.action, fb.sensitive, fb.rect, fb.screen)
        if fa_t != fb_t:
            hard.append(f"focus[{i}] {_short(fa_t)} != {_short(fb_t)}")

    if a.screens != b.screens:
        hard.append("screens-layer entries differ")

    if a.frame_sha256 != b.frame_sha256:
        notes.append(
            "frame_sha256 differs (declared animation-time policy: continuous "
            "ATL animations make the rendered frame wall-clock dependent)"
        )

    return VisualDiff(hard=hard, soft=soft, notes=notes)
