# ruff: noqa: BLE001, C401, PERF402, PLR0124, S110, S112, SIM103, UP004, UP010, UP020, UP028, UP030, UP031
"""Probe source injected into a disposable Ren'Py game copy.

The module is deliberately written in Python 3.9-compatible syntax because the
bundled Ren'Py runtime may not use the host Python version.  ``runner.py`` reads
this file verbatim and embeds it into an ``init python`` block.

The Ren'Py runtime is the oracle.  This probe records its image graph, screen
graph, hooked visual usages, and bounded runtime proofs, then emits the strict
runtime manifest consumed by the host pipeline.  Diagnostics never contain raw
exception text: failures are recorded as stable class/hash codes.
"""

from __future__ import division, print_function, unicode_literals

import ast
import ctypes
import hashlib
import io
import json
import math
import os
import re
import sys
import time

import renpy  # type: ignore[import-not-found]

MAX_STORE_ENTRIES = 64
MAX_USAGES = 20000
MAX_CANDIDATES = 512
MAX_SCRIPT_PLAY_AUDIT_STATEMENTS = 64
MAX_SCRIPT_PLAY_ASSIGNMENTS = 8
MAX_STRING_CHARS = 2000
MAX_ITEMS = 200
MAX_DEPTH = 8
MAX_SCREEN_NODES = 4000
MAX_CHARACTERS = 256
MAX_CHARACTER_ALIASES = 4096
MAX_SPEAKER_OBSERVATIONS = 4096

class _StageTimer(object):
    """Collect lightweight wall-clock laps without external dependencies."""

    def __init__(self):
        self._started = time.time()
        self._lap_started = self._started
        self.marks = {}

    def lap(self, name):
        now = time.time()
        self.marks[name] = round((now - self._lap_started) * 1000.0, 2)
        self._lap_started = now

    def snapshot(self):
        marks = dict(self.marks)
        marks["total"] = round((time.time() - self._started) * 1000.0, 2)
        return marks


_REQUEST = {}  # type: dict[str, object]
_ACTIVE_SCRIPTS = ()  # type: tuple[str, ...]
_SOURCE_BINDINGS = {}  # type: dict[str, str]
_DETERMINISM_CONTEXT = ""
_STRICT_PROOFS = True
_RENDERER_POLICY = "capability"
_RENDERER_PREPARED = False
_RENDERER_STARTED = False
_RENDERER_MODE = "resolution_only"
_VALIDATION_MODE = "validate"
_VALIDATION_RECEIPT = {}  # type: dict[str, object]
_VALIDATION_FINGERPRINT = ""
_PROBE_INPUTS = {}  # type: dict[str, object]
_VALIDATION_RECEIPT_KEYS = frozenset(
    (
        "accepted",
        "validation_mode",
        "probe_inputs_fingerprint",
        "validated_stack_hashes",
        "proof_backed_host_matches",
        "mismatches",
        "outcomes",
    )
)
_VALIDATION_OUTCOMES = {
    "condition_switch_proofs_retained": 0,
    "condition_switch_proofs_reused": 0,
    "condition_switch_proofs_skipped": 0,
    "condition_switch_proof_failures": 0,
}  # type: dict[str, int]
_MAX_USAGES = MAX_USAGES
_MAX_CANDIDATES = MAX_CANDIDATES
_SCOPE = {}  # type: dict[str, object]
_HARVEST_AST_USAGES = True
_MAX_FUZZ_LITERALS_PER_CONDITION = 8
_MAX_FUZZ_VALUES_PER_VARIABLE = 4
_MAX_FUZZ_PROJECTIONS_PER_IMAGE = 8
_MAX_FUZZ_CONDITIONS_PER_IMAGE = 16
_SCRIPT_PLAY_AUDIT = False
_SCRIPT_PLAY_AUDIT_MAX_STATEMENTS = MAX_SCRIPT_PLAY_AUDIT_STATEMENTS
_SCRIPT_PLAY_AUDIT_ACTIVE = False
_SCRIPT_PLAY_STATEMENTS = 0
_SCRIPT_PLAY_OBSERVATIONS = []  # type: list[str]
_SCRIPT_PLAY_MISSING = set()  # type: set[str]

_IMAGES = []  # type: list[dict[str, object]]
_SCREENS = []  # type: list[dict[str, object]]
_CHARACTERS = []  # type: list[dict[str, object]]
_CHARACTER_ALIASES = []  # type: list[dict[str, object]]
_SPEAKER_OBSERVATIONS = []  # type: list[dict[str, object]]
_SHOW_CHARACTERS = {}  # type: dict[tuple[str, int], tuple[str, ...]]
_IMAGE_TAG_CHARACTERS = {}  # type: dict[str, tuple[str, ...]]
_CHARACTER_MAP = {}  # type: dict[str, object]
_USAGES = []  # type: list[dict[str, object]]
_PROOFS = []  # type: list[dict[str, object]]
_PROOF_CANDIDATES = []  # type: list[dict[str, object]]
_CANDIDATE_PROOFS = {}  # type: dict[str, str]
_STACK_PROOFS = {}  # type: dict[str, tuple[str, object, str, str]]
_USAGE_BY_ID = {}  # type: dict[str, dict[str, object]]
_DIAGNOSTICS = []  # type: list[str]
_LAYER_IDS = {}  # type: dict[int, str]
_IMAGE_NAMES = set()  # type: set[str]
_LAYERED_IMAGE_NAMES = set()  # type: set[str]
_SCREEN_NAMES = set()  # type: set[str]

_HOOKS_INSTALLED = False
_PYGAME = None
_FAST_RGBA_STATE = "unverified"
_PROOF_PNG_DIR = ""
_PROOF_DIR = ""
_PROGRESS_PATH = ""
_PROGRESS_LAST = -1
_PROGRESS_LAST_DETAIL = ""
_PROGRESS_TOTAL = 100
_ASSET_SIZES = {}  # type: dict[str, tuple[int, int]]
_TIMER = None
_CURRENT_CANDIDATE_ID = ""
_CURRENT_STATEMENT = ("", "", 0)

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ASSET_EXTENSIONS = frozenset(
    ("png", "jpg", "jpeg", "gif", "webp", "bmp", "tga", "avif")
)
_GEOMETRY_KEYS = frozenset(
    (
        "at",
        "transform",
        "pos",
        "position",
        "xpos",
        "ypos",
        "xanchor",
        "yanchor",
        "xoffset",
        "yoffset",
        "crop",
        "zoom",
        "zoom_x",
        "zoom_y",
        "rotate",
        "scale",
        "subpixel",
    )
)
_FILTER_KEYS = frozenset(("filter", "filters", "blur", "colorize", "matrixcolor"))
_ANIMATION_KEYS = frozenset(
    ("animation", "animated", "frame", "frames", "loop", "st", "at_time")
)


def _isfinite(value):
    """Cross-version replacement for math.isfinite (Python 2.7 has no isfinite)."""

    try:
        finite = math.isfinite
    except AttributeError:
        finite = lambda item: not (
            item != item or item in (float("inf"), float("-inf"))
        )
    return bool(finite(value))


def _atomic_replace(source, destination):
    """Atomically replace one file on Python 2.7 and Python 3.x."""

    replace = getattr(os, "replace", None)
    if replace is not None:
        replace(source, destination)
        return
    if os.name == "nt":  # pragma: no cover - Python 2 on Windows
        if os.path.exists(destination):
            os.remove(destination)
        os.rename(source, destination)
        return
    os.rename(source, destination)


def _sha256_text(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _write_progress(completed, total=None, detail=None):
    """Publish one best-effort probe checkpoint for the host progress bar."""

    global _PROGRESS_LAST
    global _PROGRESS_LAST_DETAIL
    if not _PROGRESS_PATH:
        return
    denominator = _PROGRESS_TOTAL if total is None else int(total)
    if denominator <= 0:
        return
    percent = (int(completed) * _PROGRESS_TOTAL) // denominator
    percent = max(0, min(percent, _PROGRESS_TOTAL))
    # A caller that does not pass ``detail`` keeps the previous label.  This
    # prevents an unlabeled checkpoint later in the pipeline from erasing the
    # fine-grained stage that actually identified a stall.
    detail_text = _PROGRESS_LAST_DETAIL if detail is None else str(detail)
    if percent == _PROGRESS_LAST and detail_text == _PROGRESS_LAST_DETAIL:
        return
    _PROGRESS_LAST = percent
    _PROGRESS_LAST_DETAIL = detail_text
    try:
        directory = os.path.dirname(_PROGRESS_PATH)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        temporary = "%s.tmp.%d" % (_PROGRESS_PATH, os.getpid())
        payload = {"completed": percent, "total": _PROGRESS_TOTAL}
        if detail_text:
            payload["detail"] = detail_text
        with io.open(temporary, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True))
        _atomic_replace(temporary, _PROGRESS_PATH)
    except Exception:
        pass


def _front_loaded_progress(start, end, index, total):
    """Map one item to a front-loaded checkpoint between two milestones.

    Large candidate sets would otherwise keep the integer progress bar pinned
    at ``start`` for hundreds of proofs.  A square-root curve still reaches
    ``end`` exactly at the last item, but publishes early movement while the
    first, usually most expensive, candidates are being proven.
    """

    count = int(total)
    if count <= 0:
        return int(end)
    fraction = min(1.0, max(0.0, (int(index) + 1) / count))
    value = int(int(start) + (int(end) - int(start)) * (fraction ** 0.5) + 0.999999)
    return max(int(start), min(int(end), value))


def _diagnose(message):
    text = str(message).replace("\r", " ").replace("\n", " ")[:600]
    if text and text not in _DIAGNOSTICS:
        _DIAGNOSTICS.append(text)


def _failure(prefix, exc):
    """Record a sanitized failure code without raw exception text.

    The code carries the exception class, a hash of its message, and the
    runtime call site that raised it.  The call site is a module and
    function name only, so it stays stable across Ren'Py versions while
    still identifying where a failure came from.
    """

    name = type(exc).__name__[:60]
    digest = _sha256_text(str(exc))[:12]
    _diagnose(prefix + ":" + name + ":" + digest + ":" + _failure_site(exc))


def _failure_site(exc):
    """Return the deepest runtime call site of one exception."""

    traceback = getattr(exc, "__traceback__", None)
    site = ""
    while traceback is not None:
        frame = traceback.tb_frame
        module = frame.f_globals.get("__name__", "")
        function = frame.f_code.co_name
        if module:
            site = str(module).rsplit(".", 1)[-1] + "." + str(function)
        traceback = traceback.tb_next
    return site or "unknown"


def _canonical_hash(payload):
    encoded = json.dumps(
        _safe(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _safe(value, depth=0, seen=None):
    if depth > MAX_DEPTH:
        return "<depth-limit>"
    if seen is None:
        seen = set()
    if value is None or isinstance(value, (bool, str)):
        if isinstance(value, str) and len(value) > MAX_STRING_CHARS:
            return value[:MAX_STRING_CHARS] + "..."
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not _isfinite(value):
            return None
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")[:MAX_STRING_CHARS]
    if isinstance(value, (list, tuple, set, frozenset)):
        marker = id(value)
        if marker in seen:
            return "<cycle>"
        next_seen = set(seen)
        next_seen.add(marker)
        items = list(value)
        if isinstance(value, (set, frozenset)):
            items.sort(key=_name_key)
        return [_safe(item, depth + 1, next_seen) for item in items[:MAX_ITEMS]]
    if hasattr(value, "items"):
        marker = id(value)
        if marker in seen:
            return "<cycle>"
        next_seen = set(seen)
        next_seen.add(marker)
        result = {}
        for key, item in list(value.items())[:MAX_ITEMS]:
            result[str(key)] = _safe(item, depth + 1, next_seen)
        return result
    if hasattr(value, "__dict__"):
        marker = id(value)
        if marker in seen:
            return "<cycle>"
        next_seen = set(seen)
        next_seen.add(marker)
        try:
            entries = list(vars(value).items())[:MAX_ITEMS]
        except Exception:
            entries = []
        result = {}
        for key, item in entries:
            result[str(key)] = _safe(item, depth + 1, next_seen)
        return result
    return _class_name(value)


def _to_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    return [value]


def _tuple_str(value, sort=False):
    items = [_safe_text(item) for item in _to_list(value)]
    items = [item for item in items if item]
    if sort:
        items.sort()
    return tuple(items)


def _safe_text(value):
    if isinstance(value, str):
        return value[:MAX_STRING_CHARS]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _safe_mapping(value):
    result = {}
    if value is None:
        return result
    if not hasattr(value, "items"):
        result["value"] = _safe(value)
        return result
    for key, item in list(value.items())[:MAX_ITEMS]:
        result[str(key)] = _safe(item)
    return result


def _name_key(name):
    if isinstance(name, (tuple, list)):
        return "/".join(str(part) for part in name)
    return str(name)


def _name_tuple(name):
    key = _name_key(name)
    if not key:
        return ()
    return tuple(key.split("/"))


def _class_name(value):
    if value is None:
        return ""
    return type(value).__name__


def _class_names(value):
    if value is None:
        return ()
    return tuple(cls.__name__ for cls in type(value).__mro__)


def _normalize_script_path(raw):
    text = str(raw or "").replace("\\", "/").strip()
    if not text:
        return None
    for prefix in ("game/", "../game/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    if text in _ACTIVE_SCRIPTS:
        return text
    base = text.rsplit("/", 1)[-1]
    if base in _ACTIVE_SCRIPTS:
        return base
    for script in _ACTIVE_SCRIPTS:
        if script.endswith("/" + text):
            return script
    return None


def _location_tuple(location):
    try:
        if isinstance(location, (tuple, list)) and len(location) >= 2:
            return str(location[0]), int(location[1] or 0)
    except Exception:
        pass
    return None, 0


def _statement_location_raw():
    context = renpy.game.context()
    for attr in ("current_node", "node"):
        node = getattr(context, attr, None)
        if node is None:
            continue
        filename = getattr(node, "filename", None)
        line = getattr(node, "linenumber", None)
        if line is None:
            line = getattr(node, "line", None)
        if filename is None:
            filename, line = _location_tuple(getattr(node, "location", None))
        if filename:
            return str(filename), int(line or 0)
    return "", 0


def _statement_loc():
    raw_file, raw_line = _statement_location_raw()
    script = _normalize_script_path(raw_file)
    if script is None and _CURRENT_STATEMENT[0]:
        script = _normalize_script_path(_CURRENT_STATEMENT[1])
        raw_line = _CURRENT_STATEMENT[2] or raw_line
    if script is None:
        return "", 0
    return script, int(raw_line or 0)


def _is_asset_string(text):
    if not isinstance(text, str) or not text:
        return False
    normalized = text.replace("\\", "/").strip()
    if normalized in _IMAGE_NAMES or _SHA256.fullmatch(normalized):
        return False
    if normalized.startswith("_("):
        return False
    if any(char.isspace() for char in normalized):
        return False
    tail = normalized.rsplit("/", 1)[-1]
    if "." not in tail or tail.startswith("."):
        return False
    suffix = tail.rsplit(".", 1)[-1].lower()
    return suffix in _ASSET_EXTENSIONS


def _displayable_source(value, depth=0, seen=None):
    if depth > MAX_DEPTH:
        return None
    if isinstance(value, str):
        text = value.replace("\\", "/").strip()
        return text if _is_asset_string(text) else None
    if value is None or isinstance(value, (bool, int, float)):
        return None
    marker = id(value)
    if seen is None:
        seen = set()
    if marker in seen:
        return None
    seen = set(seen)
    seen.add(marker)
    for attr in ("filename", "filename_", "path", "url"):
        candidate = getattr(value, attr, None)
        if isinstance(candidate, str):
            text = candidate.replace("\\", "/").strip()
            if _is_asset_string(text):
                return text
    identity = getattr(value, "identity", None)
    if isinstance(identity, (tuple, list)):
        for item in identity:
            if _is_asset_string(item):
                return item.replace("\\", "/")
    for attr in ("image", "child", "target", "d", "name", "_name"):
        source = _displayable_source(getattr(value, attr, None), depth + 1, seen)
        if source is not None:
            return source
    return None


def _displayable_value(value):
    if isinstance(value, str):
        text = value.replace("\\", "/")[:MAX_STRING_CHARS]
        return text if _is_asset_string(text) or text in _IMAGE_NAMES else ""
    source = _displayable_source(value)
    return source or ""


def _displayable_kind(value):
    if value is None:
        return "null"
    if isinstance(value, str):
        text = value.replace("\\", "/").strip()
        if text in _IMAGE_NAMES:
            return "image_name"
        return "image" if _is_asset_string(text) else "unknown"
    if hasattr(value, "render") or hasattr(value, "_duplicatable"):
        return "displayable"
    return "unknown"


def _displayable_size(value):
    for attr in ("size", "_offer_size"):
        candidate = getattr(value, attr, None)
        if isinstance(candidate, (tuple, list)) and len(candidate) == 2:
            try:
                width, height = int(candidate[0]), int(candidate[1])
            except (TypeError, ValueError):
                continue
            if width >= 0 and height >= 0:
                return [width, height]
    width = getattr(value, "width", None)
    height = getattr(value, "height", None)
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        return [int(width), int(height)]
    return None


def _pair_size(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    try:
        width, height = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        return None
    if width < 0 or height < 0:
        return None
    return [width, height]


def _condition_switch_arms(value):
    """Return the arms of a Runtime ``ConditionSwitch``-shaped wrapper.

    Only Ren'Py's own ``condition_switch_show`` callback with a list of
    ``(condition, displayable)`` pairs qualifies.  Other dynamic displayables
    keep their conservative treatment; resolving arbitrary callbacks on the
    host would be a guess about runtime behaviour.
    """

    if value is None:
        return None
    function = getattr(value, "function", None)
    if _function_name(function) != "condition_switch_show":
        return None
    args = getattr(value, "args", None)
    if not isinstance(args, (tuple, list)) or not args:
        return None
    arms = args[0]
    if not isinstance(arms, (list, tuple)) or not arms:
        return None
    for arm in arms:
        if not isinstance(arm, (list, tuple)) or len(arm) != 2:
            return None
        condition, displayable = arm
        if condition is not None and not isinstance(condition, str):
            return None
        if displayable is None:
            return None
    return arms


def _dynamic_displayable(value, depth=0, seen=None):
    """Return a nested ``ConditionSwitch`` wrapper without resolving it.

    A layered image's conditional layer is built as a positioned dynamic
    displayable that keeps every candidate arm alive until the layer renders.
    The probe asks the runtime for the selected arm, never the host; other
    dynamic displayables are deliberately left unresolved.
    """

    if value is None or depth > 4:
        return None
    if _condition_switch_arms(value) is not None:
        return value
    if seen is None:
        seen = set()
    marker = id(value)
    if marker in seen:
        return None
    seen = seen | {marker}
    for attr in ("child", "children"):
        nested = getattr(value, attr, None)
        if nested is None:
            continue
        if isinstance(nested, (list, tuple)):
            for item in nested:
                found = _dynamic_displayable(item, depth + 1, seen)
                if found is not None:
                    return found
            continue
        found = _dynamic_displayable(nested, depth + 1, seen)
        if found is not None:
            return found
    return None


def _resolve_condition_switch(value):
    """Resolve one ConditionSwitch under the currently active store projection.

    The callback is the runtime's own condition evaluator, so even project
    conditions and ``None`` defaults keep the runtime's pick.  The returned
    flag distinguishes a confirmed null pick from a failed evaluation.
    """

    if _condition_switch_arms(value) is None:
        return None, False
    function = getattr(value, "function", None)
    args = tuple(getattr(value, "args", ()) or ())
    kwargs = dict(getattr(value, "kwargs", {}) or {})
    try:
        result = function(0.0, 0.0, *args, **kwargs)
    except Exception as exc:
        _failure("condition_resolve_failed", exc)
        return None, False
    if isinstance(result, tuple):
        result = result[0] if result else None
    return result, True


def _resolve_layer_displayable(value):
    """Return the displayable a layer really shows for the current state.

    A conditional layer evaluates its condition against the store at render
    time.  The probe asks the runtime for that pick instead of deciding on
    the host, so the recorded stack is the one the runtime renders.
    """

    dynamic = _dynamic_displayable(value)
    if dynamic is None:
        return value
    result, resolved = _resolve_condition_switch(dynamic)
    return result if resolved else None


def _is_null_displayable(value):
    """Return True when a displayable shows nothing at all."""

    if value is None:
        return True
    for name in _class_names(value):
        if name.lower() == "null":
            return True
    return False


def _is_plain_asset_image(value):
    """Return True when a displayable is one unmodified asset image."""

    if value is None or type(value).__name__ != "Image":
        return False
    filename = getattr(value, "filename", None)
    return isinstance(filename, str) and _is_asset_string(filename)


def _asset_image_size(value):
    """Return the pixel size of one plain asset image."""

    filename = getattr(value, "filename", None)
    if not isinstance(filename, str) or not filename:
        return None
    cached = _ASSET_SIZES.get(filename)
    if cached is not None:
        return list(cached)
    loader = getattr(value, "load", None)
    if not callable(loader):
        return None
    try:
        loaded = loader()
    except Exception:
        return None
    size = _pair_size(getattr(loaded, "get_size", lambda: None)())
    if size is None:
        return None
    _ASSET_SIZES[filename] = (size[0], size[1])
    return [size[0], size[1]]


def _selected_layer_size(value, depth=0, seen=None):
    """Resolve the size of one already-selected layer without image lookup."""

    if value is None or depth > 3:
        return None
    if seen is None:
        seen = set()
    if id(value) in seen:
        return None
    seen.add(id(value))

    for attr in ("size", "_offer_size"):
        size = _pair_size(getattr(value, attr, None))
        if size is not None:
            return size
    width = getattr(value, "width", None)
    height = getattr(value, "height", None)
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        return [int(width), int(height)]
    get_size = getattr(value, "get_size", None)
    if callable(get_size):
        size = _pair_size(get_size())
        if size is not None:
            return size

    child = getattr(value, "child", None)
    size = _selected_layer_size(child, depth + 1, seen)
    if size is not None:
        return size

    loader = getattr(value, "load", None)
    if callable(loader) and type(value).__name__ in ("Image", "ImageBase"):
        try:
            loaded = loader()
            loaded_size = getattr(loaded, "get_size", None)
            if callable(loaded_size):
                return _pair_size(loaded_size())
        except Exception:
            return None
    return None


def _call_repr_info(value):
    method = getattr(value, "_repr_info", None)
    if not callable(method):
        return None
    try:
        return method()
    except Exception:
        return None


def _identity(value):
    if value is None:
        return ""
    identity = getattr(value, "identity", None)
    if identity is not None:
        return _canonical_hash({"kind": "identity", "value": identity})
    explicit_id = getattr(value, "id", None)
    if isinstance(explicit_id, str) and explicit_id:
        return _canonical_hash({"kind": "id", "value": explicit_id})
    return _canonical_hash(
        {
            "kind": "object",
            "classes": _class_names(value),
            "location": _safe(getattr(value, "_location", None)),
            "repr_info": _safe(_call_repr_info(value)),
            "fields": _safe(value),
        }
    )


def _displayable_descriptor(value):
    return {
        "kind": _displayable_kind(value),
        "value": _displayable_value(value),
        "identity": _identity(value),
        "size": _displayable_size(value),
        "class_name": _class_name(value),
        "metadata": {
            "classes": list(_class_names(value)),
            "source": _displayable_source(value),
        },
    }


def _function_name(value):
    if value is None:
        return None
    name = getattr(value, "__name__", None)
    if isinstance(name, str) and name:
        return name
    return _identity(value)


def _transform_names(value):
    result = []
    for item in _to_list(value):
        if isinstance(item, str):
            result.append(item)
            continue
        name = getattr(item, "__name__", None)
        if isinstance(name, str) and name:
            result.append("function:" + name)
        else:
            result.append(_identity(item))
    return tuple(result)


def _is_layered_image(value):
    return any(
        "layeredimage" in name.lower() for name in _class_names(value)
    )


def _find_layered_image(value, depth=0, seen=None):
    if depth > 4 or value is None:
        return None
    if seen is None:
        seen = set()
    marker = id(value)
    if marker in seen:
        return None
    seen = set(seen)
    seen.add(marker)
    if _is_layered_image(value):
        return value
    for attr in ("image", "target", "function"):
        result = _find_layered_image(getattr(value, attr, None), depth + 1, seen)
        if result is not None:
            return result
    return None


def _layer_type(value):
    for name in _class_names(value):
        if name in ("Attribute", "Condition", "ConditionGroup", "Always"):
            return name
        lowered = name.lower()
        if "conditiongroup" in lowered:
            return "ConditionGroup"
        if "condition" in lowered:
            return "Condition"
        if "attribute" in lowered:
            return "Attribute"
        if "always" in lowered:
            return "Always"
    return "unknown"


def _layer_id(image_name, index, layer):
    payload = {
        "image": image_name,
        "index": index,
        "type": _layer_type(layer),
        "identity": _identity(layer),
    }
    return "L%04d-%s" % (index, _canonical_hash(payload)[:20])


def _condition_definition(condition):
    condition_source = getattr(condition, "condition", None)
    return {
        "condition": None if condition_source is None else _safe_text(condition_source),
        "image": _displayable_descriptor(getattr(condition, "image", None)),
        "if_all": _tuple_str(getattr(condition, "if_all", ())),
        "if_any": _tuple_str(getattr(condition, "if_any", ())),
        "if_not": _tuple_str(getattr(condition, "if_not", ())),
        "at": _transform_names(getattr(condition, "at", ())),
        "transform_args": _safe_mapping(getattr(condition, "transform_args", {})),
        "group_args": _safe_mapping(getattr(condition, "group_args", {})),
        "metadata": {
            "identity": _identity(condition),
            "classes": list(_class_names(condition)),
        },
    }


def _layer_location(layer):
    for attr in ("location", "_location"):
        location = _location_tuple(getattr(layer, attr, None))
        if location[0]:
            return location
    return _location_tuple(getattr(getattr(layer, "image", None), "_location", None))


def _layer_definition(image_name, index, layer):
    layer_id = _layer_id(image_name, index, layer)
    _LAYER_IDS[id(layer)] = layer_id
    layer_type = _layer_type(layer)

    conditions = []
    if layer_type == "ConditionGroup":
        for condition in _to_list(getattr(layer, "conditions", ())):
            conditions.append(_condition_definition(condition))
    elif layer_type == "Condition":
        conditions.append(_condition_definition(layer))

    source = _displayable_source(getattr(layer, "image", None))
    if source is None:
        for condition in conditions:
            candidate = condition["image"].get("value")
            if candidate and _is_asset_string(candidate):
                source = candidate
                break

    defaults = []
    if getattr(layer, "default", False):
        attribute = _safe_text(getattr(layer, "attribute", None))
        if attribute:
            defaults.append(attribute)
    defaults.extend(_tuple_str(getattr(layer, "defaults", ()), sort=True))

    source_file, source_line = _layer_location(layer)
    source_file = _normalize_script_path(source_file)
    transform_args = _safe_mapping(getattr(layer, "transform_args", {}))
    group_args = _safe_mapping(getattr(layer, "group_args", {}))
    fixed_args = _safe_mapping(getattr(layer, "fixed_args", {}))
    size = _displayable_size(getattr(layer, "image", None))
    if size is None:
        for condition in conditions:
            size = condition["image"].get("size")
            if size is not None:
                break

    return {
        "layer_id": layer_id,
        "layer_type": layer_type,
        "source": source,
        "group": _safe_text(getattr(layer, "group", None)) or None,
        "attribute": _safe_text(getattr(layer, "attribute", None)) or None,
        "raw_attribute": _safe_text(getattr(layer, "raw_attribute", None)) or None,
        "variant": _safe_text(getattr(layer, "variant", None)) or None,
        "default": bool(getattr(layer, "default", False)),
        "conditions": conditions,
        "defaults": tuple(sorted(set(defaults))),
        "banned": (),
        "attribute_function": _function_name(
            getattr(layer, "attribute_function", None)
        ),
        "at": _transform_names(getattr(layer, "at", ())),
        "transform_args": transform_args,
        "group_args": group_args,
        "fixed_args": fixed_args,
        "if_all": _tuple_str(getattr(layer, "if_all", ()), sort=True),
        "if_any": _tuple_str(getattr(layer, "if_any", ()), sort=True),
        "if_not": _tuple_str(getattr(layer, "if_not", ()), sort=True),
        "size": size,
        "source_file": source_file,
        "source_line": source_line,
        "identity": _identity(layer),
        "metadata": {
            "classes": list(_class_names(layer)),
            "has_get_displayable": callable(getattr(layer, "get_displayable", None)),
            "condition_count": len(conditions),
        },
    }


def _collect_sources(value, output, depth=0, seen=None):
    if depth > MAX_DEPTH:
        return
    if seen is None:
        seen = set()
    source = _displayable_source(value)
    if source is not None and source not in output:
        output.append(source)
    if isinstance(value, (str, bytes)) or value is None:
        return
    if isinstance(value, (bool, int, float)):
        return
    marker = id(value)
    if marker in seen:
        return
    seen = set(seen)
    seen.add(marker)
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in list(value)[:MAX_ITEMS]:
            _collect_sources(item, output, depth + 1, seen)
        return
    if hasattr(value, "items"):
        for item in list(value.items())[:MAX_ITEMS]:
            _collect_sources(item[1], output, depth + 1, seen)
        return
    for attr in ("layers", "conditions", "image", "child", "target", "children"):
        _collect_sources(getattr(value, attr, None), output, depth + 1, seen)
    visitor = getattr(value, "visit", None)
    if callable(visitor):
        try:
            for child in visitor():
                _collect_sources(child, output, depth + 1, seen)
        except Exception as exc:
            _failure("source_visit_failed", exc)


def _own_source(value):
    """Return an asset path attached to one displayable, without recursing."""

    if isinstance(value, str):
        text = value.replace("\\", "/").strip()
        return text if _is_asset_string(text) else None
    if value is None or isinstance(value, (bool, int, float)):
        return None
    for attr in ("filename", "filename_", "path", "url"):
        candidate = getattr(value, attr, None)
        if isinstance(candidate, str):
            text = candidate.replace("\\", "/").strip()
            if _is_asset_string(text):
                return text
    identity = getattr(value, "identity", None)
    if isinstance(identity, (tuple, list)):
        for item in identity:
            if isinstance(item, str) and _is_asset_string(item):
                return item.replace("\\", "/")
    return None


def _safe_number(value, default=0.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if not _isfinite(float(value)):
        return default
    return float(value)


def _safe_crop(value):
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    try:
        crop = tuple(int(item) for item in value)
    except (TypeError, ValueError):
        return None
    if any(item < 0 for item in crop):
        return None
    return list(crop)


def _child_displayables(value):
    """Return the structural children of one displayable in stable order."""

    children = []
    visitor = getattr(value, "visit", None)
    if callable(visitor):
        try:
            for child in visitor():
                children.append(child)
            return children
        except Exception as exc:
            _failure("stack_visit_failed", exc)
    for attr in ("children", "child", "layers", "conditions"):
        nested = getattr(value, attr, None)
        if isinstance(nested, (list, tuple)):
            children.extend(list(nested)[:MAX_ITEMS])
        elif nested is not None:
            children.append(nested)
        if children:
            break
    return children


def _stack_properties(value, inherited):
    """Merge one displayable's static geometry into the inherited state."""

    props = dict(inherited)
    for key, attr in (
        ("xoffset", "xoffset"),
        ("yoffset", "yoffset"),
        ("xpos", "xpos"),
        ("ypos", "ypos"),
        ("xalign", "xalign"),
        ("yalign", "yalign"),
    ):
        raw = getattr(value, attr, None)
        if raw is not None:
            props[key] = _safe_number(raw, props.get(key, 0.0))
    raw_zoom = getattr(value, "zoom", None)
    if raw_zoom is None:
        zoom_x = getattr(value, "zoom_x", None)
        zoom_y = getattr(value, "zoom_y", None)
        if zoom_x is not None and zoom_x == zoom_y:
            raw_zoom = zoom_x
    if raw_zoom is not None:
        zoom = _safe_number(raw_zoom, 1.0)
        if zoom > 0:
            props["zoom"] = zoom
    raw_crop = getattr(value, "crop", None)
    crop = _safe_crop(raw_crop)
    if crop is not None:
        props["crop"] = crop
    raw_alpha = getattr(value, "alpha", None)
    if raw_alpha is not None:
        props["alpha"] = _safe_number(raw_alpha, 1.0)
    raw_blend = getattr(value, "blend", None)
    if isinstance(raw_blend, str) and raw_blend:
        props["blend"] = raw_blend
    raw_matrixcolor = getattr(value, "matrixcolor", None)
    if raw_matrixcolor is not None and raw_matrixcolor is not False:
        if isinstance(raw_matrixcolor, str):
            props["matrixcolor"] = raw_matrixcolor
        else:
            props["matrixcolor"] = _class_name(raw_matrixcolor) or "unsupported"
    return props


_PLACEMENT_KEYS = (
    "xpos",
    "ypos",
    "xanchor",
    "yanchor",
    "xoffset",
    "yoffset",
    "subpixel",
)


def _placement_values(value, props):
    """Read one node's authoritative placement tuple from the runtime.

    A runtime that cannot report placement before first render falls back to
    the static properties already merged by ``_stack_properties``; ``xalign``
    and ``yalign`` are included there because they are anchors and must not be
    silently dropped from the stack identity.
    """

    getter = getattr(value, "get_placement", None)
    if callable(getter):
        try:
            placement = getter()
        except Exception:
            placement = None
        if isinstance(placement, (tuple, list)) and len(placement) == 7:
            return tuple(placement)
    xanchor = props.get("xanchor")
    if xanchor is None:
        xanchor = props.get("xalign")
    yanchor = props.get("yanchor")
    if yanchor is None:
        yanchor = props.get("yalign")
    return (
        props.get("xpos"),
        props.get("ypos"),
        xanchor,
        yanchor,
        props.get("xoffset"),
        props.get("yoffset"),
        props.get("subpixel"),
    )


def _finite_number(value):
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if _isfinite(number) else None


def _placement_is_host_exact(placement):
    """Return whether the host offset-only compositor reproduces a placement."""

    if placement is None or len(placement) != 7:
        return False
    xpos, ypos, xanchor, yanchor, xoffset, yoffset, subpixel = placement
    for value in (xpos, ypos, xanchor, yanchor):
        number = _finite_number(value)
        if number is None or abs(number) > 1e-9:
            return False
    for value in (xoffset, yoffset):
        number = _finite_number(value)
        if number is None or abs(number - round(number)) > 1e-9:
            return False
    return subpixel is None or subpixel is False


def _stack_is_host_composable(value, props):
    """Return False when a displayable needs the runtime's Tier 2 renderer."""

    # The exact wrapper is resolved by ``_resolved_layer_stack`` before the
    # selected arm is walked, so its runtime class name is not evidence of
    # unresolved dynamic content.  Every geometry/effect guard below still
    # applies to the properties inherited from its ancestors.
    resolved_condition_switch = _condition_switch_arms(value) is not None
    name = _class_name(value).casefold()
    if not resolved_condition_switch:
        for marker in ("movie", "live2d", "text", "video", "dynamic", "atl"):
            if marker in name:
                return False
    for attr in ("matrixcolor", "matrix", "filter", "filters", "blur", "colorize"):
        candidate = getattr(value, attr, None)
        if candidate is not None and candidate is not False:
            return False
    if props.get("matrixcolor") is not None:
        return False
    if props.get("blend") not in (None, "normal"):
        return False
    if props.get("crop") is not None:
        crop = props["crop"]
        if crop[0] > crop[2] or crop[1] > crop[3]:
            return False
    for key in ("rotate", "angle", "subpixel"):
        raw = getattr(value, key, None)
        if raw is not None and _safe_number(raw, 0.0) != 0.0:
            return False
    if _contains_dynamic_content(value):
        return False
    return True


def _resolved_layer_stack(displayable, canvas=None):
    """Resolve one displayable into its exact in-memory raster layer stack.

    This is the in-runtime tree walk that replaces host-side displayable
    reimplementation.  No pixels are rendered: only the resolved leaf assets,
    their geometry, placement, and blend flags are recorded.  A
    ``ConditionSwitch``-shaped wrapper is resolved through the runtime under
    the active store projection; other dynamic displayables stay unsupported.
    Every occurrence of a source is retained, because Ren'Py draws repeated
    layers repeatedly and their alpha accumulates on the proof surface.
    """

    stack = {
        "canvas": list(canvas) if canvas else [0, 0],
        "layers": [],
        "host_capable": True,
        "placement_valid": True,
        "placement_invalid": [],
        "condition_switch_resolved": 0,
        "condition_switch_unresolved": 0,
    }
    supported = True
    placement_valid = True
    active = set()

    def walk(node, props, depth):
        nonlocal placement_valid
        nonlocal_supported = True
        if depth > MAX_DEPTH or node is None:
            return True
        if isinstance(node, (bool, int, float, bytes)):
            return True
        marker = id(node)
        if marker in active:
            return True
        active.add(marker)
        try:
            current = _stack_properties(node, props)
            placement = _placement_values(node, current)
            current["placement"] = _safe(placement)
            if not _placement_is_host_exact(placement):
                placement_valid = False
                nonlocal_supported = False
                if len(stack["placement_invalid"]) < 8:
                    stack["placement_invalid"].append(
                        {
                            "class": _class_name(node),
                            "placement": _safe(placement),
                            "source": _own_source(node),
                        }
                    )

            if _condition_switch_arms(node) is not None:
                selected, resolved = _resolve_condition_switch(node)
                if not resolved:
                    stack["condition_switch_unresolved"] += 1
                    return False
                stack["condition_switch_resolved"] += 1
                if (
                    selected is not None
                    and not _is_null_displayable(selected)
                    and not walk(selected, current, depth + 1)
                ):
                    nonlocal_supported = False
                return nonlocal_supported

            if not _stack_is_host_composable(node, current):
                nonlocal_supported = False
            source = _own_source(node)
            if source is not None:
                stack["layers"].append(
                    {
                        "path": source,
                        "pos": [
                            _safe_number(current.get("xoffset", 0.0)),
                            _safe_number(current.get("yoffset", 0.0)),
                        ],
                        "crop": list(current["crop"])
                        if current.get("crop")
                        else None,
                        "alpha": max(
                            0.0,
                            min(
                                1.0,
                                _safe_number(current.get("alpha", 1.0), 1.0),
                            ),
                        ),
                        "zoom": _safe_number(current.get("zoom", 1.0), 1.0),
                        "matrixcolor": current.get("matrixcolor"),
                        "blend": current.get("blend"),
                        "placement": current.get("placement"),
                    }
                )
            for child in _child_displayables(node):
                if not walk(child, current, depth + 1):
                    nonlocal_supported = False
            return nonlocal_supported
        finally:
            active.discard(marker)

    supported = walk(displayable, {}, 0)
    stack["placement_valid"] = bool(placement_valid)
    stack["placement_hash"] = _canonical_hash(
        [layer.get("placement") for layer in stack["layers"]]
    )
    stack["host_capable"] = bool(supported)
    return stack, supported


def _stack_key_for(proof, render_size, displayable, canvas_size=None):
    """Return the pre-render dedupe key for one resolved displayable."""

    if displayable is None:
        return None
    canvas = canvas_size or render_size or proof.get("output_size") or ()
    try:
        canvas = (int(canvas[0]), int(canvas[1]))
    except (TypeError, ValueError, IndexError):
        canvas = (int(renpy.config.screen_width), int(renpy.config.screen_height))
    stack, _supported = _resolved_layer_stack(displayable, canvas)
    # A stack that the host compositor cannot reproduce is still a real,
    # deduplicable runtime state: it is routed to the Ren'Py tier by the
    # ``host_capable`` guard.  Only a stack with no resolved asset leaves has
    # no content address and cannot become a recipe.
    if not stack["layers"]:
        return None
    return _canonical_hash(stack), stack


def _character_classes():
    """Return the runtime's Character classes without guessing by name alone."""

    found = []
    modules = [getattr(renpy, "store", None), sys.modules.get("renpy.character")]
    for module in modules:
        if module is None:
            continue
        for name in ("ADVCharacter", "Character"):
            candidate = getattr(module, name, None)
            if isinstance(candidate, type) and candidate not in found:
                found.append(candidate)
    return tuple(found)


def _character_slug(value):
    tokens = re.findall(r"[a-z0-9]+", _safe_text(value).casefold())
    return "-".join(tokens) if tokens else "character"


def _store_label(value):
    text = str(value or "store")
    prefix = "store."
    if text.startswith(prefix):
        return text[len(prefix) :]
    return text


def _variable_label(store_label, variable):
    return variable if store_label == "store" else store_label + "." + variable


def _iter_ast_statements():
    script = getattr(renpy, "game", None)
    parsed = getattr(getattr(script, "script", None), "all_stmts", ())
    return _to_list(parsed)


def _ast_node_types(names):
    module = getattr(renpy, "ast", None)
    result = []
    for name in names:
        candidate = getattr(module, name, None)
        if isinstance(candidate, type):
            result.append(candidate)
    return tuple(result)


def _ast_define_locations():
    """Map ``(store, variable)`` to the active script line that defines it."""

    define_types = _ast_node_types(("Define",))
    locations = {}
    for node in _iter_ast_statements():
        if not define_types or not isinstance(node, define_types):
            continue
        script = _normalize_script_path(getattr(node, "filename", ""))
        if script is None:
            continue
        variable = _safe_text(getattr(node, "varname", ""))
        if not variable:
            continue
        key = (_store_label(getattr(node, "store", "store")), variable)
        if key not in locations:
            locations[key] = (script, int(getattr(node, "linenumber", 0) or 0))
    return locations


def _character_display_name(value):
    for item in _to_list(getattr(value, "name", None)):
        text = _safe_text(item)
        if text:
            return text
    return ""


def _runtime_image_tags():
    """Return runtime-confirmed image tags as ``{lowercase: actual}``."""

    tags = {}
    image_module = getattr(renpy, "display", None)
    image_module = getattr(image_module, "image", None)
    exports = getattr(renpy, "exports", None)
    available = getattr(image_module, "get_available_image_tags", None)
    if not callable(available):
        available = getattr(exports, "get_available_image_tags", None)
    if callable(available):
        for item in _to_list(available()):
            text = _safe_text(item)
            if text:
                tags.setdefault(text.casefold(), text)
    list_images = getattr(image_module, "list_images", None)
    if not callable(list_images):
        list_images = getattr(exports, "list_images", None)
    if callable(list_images):
        for item in _to_list(list_images()):
            tokens = str(_name_key(item)).split("/")
            if tokens and tokens[0]:
                tags.setdefault(tokens[0].casefold(), tokens[0])
    can_show = getattr(exports, "can_show", None)
    if callable(can_show):
        for key in list(tags)[:MAX_CHARACTERS]:
            try:
                if not can_show((tags[key],)):
                    tags.pop(key, None)
            except Exception:
                tags.pop(key, None)
    return tags


def _add_alias(entries, seen, character_id, alias, alias_kind, source, confidence, script="", line=0):
    text = _safe_text(alias)
    if not text:
        return
    key = (text.casefold(), alias_kind, character_id)
    if key in seen:
        return
    seen.add(key)
    entries.append(
        {
            "alias": text,
            "alias_kind": alias_kind,
            "character_id": character_id,
            "confidence": confidence,
            "source": source,
            "script": script,
            "line": int(line or 0),
        }
    )


def _collect_runtime_characters():
    """Discover Character objects from the authoritative runtime stores."""

    classes = _character_classes()
    if not classes:
        _diagnose("character_class_unavailable")
        return []
    definitions = _ast_define_locations()
    identities = {}
    try:
        stores = list(getattr(renpy.python, "store_dicts", {}).items())
    except Exception:
        stores = []
    for store_name, mapping in stores:
        if not hasattr(mapping, "items"):
            continue
        store_label = _store_label(store_name)
        uncurated_seen = 0
        for variable, value in list(mapping.items()):
            name = _safe_text(variable)
            defined = (store_label, name) in definitions
            if not defined:
                # Only the AST-seeded pass is unbounded.  Runtime-created
                # objects still get a bounded discovery window so a large
                # store cannot flood the manifest with unrelated values.
                uncurated_seen += 1
                if uncurated_seen > MAX_ITEMS:
                    continue
            if not isinstance(value, classes):
                continue
            if not name or name.startswith("_") or name in ("adv", "Character", "ADVCharacter"):
                continue
            marker = id(value)
            identity = identities.get(marker)
            if identity is None:
                if len(identities) >= MAX_CHARACTERS:
                    _diagnose("character_limit_exceeded")
                    break
                identity = {
                    "object": value,
                    "display_name": _character_display_name(value),
                    "image_tag": _safe_text(getattr(value, "image_tag", None)),
                    "class_name": type(value).__name__,
                    "aliases": [],
                    "diagnostics": [],
                    "source_file": "",
                    "source_line": 0,
                }
                identities[marker] = identity
            label = _variable_label(store_label, name)
            alias_kind = "store_variable" if store_label == "store" else "namespaced_variable"
            identity["aliases"].append((label, alias_kind, store_label))
            location = definitions.get((store_label, name))
            if location is not None and not identity["source_file"]:
                identity["source_file"], identity["source_line"] = location
    return list(identities.values())


def _curated_character_entries():
    entries = _CHARACTER_MAP.get("characters") if isinstance(_CHARACTER_MAP, dict) else ()
    return [item for item in _to_list(entries) if isinstance(item, dict)]


def _speaker_target(who, speaker_aliases, curated_aliases, runtime_by_id):
    """Resolve one Say speaker token using the runtime, then aliases."""

    if who is None:
        return "narration", "", None
    eval_who = getattr(getattr(renpy, "ast", None), "eval_who", None)
    if callable(eval_who) and isinstance(who, str):
        try:
            evaluated = eval_who(who)
        except Exception:
            evaluated = None
        if evaluated is not None:
            marker = id(evaluated)
            if marker in runtime_by_id:
                label = _safe_text(who).strip()
                return "character", label or runtime_by_id[marker], runtime_by_id[marker]
            if isinstance(evaluated, str):
                alias = evaluated.strip()
                if not alias:
                    return "narration", "", None
                matches = speaker_aliases.get(alias.casefold(), set())
                if len(matches) == 1:
                    return "character", alias, next(iter(matches))
                curated = curated_aliases.get(alias.casefold())
                if curated:
                    return "character", alias, curated
                return "quoted_name", alias, None
    if not isinstance(who, str):
        return "expression", _safe_text(who), None
    raw = who.strip()
    if not raw:
        return "narration", "", None
    value, literal = _ast_literal(raw)
    if literal and isinstance(value, str):
        alias = value.strip()
        if not alias:
            return "narration", "", None
        matches = speaker_aliases.get(alias.casefold(), set())
        if len(matches) == 1:
            return "character", alias, next(iter(matches))
        curated = curated_aliases.get(alias.casefold())
        if curated:
            return "character", alias, curated
        return "quoted_name", alias, None
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$", raw):
        matches = speaker_aliases.get(raw.casefold(), set())
        if len(matches) == 1:
            return "character", raw, next(iter(matches))
        return "character", raw, None
    return "expression", raw[:MAX_STRING_CHARS], None


def _harvest_characters():
    """Harvest character identities, aliases, and speaker evidence.

    Character objects and Ren'Py AST statements are the only sources of truth.
    The curated JSON map contributes identities that have no runtime object and
    is recorded on every record it touches.
    """

    global _CHARACTERS
    global _CHARACTER_ALIASES
    global _SPEAKER_OBSERVATIONS
    global _SHOW_CHARACTERS
    global _IMAGE_TAG_CHARACTERS

    records = []
    record_by_id = {}
    alias_entries = []
    alias_keys = set()
    used_ids = set()
    used_slugs = set()
    speaker_aliases = {}  # type: dict[str, set[str]]
    display_aliases = {}  # type: dict[str, set[str]]
    tag_aliases = {}  # type: dict[str, set[str]]
    curated_aliases = {}  # type: dict[str, str]

    def add_speaker_alias(alias, character_id):
        speaker_aliases.setdefault(alias.casefold(), set()).add(character_id)

    def add_display_alias(alias, character_id):
        display_aliases.setdefault(alias.casefold(), set()).add(character_id)

    def add_tag_alias(alias, character_id):
        tag_aliases.setdefault(alias.casefold(), set()).add(character_id)

    for item in _curated_character_entries():
        character_id = _safe_text(item.get("character_id"))
        slug = _safe_text(item.get("slug")) or _character_slug(character_id)
        if not character_id or character_id in used_ids or slug in used_slugs:
            _diagnose("curated_character_skipped")
            continue
        used_ids.add(character_id)
        used_slugs.add(slug)
        provenance = _safe_text(item.get("provenance")) or "curated"
        label = _safe_text(item.get("display_name")) or character_id
        record = {
            "character_id": character_id,
            "slug": slug,
            "display_name": label,
            "status": "curated",
            "image_tags": (),
            "say_count": 0,
            "say_with_image_count": 0,
            "source_file": "",
            "source_line": 0,
            "class_name": "",
            "primary_alias": "",
            "provenance": provenance,
            "diagnostics": [],
        }
        records.append(record)
        record_by_id[character_id] = record
        aliases = item.get("aliases") or ()
        if isinstance(aliases, str):
            aliases = (aliases,)
        for alias in _to_list(aliases)[:MAX_CHARACTER_ALIASES]:
            text = _safe_text(alias)
            if not text:
                continue
            _add_alias(
                alias_entries,
                alias_keys,
                character_id,
                text,
                "curated",
                "curated",
                "curated",
            )
            add_speaker_alias(text, character_id)
            curated_aliases[text.casefold()] = character_id
        add_display_alias(label, character_id)

    runtime = _collect_runtime_characters()
    runtime_tags = _runtime_image_tags()
    runtime_by_id = {}
    for identity in runtime:
        display = identity["display_name"]
        primary = ""
        for alias, _kind, _store in identity["aliases"]:
            if alias and "." not in alias:
                primary = alias
                break
        base = _character_slug(display or primary)
        character_id = base
        if character_id in used_ids:
            character_id = base + "-" + _canonical_hash(
                {"display": display, "aliases": [item[0] for item in identity["aliases"]]}
            )[:8]
        slug = character_id
        while slug in used_slugs:
            slug = slug + "-c"
        used_ids.add(character_id)
        used_slugs.add(slug)
        image_tag = identity["image_tag"]
        status = "runtime" if image_tag else "unbound"
        diagnostics = list(identity["diagnostics"])
        if image_tag and image_tag.casefold() not in runtime_tags:
            diagnostics.append("image_tag_unavailable:" + image_tag)
        provenance = "runtime:store"
        record = {
            "character_id": character_id,
            "slug": slug,
            "display_name": display or primary,
            "status": status,
            "image_tags": (image_tag,) if image_tag else (),
            "say_count": 0,
            "say_with_image_count": 0,
            "source_file": identity["source_file"],
            "source_line": identity["source_line"],
            "class_name": identity["class_name"],
            "primary_alias": primary,
            "provenance": provenance,
            "diagnostics": diagnostics,
        }
        records.append(record)
        record_by_id[character_id] = record
        runtime_by_id[id(identity["object"])] = character_id
        for alias, alias_kind, store_label in identity["aliases"]:
            script = identity["source_file"] if identity["source_file"] == store_label else ""
            _add_alias(
                alias_entries,
                alias_keys,
                character_id,
                alias,
                alias_kind,
                store_label,
                "runtime",
                identity["source_file"],
                identity["source_line"],
            )
            add_speaker_alias(alias, character_id)
        if display:
            _add_alias(
                alias_entries,
                alias_keys,
                character_id,
                display,
                "display_name",
                "runtime",
                "runtime",
                identity["source_file"],
                identity["source_line"],
            )
            add_display_alias(display, character_id)
        if image_tag:
            _add_alias(
                alias_entries,
                alias_keys,
                character_id,
                image_tag,
                "image_tag",
                "runtime",
                "runtime",
                identity["source_file"],
                identity["source_line"],
            )
            add_tag_alias(image_tag, character_id)

    for alias, ids in list(display_aliases.items()) + list(tag_aliases.items()):
        if len(ids) < 2:
            continue
        for character_id in sorted(ids):
            record = record_by_id.get(character_id)
            if record is not None:
                record["status"] = "ambiguous"
                record["diagnostics"].append("ambiguous_alias:" + alias)
        for entry in alias_entries:
            if entry["alias"].casefold() == alias and entry["character_id"] in ids:
                entry["confidence"] = "ambiguous"

    image_tag_characters = {}  # type: dict[str, tuple[str, ...]]
    for tag, ids in tag_aliases.items():
        if len(ids) == 1:
            image_tag_characters[tag] = tuple(sorted(ids))

    show_characters = {}  # type: dict[tuple[str, int], tuple[str, ...]]
    if _HARVEST_AST_USAGES:
        show_types = _ast_node_types(("Show", "Scene"))
        for node in _iter_ast_statements():
            if not show_types or not isinstance(node, show_types):
                continue
            script = _normalize_script_path(getattr(node, "filename", ""))
            if script is None:
                continue
            tag = _imspec_tag(getattr(node, "imspec", None))
            if not tag:
                continue
            matches = image_tag_characters.get(tag.casefold(), ())
            if matches:
                line = int(getattr(node, "linenumber", 0) or 0)
                show_characters[(script, line)] = matches

    observations = {}
    say_types = _ast_node_types(("Say",))
    for node in _iter_ast_statements():
        if not say_types or not isinstance(node, say_types):
            continue
        script = _normalize_script_path(getattr(node, "filename", ""))
        if script is None:
            continue
        who = getattr(node, "who", None)
        resolution, alias, matched = _speaker_target(
            who, speaker_aliases, curated_aliases, runtime_by_id
        )
        if not alias:
            continue
        line = int(getattr(node, "linenumber", 0) or 0)
        with_image = bool(
            getattr(node, "attributes", None) or getattr(node, "temporary_attributes", None)
        )
        if matched is not None:
            record = record_by_id.get(matched)
            if record is not None:
                record["say_count"] += 1
                if with_image:
                    record["say_with_image_count"] += 1
        key = (alias, resolution, matched or "")
        observation = observations.get(key)
        if observation is None:
            if len(observations) >= MAX_SPEAKER_OBSERVATIONS:
                _diagnose("speaker_observation_limit_exceeded")
                continue
            observation = {
                "alias": alias[:MAX_STRING_CHARS],
                "count": 0,
                "script": script,
                "line": line,
                "resolution": resolution,
                "matched_character_id": matched,
                "say_with_image_count": 0,
            }
            observations[key] = observation
        observation["count"] += 1
        if with_image:
            observation["say_with_image_count"] += 1
        if line < observation["line"]:
            observation["script"] = script
            observation["line"] = line

    aliases_by_character = {}  # type: dict[str, set[str]]
    for entry in alias_entries:
        aliases_by_character.setdefault(entry["character_id"], set()).add(entry["alias"])
    for record in records:
        record["aliases"] = tuple(sorted(aliases_by_character.get(record["character_id"], ())))
        record["diagnostics"] = tuple(sorted(set(record["diagnostics"])))

    _CHARACTERS = tuple(
        {
            "character_id": item["character_id"],
            "slug": item["slug"],
            "display_name": item["display_name"],
            "status": item["status"],
            "aliases": item["aliases"],
            "image_tags": item["image_tags"],
            "say_count": item["say_count"],
            "say_with_image_count": item["say_with_image_count"],
            "source_file": item["source_file"],
            "source_line": item["source_line"],
            "class_name": item["class_name"],
            "primary_alias": item["primary_alias"],
            "provenance": item["provenance"],
            "diagnostics": item["diagnostics"],
        }
        for item in sorted(records, key=lambda item: item["character_id"])
    )
    _CHARACTER_ALIASES = tuple(
        sorted(
            alias_entries,
            key=lambda item: (
                item["alias"].casefold(),
                item["alias_kind"],
                item["character_id"],
            ),
        )
    )[:MAX_CHARACTER_ALIASES]
    _SPEAKER_OBSERVATIONS = tuple(
        sorted(
            observations.values(),
            key=lambda item: (
                item["alias"].casefold(),
                item["resolution"],
                item["matched_character_id"] or "",
            ),
        )
    )
    _SHOW_CHARACTERS = show_characters
    _IMAGE_TAG_CHARACTERS = image_tag_characters


def _extract_images():
    registry = getattr(renpy.display.image, "images", {})
    items = list(registry.items()) if hasattr(registry, "items") else []
    items.sort(key=lambda item: _name_key(item[0]))
    _IMAGE_NAMES = set(_name_key(item[0]) for item in items)

    images = []
    for raw_name, displayable in items:
        name = _name_key(raw_name)
        layered = _find_layered_image(displayable)
        layers = []
        attributes = []
        groups = []
        attribute_to_groups = {}
        group_to_attributes = {}
        at = ()
        transform_args = {}
        fixed_args = {}
        offer_screen = None
        image_format = None
        format_function = None
        attribute_function = None
        source_file = None
        source_line = 0

        if layered is not None:
            for index, layer in enumerate(_to_list(getattr(layered, "layers", ()))):
                layers.append(_layer_definition(name, index, layer))
            attributes = sorted(
                set(
                    _safe_text(getattr(layer, "attribute", None))
                    for layer in _to_list(getattr(layered, "attributes", ()))
                )
            )
            attributes = [item for item in attributes if item]
            attribute_to_groups = {
                str(key): tuple(sorted(_safe_text(value) for value in _to_list(values)))
                for key, values in getattr(layered, "attribute_to_groups", {}).items()
            }
            attribute_to_groups = {
                key: tuple(value for value in values if value)
                for key, values in attribute_to_groups.items()
            }
            group_to_attributes = {
                str(key): tuple(sorted(_safe_text(value) for value in _to_list(values)))
                for key, values in getattr(layered, "group_to_attributes", {}).items()
            }
            group_to_attributes = {
                key: tuple(value for value in values if value)
                for key, values in group_to_attributes.items()
            }
            groups = sorted(
                set(group_to_attributes)
                | set(
                    group
                    for values in attribute_to_groups.values()
                    for group in values
                )
            )
            at = _transform_names(getattr(layered, "at", ()))
            transform_args = _safe_mapping(getattr(layered, "transform_args", {}))
            fixed_args = _safe_mapping(getattr(layered, "fixed_args", {}))
            offer_screen = getattr(layered, "offer_screen", None)
            if not isinstance(offer_screen, bool):
                offer_screen = None
            image_format = _safe_text(getattr(layered, "image_format", None)) or None
            format_function = _function_name(getattr(layered, "format_function", None))
            attribute_function = _function_name(
                getattr(layered, "attribute_function", None)
            )
            source_file, source_line = _location_tuple(
                getattr(layered, "_location", None)
            )
            _LAYERED_IMAGE_NAMES.add(name)

        if not source_file:
            source_file, source_line = _location_tuple(
                getattr(displayable, "_location", None)
            )
        source_file = _normalize_script_path(source_file)

        asset_paths = []
        _collect_sources(displayable, asset_paths)
        for layer in layers:
            source = layer.get("source")
            if source is not None and source not in asset_paths:
                asset_paths.append(source)
            for condition in layer.get("conditions", []):
                value = condition["image"].get("value")
                if value and _is_asset_string(value) and value not in asset_paths:
                    asset_paths.append(value)

        size = None
        for layer in layers:
            size = layer.get("size")
            if size is not None:
                break
        if size is None:
            size = _displayable_size(displayable)
        if size is None:
            size = _asset_image_size(displayable)

        kind = "layeredimage" if layered is not None else (
            "expression" if asset_paths else "passthrough"
        )
        images.append(
            {
                "name": name,
                "kind": kind,
                "class_name": _class_name(displayable),
                "source_file": source_file,
                "source_line": source_line,
                "attributes": list(attributes),
                "groups": [str(group) for group in groups],
                "layers": layers,
                "asset_paths": asset_paths,
                "attribute_to_groups": attribute_to_groups,
                "group_to_attributes": group_to_attributes,
                "at": list(at),
                "transform_args": transform_args,
                "fixed_args": fixed_args,
                "offer_screen": offer_screen,
                "image_format": image_format,
                "format_function": format_function,
                "attribute_function": attribute_function,
                "identity": _identity(layered or displayable),
                "metadata": {
                    "classes": list(_class_names(displayable)),
                    "layered_classes": list(_class_names(layered)),
                    "layered": layered is not None,
                    "size": size,
                },
            }
        )
    return images


def _iter_screens():
    registry = getattr(renpy.display.screen, "screens", {})
    if not hasattr(registry, "items"):
        return
    for raw_name, screen in list(registry.items()):
        yield raw_name, screen


def _identifiers(expression):
    if not expression:
        return ()
    names = set(_WORD.findall(str(expression)))
    ignored = {
        "and",
        "or",
        "not",
        "if",
        "else",
        "elif",
        "True",
        "False",
        "None",
        "in",
        "is",
        "for",
        "lambda",
    }
    return tuple(
        sorted(
            name
            for name in names
            if name not in ignored and not name.startswith("_")
        )
    )


def _walk_screen_node(node, screen_name, path, nodes, state, depth=0):
    if node is None or depth > 12 or len(nodes) >= MAX_SCREEN_NODES:
        return
    kind = _class_name(node)
    lowered = kind.lower()
    location = _location_tuple(getattr(node, "location", None))
    expressions = []
    dependencies = []
    displayable = None

    for value in _to_list(getattr(node, "positional_values", ())):
        if isinstance(value, str):
            expressions.append(value)
        if displayable is None and _displayable_kind(value) in (
            "image",
            "image_name",
            "displayable",
        ):
            displayable = _displayable_descriptor(value)
    for value in _to_list(getattr(node, "positional", ())):
        if isinstance(value, str):
            expressions.append(value)
            if displayable is None and _displayable_kind(value) in (
                "image",
                "image_name",
            ):
                displayable = _displayable_descriptor(value)

    keyword = getattr(node, "keyword", ())
    if isinstance(keyword, (list, tuple)):
        for key, value in keyword:
            if isinstance(value, str):
                expressions.append(value)
            key_text = str(key).lower()
            if any(
                token in key_text
                for token in ("focus", "mouse", "hover", "key", "input", "timer")
            ):
                state["signals"].add(key_text)
            elif "at" == key_text:
                state["signals"].add("transform")

    for condition, block in getattr(node, "entries", ()) or ():
        if isinstance(condition, str):
            expressions.append(condition)
        state["signals"].add("conditional")
        _walk_screen_node(block, screen_name, path + "/branch", nodes, state, depth + 1)

    if any(token in lowered for token in ("focus", "key", "mouse", "hover", "input")):
        state["signals"].add("interaction")
    if any(token in lowered for token in ("timer", "time")):
        state["signals"].add("timing")
    if "SLIf" in kind or "SLShowIf" in kind:
        state["signals"].add("conditional")
    if "SLPython" in kind:
        state["signals"].add("python")
    if "SLUse" in kind:
        state["signals"].add("use")

    if kind == "SLDisplayable":
        state["add_count"] += 1
        if displayable is None:
            displayable = _displayable_descriptor(None)

    for expression in expressions:
        dependencies.extend(_identifiers(expression))
    expression = " | ".join(dict.fromkeys(expressions))[:MAX_STRING_CHARS] or None
    dependencies = tuple(sorted(set(dependencies)))
    source_file = _normalize_script_path(location[0])
    node_id = _canonical_hash(
        {
            "screen": screen_name,
            "path": path,
            "kind": kind,
            "source": source_file,
            "line": location[1],
            "expression": expression,
        }
    )[:24]
    nodes.append(
        {
            "node_id": node_id,
            "kind": kind,
            "source_file": source_file,
            "source_line": location[1],
            "displayable": displayable,
            "expression": expression,
            "dependencies": list(dependencies),
            "metadata": {
                "path": path,
                "classes": list(_class_names(node)),
            },
        }
    )
    state["dependencies"].update(dependencies)
    state["nodes"].append(node_id)
    if displayable is not None:
        value = displayable.get("value")
        if value and _is_asset_string(value) and value not in state["displayables"]:
            state["displayables"].append(value)
    for index, child in enumerate(_to_list(getattr(node, "children", ()))):
        _walk_screen_node(
            child, screen_name, path + "/" + str(index), nodes, state, depth + 1
        )


def _extract_screens():
    result = []
    seen = set()
    for raw_name, screen in _iter_screens():
        name = _name_key(getattr(screen, "name", raw_name))
        if name in seen:
            continue
        seen.add(name)
        _SCREEN_NAMES.add(name)
        node = getattr(screen, "ast", None)
        if node is None:
            node = getattr(screen, "function", None)
        location = _location_tuple(getattr(screen, "location", None))
        if not location[0]:
            location = _location_tuple(getattr(node, "location", None))
        source_file = _normalize_script_path(location[0])
        nodes = []
        state = {
            "add_count": 0,
            "dependencies": set(),
            "displayables": [],
            "nodes": [],
            "signals": set(),
        }
        _walk_screen_node(node, name, "", nodes, state)
        for attribute in ("modal", "sensitive", "zorder"):
            value = getattr(screen, attribute, None)
            if isinstance(value, str):
                state["dependencies"].update(_identifiers(value))
        dependencies = tuple(sorted(state["dependencies"]))
        identity = _canonical_hash(
            {
                "name": name,
                "source_file": source_file,
                "source_line": location[1],
                "arguments": _tuple_str(getattr(screen, "parameters", ())),
                "nodes": state["nodes"],
            }
        )
        result.append(
            {
                "name": name,
                "source_file": source_file,
                "source_line": location[1],
                "arguments": list(_tuple_str(getattr(screen, "parameters", ()))),
                "add_count": state["add_count"],
                "displayables": state["displayables"],
                "dependencies": list(dependencies),
                "nodes": nodes,
                "identity": identity,
                "metadata": {
                    "classes": list(_class_names(screen)),
                    "signals": sorted(state["signals"]),
                    "node_count": len(nodes),
                },
            }
        )
    return sorted(result, key=lambda item: item["name"])


def _scene_snapshot():
    tags = []
    stack = []
    entries = []
    try:
        scene_lists = renpy.game.context().scene_lists
        layers = getattr(scene_lists, "layers", {})
        for layer_name in sorted(layers):
            for index, entry in enumerate(_to_list(layers[layer_name])):
                tag = _safe_text(getattr(entry, "tag", None)) or ""
                displayable = getattr(entry, "displayable", None)
                if displayable is None:
                    displayable = getattr(entry, "d", None)
                source = _displayable_source(displayable)
                identity = _identity(displayable)
                zorder = getattr(entry, "zorder", None)
                name = _name_key(getattr(entry, "name", ()))
                entries.append(
                    {
                        "layer": str(layer_name),
                        "index": index,
                        "tag": tag,
                        "zorder": zorder if isinstance(zorder, int) else None,
                        "source": source,
                        "identity": identity,
                        "name": name,
                        "displayable_class": _class_name(displayable),
                    }
                )
                tags.append(str(layer_name) + ":" + tag)
                stack.append(
                    "|".join(
                        (
                            "layer=" + str(layer_name),
                            "tag=" + tag,
                            "zorder=" + str(zorder),
                            "source=" + str(source or ""),
                            "identity=" + identity,
                        )
                    )
                )
    except Exception as exc:
        _failure("scene_snapshot_failed", exc)
    return tuple(tags), tuple(stack), entries


def _safe_store(priority=()):
    """Return a bounded snapshot of the store's scalar variables.

    The snapshot exists so the host can bind an observed usage to a
    reproducible projection.  It stays small on purpose: the variables that
    the shown image's own conditions read come first, because those are the
    ones that decide what the image displays.
    """

    store = renpy.store
    result = {}
    wanted = [name for name in priority if _IDENTIFIER.match(name)]
    for name in wanted:
        try:
            value = getattr(store, name)
        except Exception:
            continue
        if value is None or isinstance(value, (bool, int, float, str)):
            if isinstance(value, float) and not _isfinite(value):
                continue
            result[name] = value
        if len(result) >= MAX_STORE_ENTRIES:
            return result
    count = len(result)
    for name in dir(store):
        if count >= MAX_STORE_ENTRIES:
            break
        if name.startswith("_") or not _IDENTIFIER.match(name):
            continue
        if name in result:
            continue
        try:
            value = getattr(store, name)
        except Exception:
            continue
        if value is None or isinstance(value, (bool, int, float, str)):
            if isinstance(value, float) and not _isfinite(value):
                continue
            result[name] = value
            count += 1
    return result


def _image_condition_names(image_name):
    """Return the identifiers read by one image's layer conditions."""

    if not image_name:
        return ()
    for image in _IMAGES:
        if image.get("name") != image_name:
            continue
        names = set()
        for layer in image.get("layers", ()):
            for condition in layer.get("conditions", ()):
                source = condition.get("condition")
                if isinstance(source, str):
                    names.update(_WORD.findall(source))
        return tuple(sorted(names))
    return ()


def _store_fingerprint(store):
    return _canonical_hash(store)


def _set_store_projection(projection):
    saved = {}
    store = renpy.store
    if not isinstance(projection, dict):
        return saved
    for key, value in projection.items():
        if not isinstance(key, str) or not _IDENTIFIER.match(key):
            continue
        if not isinstance(value, (bool, int, float, str)) or value is None:
            continue
        if isinstance(value, float) and not _isfinite(value):
            continue
        try:
            saved[key] = (hasattr(store, key), getattr(store, key, None))
            setattr(store, key, value)
        except Exception as exc:
            _failure("store_projection_failed", exc)
    return saved


def _restore_store(saved):
    store = renpy.store
    for key, (existed, value) in saved.items():
        try:
            if existed:
                setattr(store, key, value)
            elif hasattr(store, key):
                delattr(store, key)
        except Exception as exc:
            _failure("store_restore_failed", exc)


def _argument_tokens(args, kwargs, key, index=0):
    if key in kwargs:
        return tuple(item for item in _tuple_str(kwargs.get(key)) if item)
    if len(args) > index:
        return tuple(item for item in _tuple_str(args[index]) if item)
    return ()


def _split_image_arg(tokens):
    if not tokens:
        return "", ()
    for length in range(len(tokens), 0, -1):
        candidate = "/".join(tokens[:length])
        if candidate in _IMAGE_NAMES:
            return candidate, tuple(tokens[length:])
    return tokens[0], tuple(tokens[1:])


def _usage_image_tag(kind, kwargs, image_name):
    """Return the tag a show/scene call acts on, not its full image name.

    Ren'Py image names are slash-separated and the first token is the tag.
    An explicit ``as`` tag overrides that inference.  Programmatic calls may
    not have an AST show statement to bind, so this keeps the runtime fallback
    consistent with ``_imspec_tag``.
    """

    if kind not in ("show", "scene"):
        return ""
    explicit = _safe_text(kwargs.get("tag"))
    if explicit:
        return explicit
    if not image_name:
        return ""
    token = re.split(
        r"[\s/]+", str(image_name).replace("\\", "/").strip(), maxsplit=1
    )[0]
    return _safe_text(token)


def _usage_attributes(kind, args, kwargs):
    if kind not in ("show", "scene"):
        return ()
    tokens = _argument_tokens(args, kwargs, "name")
    _name, attributes = _split_image_arg(tokens)
    return attributes


def _usage_compositor(kind, args, kwargs):
    if kind in ("show_screen", "hide_screen", "call_screen"):
        return "screen"
    name = "/".join(_argument_tokens(args, kwargs, "name"))
    if name in _LAYERED_IMAGE_NAMES:
        return "layeredimage"
    if kwargs.get("what") is not None or "expression" in _safe(args):
        return "expression"
    return "passthrough"


def _stable_usage_id(payload):
    return _canonical_hash(payload)[:24]


def _record_usage(kind, args, kwargs):
    # A scripted-play audit is a diagnostic overlay.  Its replay must never
    # become authoritative usage evidence, so hooked calls made during it are
    # deliberately not recorded.
    if _SCRIPT_PLAY_AUDIT_ACTIVE:
        return
    if len(_USAGES) >= _MAX_USAGES:
        return
    script, line = _statement_loc()
    name_tokens = _argument_tokens(args, kwargs, "name")
    image_name, attributes = _split_image_arg(name_tokens)
    if kind in ("show_screen", "hide_screen", "call_screen"):
        image_name = (
            _safe_text(kwargs.get("_screen_name"))
            or _safe_text(args[0] if args else None)
            or image_name
            or None
        )
        attributes = ()
    store = _safe_store(_image_condition_names(image_name))
    visible_tags, visible_stack, entries = _scene_snapshot()
    layer = kwargs.get("layer")
    if layer is None and args and kind == "scene":
        layer = args[0]
    zorder = kwargs.get("zorder")
    statement_id = _stable_usage_id(
        {
            "kind": kind,
            "script": script,
            "line": line,
            "image_name": image_name,
            "attributes": list(attributes),
            "store_fingerprint": _store_fingerprint(store),
            "arguments": _safe({"args": args, "kwargs": kwargs}),
        }
    )
    proof_id = _CANDIDATE_PROOFS.get(_CURRENT_CANDIDATE_ID)
    character_ids = tuple(_SHOW_CHARACTERS.get((script, line), ()))
    if not character_ids:
        tag = _usage_image_tag(kind, kwargs, image_name)
        if tag:
            character_ids = _IMAGE_TAG_CHARACTERS.get(tag.casefold(), ())
    existing = _USAGE_BY_ID.get(statement_id)
    if existing is not None:
        if existing.get("proof_id") is None and proof_id is not None:
            existing["proof_id"] = proof_id
        if not existing.get("character_ids") and character_ids:
            existing["character_ids"] = list(character_ids)
        return
    usage = {
        "statement_id": statement_id,
        "script": script,
        "line": line,
        "kind": kind,
        "image_name": image_name or None,
        "tag": _safe_text(kwargs.get("tag")) or None,
        "attributes": list(attributes),
        "layer": str(layer) if layer else None,
        "zorder": zorder if isinstance(zorder, int) else None,
        "at_list": list(_transform_names(kwargs.get("at_list", ()))),
        "visible_tags": list(visible_tags),
        "visible_stack": list(visible_stack),
        "store_fingerprint": _store_fingerprint(store),
        "determinism_context": _DETERMINISM_CONTEXT,
        "compositor": _usage_compositor(kind, args, kwargs),
        "proof_id": proof_id,
        "character_ids": list(character_ids),
        "store": store,
        "metadata": {
            "candidate_id": _CURRENT_CANDIDATE_ID,
            "statement_name": _CURRENT_STATEMENT[0],
            "scene_lists": entries,
            "arguments": _safe({"args": args, "kwargs": kwargs}),
            "atl": bool(kwargs.get("atl")),
        },
    }
    _USAGE_BY_ID[statement_id] = usage
    _USAGES.append(usage)


def _install_hooks():
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True

    original_show = renpy.config.show

    def hooked_show(*args, **kwargs):
        result = original_show(*args, **kwargs)
        _record_usage("show", args, kwargs)
        return result

    renpy.config.show = hooked_show

    original_scene = renpy.config.scene

    def hooked_config_scene(*args, **kwargs):
        result = original_scene(*args, **kwargs)
        _record_usage("scene", args, kwargs)
        return result

    renpy.config.scene = hooked_config_scene

    hooks = (
        (renpy.exports, "show", "show_programmatic"),
        (renpy.exports, "scene", "scene_programmatic"),
        (renpy.exports, "hide", "hide"),
        (renpy.display.screen, "show_screen", "show_screen"),
        (renpy.display.screen, "hide_screen", "hide_screen"),
        (renpy.exports, "show_screen", "show_screen"),
        (renpy.exports, "hide_screen", "hide_screen"),
        (renpy.exports, "call_screen", "call_screen"),
    )
    for module, attribute, kind in hooks:
        original = getattr(module, attribute, None)
        if not callable(original):

            continue

        def make_hook(original_function, hook_kind):
            def hooked(*args, **kwargs):
                result = original_function(*args, **kwargs)
                _record_usage(hook_kind, args, kwargs)
                return result

            return hooked

        setattr(module, attribute, make_hook(original, kind))

    def statement_callback(name):
        global _CURRENT_STATEMENT
        filename, line = _statement_location_raw()
        _CURRENT_STATEMENT = (str(name), filename, int(line or 0))

    renpy.config.statement_callbacks.append(statement_callback)


def _find_registered_image(name):
    registry = getattr(renpy.display.image, "images", {})
    parts = _name_tuple(name)
    if not parts:
        return "", None
    if parts in registry:
        return _name_key(parts), registry[parts]
    for key, displayable in registry.items():
        if isinstance(key, tuple) and key and key[0] == parts[0] and len(key) == 1:
            return _name_key(key), displayable
    return "", None


def _wrap_layers(layers, selected, seen_attributes):
    originals = []
    for layer in layers:
        original = getattr(layer, "get_displayable", None)
        if not callable(original):
            continue

        def make_wrapper(original_function, current_layer):
            def wrapped(attributes):
                seen_attributes.append(tuple(sorted(str(item) for item in attributes)))
                result = original_function(attributes)
                if result is not None:
                    selected.append((current_layer, result))
                return result

            return wrapped

        layer.get_displayable = make_wrapper(original, layer)
        originals.append((layer, original))
    return originals


def _restore_layers(originals):
    for layer, original in originals:
        try:
            layer.get_displayable = original
        except Exception as exc:
            _failure("layer_restore_failed", exc)


def _pygame_module():
    """Return the runtime's image library, or None when it is unavailable."""

    global _PYGAME
    if _PYGAME is None:
        _PYGAME = False
        for name in ("pygame_sdl2", "pygame"):
            try:
                _PYGAME = __import__(name)
                break
            except Exception:
                continue
    return _PYGAME or None


def _pygame_rgba_bytes(surface):
    """Return the surface pixels as straight RGBA bytes using the runtime."""

    pygame = _pygame_module()
    if pygame is None:
        return None
    image = getattr(pygame, "image", None)
    if image is None:
        return None
    for name in ("tobytes", "tostring"):
        function = getattr(image, name, None)
        if not callable(function):
            continue
        try:
            return function(surface, "RGBA")
        except Exception:
            continue
    return None


def _slow_surface_rgba(surface, width, height, bytesize, pitch, offsets, masks):
    """Return the surface pixels as straight RGBA bytes using raw memory."""

    rows = []
    address = getattr(surface, "_pixels_address", 0)
    surface.lock()
    try:
        for row in range(height):
            pixels = ctypes.string_at(address + row * pitch, width * bytesize)
            encoded = bytearray(width * 4)
            red, green, blue, alpha = offsets
            for index in range(width):
                source = index * bytesize
                target = index * 4
                encoded[target] = pixels[source + red]
                encoded[target + 1] = pixels[source + green]
                encoded[target + 2] = pixels[source + blue]
                encoded[target + 3] = pixels[source + alpha] if masks[3] else 255
            rows.append(bytes(encoded))
    finally:
        surface.unlock()
    return b"".join(rows)


def _reorder_rgba_payload(payload, offsets):
    """Reorder one packed 32-bit row into canonical RGBA using byte slices."""

    red, green, blue, alpha = offsets
    if sorted(offsets) != [0, 1, 2, 3]:
        return None
    if len(payload) % 4:
        return None
    if (red, green, blue, alpha) == (0, 1, 2, 3):
        return bytes(bytearray(payload))
    encoded = bytearray(len(payload))
    encoded[0::4] = payload[red::4]
    encoded[1::4] = payload[green::4]
    encoded[2::4] = payload[blue::4]
    encoded[3::4] = payload[alpha::4]
    return bytes(encoded)


def _bulk_surface_rgba(surface, width, height, bytesize, pitch, offsets, masks):
    """Convert a packed 32-bit surface with byte slices instead of per-pixel work.

    Bundled ``pygame_sdl2`` does not expose ``tostring``/``tobytes``, so this is
    the practical fast path for the proof surfaces.  It only claims surfaces
    whose channel masks are a 32-bit permutation with a real alpha channel;
    everything else keeps using the portable conversion.
    """

    if bytesize != 4 or not masks[3] or len(offsets) != 4:
        return None
    if sorted(offsets) != [0, 1, 2, 3]:
        return None
    address = getattr(surface, "_pixels_address", 0)
    row_bytes = width * 4
    if not address or row_bytes <= 0 or height <= 0:
        return None
    surface.lock()
    try:
        if pitch == row_bytes:
            payload = ctypes.string_at(address, row_bytes * height)
            return _reorder_rgba_payload(payload, offsets)
        rows = []
        for row in range(height):
            payload = ctypes.string_at(address + row * pitch, row_bytes)
            reordered = _reorder_rgba_payload(payload, offsets)
            if reordered is None:
                return None
            rows.append(reordered)
        return b"".join(rows)
    except Exception:
        return None
    finally:
        surface.unlock()


def _surface_rgba_bytes(surface, width, height, bytesize, pitch, offsets, masks):
    """Return the surface pixels in the canonical decoded-RGBA form.

    The runtime's own image library converts the surface in C, which is orders
    of magnitude faster than the portable per-pixel loop.  When that library
    has no such helper, a byte-slice conversion handles packed 32-bit surfaces.
    The first fast result is cross-checked against that loop, so a conversion
    that does not reproduce the host's canonical form is never trusted.
    """

    global _FAST_RGBA_STATE
    fast = None
    if _FAST_RGBA_STATE != "disabled":
        fast = _pygame_rgba_bytes(surface)
        if fast is None:
            fast = _bulk_surface_rgba(
                surface, width, height, bytesize, pitch, offsets, masks
            )
        if fast is not None and len(fast) != width * height * 4:
            fast = None
    slow = None
    if fast is None or _FAST_RGBA_STATE == "unverified":
        slow = _slow_surface_rgba(
            surface, width, height, bytesize, pitch, offsets, masks
        )
    if fast is None:
        return slow
    if _FAST_RGBA_STATE == "unverified":
        if slow is not None and slow != fast:
            _FAST_RGBA_STATE = "disabled"
            return slow
        _FAST_RGBA_STATE = "verified"
    return fast


def _surface_pixel_hash(surface):
    """Hash surface pixels in the canonical decoded-RGBA form used by the host."""

    width, height = surface.get_size()
    bytesize = int(surface.get_bytesize())
    pitch = int(surface.get_pitch())
    masks = tuple(int(value) for value in surface.get_masks())
    shifts = tuple(int(value) for value in surface.get_shifts())
    address = getattr(surface, "_pixels_address", 0)

    if (
        width <= 0
        or height <= 0
        or bytesize != 4
        or pitch < width * bytesize
        or not isinstance(address, int)
        or address <= 0
    ):
        return None, "pixel_layout_unavailable"

    if sys.byteorder == "little":
        offsets = tuple(shift // 8 for shift in shifts)
    else:
        offsets = tuple(bytesize - 1 - (shift // 8) for shift in shifts)
    if any(offset < 0 or offset >= bytesize for offset in offsets[:3]):
        return None, "pixel_channel_unavailable"
    if masks[3] and (offsets[3] < 0 or offsets[3] >= bytesize):
        return None, "pixel_channel_unavailable"

    payload = _surface_rgba_bytes(
        surface, width, height, bytesize, pitch, offsets, masks
    )
    if payload is None:
        return None, "pixel_layout_unavailable"

    digest = hashlib.sha256(("%dx%d:" % (width, height)).encode("ascii"))
    digest.update(payload)
    return digest.hexdigest(), None


def _is_pixel_surface(value):
    """Return whether one value exposes a readable pixel buffer."""

    return callable(getattr(value, "get_size", None)) and callable(
        getattr(value, "get_pitch", None)
    )


def _offscreen_surface(draw, render):
    """Return a surface holding *render* rasterized at the render's own size.

    Runtimes that expose ``render_to_texture`` can rasterize a render tree
    into a surface of any size, which is what keeps a proof lossless.  Older
    runtimes only expose the on-screen window, so the proof then falls back to
    the window and stays exact only when the render fills it.
    """

    to_texture = getattr(draw, "render_to_texture", None)
    renderer = str((getattr(draw, "info", None) or {}).get("renderer", ""))
    if callable(to_texture) and renderer == "sw":
        try:
            candidate = to_texture(render, True)
        except Exception as exc:
            _failure("render_to_texture_failed", exc)
            candidate = None
        if _is_pixel_surface(candidate):
            return candidate

    old_scale = getattr(draw, "draw_per_virt", None)
    if old_scale is None:
        return None
    try:
        # The GL draw path scales virtual pixels to the physical window.
        # Neutralizing that scale makes the proof surface match the
        # displayable's native resolution, which is the only size the host
        # renderer may honestly reproduce.
        draw.draw_per_virt = 1.0
        try:
            draw.draw_screen(render, flip=False)
        except TypeError:
            draw.draw_screen(render)
        return draw.screenshot(render)
    except Exception as exc:
        _failure("screen_capture_failed", exc)
        return None
    finally:
        draw.draw_per_virt = old_scale


def _save_proof_png(surface, proof_id):
    """Write one rendered proof surface into the real game folder.

    The runtime's own bytes are the ground truth for a composite, so the
    probe publishes the exact surface it rendered.  The byte hash is captured
    here, while the bytes are in memory, so the host does not have to read and
    hash every artifact a second time during recipe construction.
    """

    directory = _PROOF_DIR
    if not directory or surface is None:
        return "", ""
    try:
        width, height = surface.get_size()
    except Exception:
        return "", ""
    if width <= 0 or height <= 0:
        # An empty canvas has no bytes to publish; it is not a failure.
        return "", ""
    try:
        if not os.path.isdir(directory):
            os.makedirs(directory)
        pygame = _pygame_module()
        if pygame is None:
            return "", ""
        name = str(proof_id)[:64] + ".png"
        path = os.path.join(directory, name)
        # pygame_sdl2.image.save() requires a real filename with a recognized
        # extension; it does not accept a BytesIO target.  Save first, then
        # hash the bytes on disk so the host does not read the file again.
        pygame.image.save(surface, path)
        with io.open(path, "rb") as handle:
            payload = handle.read()
        relative = _proof_relative_path(path)
        if not relative:
            raise OSError("the proof artifact is outside the game folder")
        return relative, _sha256_bytes(payload)
    except Exception as exc:
        _failure("proof_png_failed", exc)
        try:
            print(
                "compose probe: could not save the proof artifact:",
                repr(exc),
                "size:",
                surface.get_size(),
            )
        except Exception:
            pass
        return "", ""


def _proof_relative_path(path):
    """Return one proof path relative to the real game folder."""

    root = str(_REQUEST.get("source_game_root") or "")
    if not root:
        return ""
    try:
        relative = os.path.relpath(path, root)
    except (OSError, ValueError):
        return ""
    return relative.replace("\\", "/")


def _render_pixel_hash(displayable, target_size=None, proof_id=None):
    """Render one displayable and prove its decoded pixels.

    ``target_size`` asks the runtime to rasterize the displayable at one
    specific size.  A layered image is proven with the screen size as its
    available area, which is exactly the area the game gives a full-screen
    ``show``; the runtime then fits the layered image to its own canvas, so
    the proof keeps the source resolution of the layers.
    """

    if displayable is None:
        return None, "renderer_unavailable", None, "", ""
    if not _RENDERER_STARTED:
        _start_renderer()
    if not _RENDERER_STARTED:
        return None, "renderer_unavailable", None, "", ""
    try:
        draw = renpy.display.draw
        width = int(renpy.config.screen_width)
        height = int(renpy.config.screen_height)
        if target_size is not None:
            try:
                width = max(1, int(target_size[0]))
                height = max(1, int(target_size[1]))
            except (TypeError, ValueError, IndexError):
                pass

        render = renpy.display.render.render(displayable, width, height, 0, 0)
        if render is None:
            return None, "render_tree_unavailable", None, "", ""

        surface = _offscreen_surface(draw, render)
        if surface is None:
            return None, "render_surface_unavailable", None, "", ""

        expected_size = _pair_size(
            (
                int(getattr(render, "width", 0)),
                int(getattr(render, "height", 0)),
            )
        )
        rendered_size = _pair_size(surface.get_size())
        if expected_size is not None and rendered_size != expected_size:
            return None, "render_size_mismatch", rendered_size, "", ""

        mutated = getattr(renpy.display.render, "mutated_surface", None)
        if callable(mutated):
            mutated(surface)
        proof_image = ""
        proof_sha256 = ""
        if proof_id is not None:
            proof_image, proof_sha256 = _save_proof_png(surface, proof_id)
        pixel_hash, issue = _surface_pixel_hash(surface)
        return pixel_hash, issue, rendered_size, proof_image, proof_sha256
    except Exception as exc:
        _failure("pixel_proof_failed", exc)
        return None, "pixel_proof_unavailable", None, "", ""


def _proof_payload(candidate_id, compositor, image_name, attributes, projection):
    return {
        "candidate_id": candidate_id,
        "compositor": compositor,
        "image_name": image_name,
        "attributes": list(attributes),
        "projection": projection,
    }


_DYNAMIC_CONTENT_MARKERS = ("dynamic", "text", "parameterized")


def _reset_validation_outcomes():
    """Reset the in-runtime counters that record proof-retention evidence."""

    global _VALIDATION_OUTCOMES
    _VALIDATION_OUTCOMES = {
        "condition_switch_proofs_retained": 0,
        "condition_switch_proofs_reused": 0,
        "condition_switch_proofs_skipped": 0,
        "condition_switch_proof_failures": 0,
    }


def _record_validation_outcome(name):
    """Increment one bounded validation counter."""

    if name not in _VALIDATION_OUTCOMES:
        return
    _VALIDATION_OUTCOMES[name] = int(_VALIDATION_OUTCOMES[name]) + 1


def _is_sha256(value):
    """Return whether one value is a lowercase SHA-256 digest."""

    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(item in "0123456789abcdef" for item in value)


def _receipt_count(value):
    """Return a non-negative receipt count without accepting malformed data."""

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return -1
    return value


def _validation_receipt_is_current():
    """Return whether the supplied receipt carries usable, drift-free evidence."""

    receipt = _VALIDATION_RECEIPT if isinstance(_VALIDATION_RECEIPT, dict) else {}
    if frozenset(receipt) != _VALIDATION_RECEIPT_KEYS:
        return False
    if receipt.get("accepted") is not True:
        return False
    if receipt.get("validation_mode") != "validate":
        return False
    fingerprint = receipt.get("probe_inputs_fingerprint")
    if not _is_sha256(fingerprint):
        return False
    if fingerprint != _VALIDATION_FINGERPRINT:
        return False
    stacks = receipt.get("validated_stack_hashes")
    if not isinstance(stacks, (list, tuple)) or not stacks:
        return False
    if any(not _is_sha256(item) for item in stacks):
        return False
    if _receipt_count(receipt.get("proof_backed_host_matches")) <= 0:
        return False
    if _receipt_count(receipt.get("mismatches")) != 0:
        return False
    outcomes = receipt.get("outcomes")
    if not isinstance(outcomes, dict):
        return False
    return all(_receipt_count(value) >= 0 for value in outcomes.values())


def _validation_receipt_allows_skip(stack_hash):
    """Return whether one stack is covered by an accepted validation receipt."""

    if _VALIDATION_MODE != "optimized":
        return False
    if not isinstance(stack_hash, str) or not stack_hash:
        return False
    if not _validation_receipt_is_current():
        return False
    stacks = _VALIDATION_RECEIPT["validated_stack_hashes"]
    return stack_hash in stacks


def _contains_dynamic_content(value, depth=0, seen=None):
    """Return whether one displayable tree can change with the store state.

    A layered image layer may hold a ``DynamicImage`` or a piece of text.
    Those render differently under different store projections even when the
    resolved source path is the same, so their proofs are never reused.  An
    exact Runtime ``ConditionSwitch`` is different: the probe resolves it under
    the active projection and walks only the selected arm.  The wrapper is
    therefore transparent here; the selected arm still reaches this check.
    """

    if depth > MAX_DEPTH:
        return True
    if value is None or isinstance(value, (str, bytes)):
        return False
    if seen is None:
        seen = set()
    marker = id(value)
    if marker in seen:
        return False
    seen.add(marker)
    if _condition_switch_arms(value) is not None:
        return False
    name = _class_name(value).casefold()
    if any(token in name for token in _DYNAMIC_CONTENT_MARKERS):
        return True
    visit = getattr(value, "visit", None)
    if callable(visit):
        try:
            for child in visit():
                if _contains_dynamic_content(child, depth + 1, seen):
                    return True
        except Exception:
            return True
    return False


def _skip_host_pixel_proof(resolved_stack, stack_hash=""):
    """Return whether one resolved stack may skip its runtime pixel proof.

    Plain host-capable stacks skip under the capability policy because the
    host compositor recomputes their pixels from the same resolved inputs.
    Resolved ConditionSwitch stacks only skip in ``optimized`` mode when an
    accepted validation receipt covers this exact stack hash and all recorded
    probe inputs still match.  Every other case retains the runtime proof.
    """

    if bool(resolved_stack) and resolved_stack.get("condition_switch_resolved"):
        return _validation_receipt_allows_skip(stack_hash)
    return (
        _RENDERER_POLICY == "capability"
        and bool(resolved_stack)
        and resolved_stack.get("host_capable") is True
    )


def _finish_proof(
    candidate,
    proof,
    displayable,
    diagnostics,
    issues,
    render_size=None,
    fit_size=None,
):
    """Resolve, deduplicate, and only then render one proof.

    Deduplication is keyed by the in-memory layer stack and canvas size, not
    by image name or attributes.  Identical stacks share the earlier runtime
    proof, so the expensive ``renpy.display.render.render`` path is entered
    once per unique stack.
    """

    candidate_id = str(candidate.get("candidate_id", ""))
    proof_id = proof["proof_id"]
    stack_key = _stack_key_for(proof, render_size, displayable, fit_size)
    if stack_key is not None:
        stack_hash, resolved_stack = stack_key
        proof["stack_hash"] = stack_hash
        proof["resolved_stack"] = resolved_stack
        diagnostics.append("stack_hash:" + stack_hash[:16])
    else:
        proof["stack_hash"] = ""
        proof["resolved_stack"] = {}
        diagnostics.append("stack_not_deduplicable")

    resolved_stack = proof["resolved_stack"]
    if resolved_stack.get("condition_switch_resolved"):
        diagnostics.append("condition_switch_resolved")
    if resolved_stack.get("condition_switch_unresolved"):
        diagnostics.append("condition_switch_unresolved")
    placement_hash = resolved_stack.get("placement_hash")
    if isinstance(placement_hash, str) and placement_hash:
        diagnostics.append("placement_stack:" + placement_hash[:16])

    cached = _STACK_PROOFS.get(proof["stack_hash"]) if proof["stack_hash"] else None
    is_condition_switch = bool(
        resolved_stack.get("condition_switch_resolved")
    )
    if cached is not None:
        pixel_hash, rendered_size, proof_image, proof_sha256 = cached
        issue = None
        diagnostics.append("stack_proof_reused")
        if is_condition_switch:
            _record_validation_outcome("condition_switch_proofs_reused")
    elif _skip_host_pixel_proof(proof["resolved_stack"], proof["stack_hash"]):
        pixel_hash = None
        issue = None
        # A fitted layered image reports the available screen area through its
        # transform wrapper.  The host compositor needs the Fixed's real
        # canvas, which is the bounding box of the selected runtime layers.
        rendered_size = fit_size or _displayable_size(displayable)
        proof_image = ""
        proof_sha256 = ""
        diagnostics.append("pixel_proof_skipped_host_capable")
        if is_condition_switch:
            _record_validation_outcome("condition_switch_proofs_skipped")
    else:
        pixel_hash, issue, rendered_size, proof_image, proof_sha256 = _render_pixel_hash(
            displayable, render_size, proof_id
        )
        if proof["stack_hash"] and pixel_hash is not None:
            _STACK_PROOFS[proof["stack_hash"]] = (
                pixel_hash,
                rendered_size,
                proof_image,
                proof_sha256,
            )
        if is_condition_switch:
            if pixel_hash is not None and issue is None:
                _record_validation_outcome("condition_switch_proofs_retained")
            else:
                _record_validation_outcome("condition_switch_proof_failures")
    output_size = rendered_size or _displayable_size(displayable)
    if output_size is None:
        # A plain asset Image exposes its pixels through load(), not through
        # size/offer_size.  Its intrinsic size is the exact output canvas when
        # no transform was applied.
        output_size = _asset_image_size(displayable)
        if output_size is not None:
            diagnostics.append(
                "source_size:%dx%d" % (output_size[0], output_size[1])
            )
    proof["output_size"] = output_size
    proof["proof_image"] = proof_image if proof_image else None
    proof["proof_sha256"] = proof_sha256 if proof_sha256 else None
    if issue is not None:
        diagnostics.append(issue)
    if pixel_hash is not None:
        proof["pixel_hash"] = pixel_hash
        diagnostics.append("pixel_hash:" + pixel_hash)
    proof["diagnostics"] = tuple(sorted(set(diagnostics + issues)))
    _PROOFS.append(proof)
    _CANDIDATE_PROOFS[candidate_id] = proof_id

    updated = dict(candidate)
    updated["proof_id"] = proof_id
    updated["proven"] = bool(
        proof["stack_hash"]
        and proof["displayable_identity"]
        and proof["selected_sources"]
        and not any(
            item.startswith(
                (
                    "duplicate_failed",
                    "screen_proof_failed",
                    "condition_resolve_failed",
                    "condition_evaluation_failed",
                )
            )
            for item in proof["diagnostics"]
        )
    )
    candidate_diagnostics = list(_to_list(candidate.get("diagnostics", ())))
    candidate_diagnostics.extend(proof["diagnostics"])
    updated["diagnostics"] = tuple(
        sorted(set(str(item) for item in candidate_diagnostics))
    )
    return updated


def _apply_store_defaults(defaults):
    """Install the game's literal default values into the store.

    A conditional layer evaluates its condition against the store at render
    time.  When the runtime has not applied the game's ``default`` statements
    yet, that evaluation raises ``NameError`` and the candidate cannot be
    proven at all.  The host proposes the values; the runtime keeps any value
    it has already established.
    """

    store = renpy.store
    applied = 0
    for key, value in (defaults or {}).items():
        if not isinstance(key, str) or not _IDENTIFIER.match(key):
            continue
        if not isinstance(value, (bool, int, float, str)) or value is None:
            continue
        if isinstance(value, float) and not _isfinite(value):
            continue
        try:
            if not hasattr(store, key):
                setattr(store, key, value)
                applied += 1
        except Exception as exc:
            _failure("store_default_failed", exc)
    return applied


def _nested_image_name(value, depth=0, seen=None):
    """Return the name of the image one displayable references, if any.

    A layered image may show another image as one of its layers.  When that
    image is a layered image too, the reference names it rather than an asset
    path, so the reference has to be followed to name the assets it draws.
    """

    if value is None or depth > 4:
        return None
    if seen is None:
        seen = set()
    marker = id(value)
    if marker in seen:
        return None
    seen = seen | {marker}
    for attr in ("name", "_name"):
        candidate = getattr(value, attr, None)
        if isinstance(candidate, str) and candidate:
            return candidate
        if (
            isinstance(candidate, tuple)
            and len(candidate) == 1
            and isinstance(candidate[0], str)
            and candidate[0]
        ):
            return candidate[0]
    for attr in ("target", "child", "image", "d"):
        found = _nested_image_name(getattr(value, attr, None), depth + 1, seen)
        if found is not None:
            return found
    return None


def _nested_layered_stack(value, depth=0):
    """Return the asset sources of a nested layered image.

    The runtime renders a nested layered image with that image's own
    defaults, so the probe duplicates it the same way and records the assets
    it contributes.  The nested layer ids are namespaced with the nested
    image's name, because they belong to a different image definition.
    """

    if depth > 3:
        return []
    name = _nested_image_name(value)
    if not name:
        return []
    resolved_name, displayable = _find_registered_image(name)
    if displayable is None:
        return []
    layered = _find_layered_image(displayable)
    if layered is None:
        return []
    saved_layers = []
    selected = []
    seen_attributes = []
    try:
        saved_layers = _wrap_layers(
            _to_list(getattr(layered, "layers", ())), selected, seen_attributes
        )
        args_class = _displayable_arguments_class()
        if args_class is None:
            _failure("nested_duplicate_failed", RuntimeError("no DisplayableArguments"))
            return []
        args = args_class()
        args.name = _name_tuple(resolved_name)
        args.args = ()
        args.prefix = None
        args.lint = False
        layered._duplicate(args)
        stack, _dropped = _selected_stack(selected, depth + 1)
    except Exception as exc:
        _failure("nested_duplicate_failed", exc)
        return []
    finally:
        _restore_layers(saved_layers)
    return [
        (name + "/" + layer_id, source, size, exact)
        for (layer_id, source, size, exact) in stack
    ]


def _selected_stack(selected, depth=0):
    """Return the layers a layered image really shows, in z-order.

    Each entry is ``(layer_id, source, size, exact)``.  A layer whose
    condition does not hold contributes nothing at all, and a layer that is
    not a plain asset image cannot be reproduced exactly.  A layer that shows
    another layered image contributes that image's own assets instead, and a
    layer whose source cannot be named at all is reported as dropped.
    """

    stack = []
    dropped = []
    for layer, layer_displayable in selected:
        layer_id = _LAYER_IDS.get(id(layer))
        if layer_id is None:
            continue
        effective = _resolve_layer_displayable(layer_displayable)
        if effective is None or _is_null_displayable(effective):
            # The runtime's own pick says this layer shows nothing.
            continue
        source = _displayable_source(effective)
        size = _selected_layer_size(effective)
        if size is None and _is_plain_asset_image(effective):
            size = _asset_image_size(effective)
        if source is None:
            nested = _nested_layered_stack(effective, depth)
            if nested:
                stack.extend(nested)
                continue
            dropped.append(layer_id)
            continue
        exact = _is_plain_asset_image(effective)
        stack.append((layer_id, source, size, exact))
    return stack, dropped


def _fitted_layered_canvas(layered, stack):
    """Return the runtime Fixed canvas for an xfit/yfit layered image.

    Ren'Py sets ``xfit`` and ``yfit`` on a layered image's Fixed by default.
    The Fixed shrinks to the bounding box of the layers it actually shows, so
    the screen area is only the available size, not the output canvas.  The
    bounding box is derived here from runtime-selected layer sizes, never from
    a host-side guess about the script.
    """

    fixed_args = _safe_mapping(getattr(layered, "fixed_args", {}))
    if fixed_args.get("xfit") is not True or fixed_args.get("yfit") is not True:
        return None
    if _to_list(getattr(layered, "at", ())) or _safe_mapping(
        getattr(layered, "transform_args", {})
    ):
        return None
    if not stack or any(not exact for _layer_id, _source, _size, exact in stack):
        return None
    sizes = [size for _layer_id, _source, size, _exact in stack]
    if any(
        not isinstance(size, (tuple, list))
        or len(size) != 2
        or isinstance(size[0], bool)
        or isinstance(size[1], bool)
        or not isinstance(size[0], int)
        or not isinstance(size[1], int)
        or size[0] <= 0
        or size[1] <= 0
        for size in sizes
    ):
        return None
    return [max(int(size[0]) for size in sizes), max(int(size[1]) for size in sizes)]


def _prove_layered(candidate):
    candidate_id = str(candidate.get("candidate_id", ""))
    resolved_name, displayable = _find_registered_image(
        candidate.get("image_name", "")
    )
    if displayable is None:
        _diagnose("layered_image_unavailable:" + candidate_id[:24])
        return dict(candidate)
    layered = _find_layered_image(displayable)
    if layered is None:
        _diagnose("layered_image_not_found:" + candidate_id[:24])
        return dict(candidate)

    attributes = tuple(str(item) for item in _to_list(candidate.get("attributes", ())))
    projection = dict(candidate.get("store_projection") or {})
    saved_store = _set_store_projection(projection)
    saved_layers = []
    selected = []
    seen_attributes = []
    previous_developer = getattr(renpy.config, "developer", False)
    issues = []
    result = None
    stack = []
    dropped_layers = []
    fit_size = None
    try:
        renpy.config.developer = False
        saved_layers = _wrap_layers(
            _to_list(getattr(layered, "layers", ())), selected, seen_attributes
        )
        args_class = _displayable_arguments_class()
        if args_class is None:
            raise RuntimeError("this runtime has no DisplayableArguments class")
        args = args_class()
        args.name = _name_tuple(resolved_name)
        args.args = attributes
        args.prefix = None
        args.lint = False
        result = layered._duplicate(args)
        # The stack is resolved while the store projection is still active,
        # because that is the state the runtime would render.
        stack, dropped_layers = _selected_stack(selected)
        fit_size = _fitted_layered_canvas(layered, stack)
    except Exception as exc:
        _failure("duplicate_failed", exc)
        issues.append("duplicate_failed")
    finally:
        _restore_layers(saved_layers)
        renpy.config.developer = previous_developer

    selected_layer_ids = []
    selected_sources = []
    layer_sizes = {}
    transform_tokens = []
    unresolved_layers = 0
    for layer, _layer_displayable in selected:
        transform_tokens.extend(_transform_names(getattr(layer, "at", ())))
        for mapping in (
            getattr(layer, "transform_args", {}),
            getattr(layer, "group_args", {}),
        ):
            for key, value in _safe_mapping(mapping).items():
                transform_tokens.append(str(key))
                transform_tokens.append(_canonical_hash(value)[:16])

    for layer_id, source, size, exact in stack:
        selected_layer_ids.append(layer_id)
        selected_sources.append(source or "")
        if size is not None:
            layer_sizes[layer_id] = size
        if not exact:
            unresolved_layers += 1
    unresolved_layers += len(dropped_layers)

    resolved_attributes = (
        tuple(sorted(set(seen_attributes[0]))) if seen_attributes else tuple(sorted(attributes))
    )
    displayable_identity = _identity(result) if result is not None else ""
    diagnostics = []
    if transform_tokens:
        diagnostics.append("transform_stack:" + _canonical_hash(transform_tokens)[:16])
    if unresolved_layers:
        diagnostics.append("stack_not_reproducible:%d" % unresolved_layers)
    size = _displayable_size(result)
    if size is not None:
        diagnostics.append("proof_size:%dx%d" % (size[0], size[1]))
    if selected_sources:
        diagnostics.append("proof_stack:" + _canonical_hash(selected_sources)[:16])

    proof_id = _canonical_hash(
        {
            "candidate_id": candidate_id,
            "image": resolved_name,
            "attributes": list(attributes),
            "selected_layer_ids": selected_layer_ids,
            "selected_sources": selected_sources,
            "layer_sizes": layer_sizes,
            "identity": displayable_identity,
            "projection": projection,
        }
    )
    proof = {
        "proof_id": proof_id,
        "candidate_id": candidate_id,
        "compositor": "layeredimage",
        "image_name": resolved_name,
        "attributes": tuple(attributes),
        "store_projection": projection,
        "resolved_attributes": resolved_attributes,
        "selected_layer_ids": tuple(selected_layer_ids),
        "selected_sources": tuple(selected_sources),
        "layer_sizes": layer_sizes,
        "displayable_identity": displayable_identity,
        "selection_resolved": True,
        "stack_hash": "",
        "resolved_stack": {},
        "pixel_hash": None,
        "proof_image": None,
        "proof_sha256": None,
        "diagnostics": (),
    }
    # The store projection stays active while the proof renders: a layered
    # layer may still hold a ``ConditionSwitch``, which re-evaluates its
    # condition against the store at render time.
    try:
        return _finish_proof(
            candidate, proof, result, diagnostics, issues, fit_size=fit_size
        )
    finally:
        _restore_store(saved_store)


def _prove_screen(candidate):
    candidate_id = str(candidate.get("candidate_id", ""))
    name = str(candidate.get("image_name") or "")
    if name not in _SCREEN_NAMES:
        _diagnose("screen_unavailable:" + candidate_id[:24])
        return dict(candidate)
    projection = dict(candidate.get("store_projection") or {})
    saved_store = _set_store_projection(projection)
    displayable = None
    issues = []
    context = renpy.game.context()
    previous_init = context.init_phase
    context.init_phase = False
    try:
        renpy.display.screen.show_screen(name)
        displayable = renpy.display.screen.get_screen(name)
        if displayable is not None:
            displayable.update()
    except Exception as exc:
        _failure("screen_proof_failed", exc)
        issues.append("screen_proof_failed")
    finally:
        try:
            renpy.display.screen.hide_screen(name)
        except Exception as exc:
            _failure("screen_hide_failed", exc)
        context.init_phase = previous_init

    sources = []
    if displayable is not None:
        _collect_sources(displayable, sources)
    displayable_identity = _identity(displayable) if displayable is not None else ""
    diagnostics = []
    if sources:
        diagnostics.append("proof_stack:" + _canonical_hash(sources)[:16])
    proof_id = _canonical_hash(
        {
            "candidate_id": candidate_id,
            "screen": name,
            "sources": sources,
            "identity": displayable_identity,
            "projection": projection,
        }
    )
    proof = {
        "proof_id": proof_id,
        "candidate_id": candidate_id,
        "compositor": "screen",
        "image_name": name,
        "attributes": (),
        "store_projection": projection,
        "resolved_attributes": (),
        "selected_layer_ids": (),
        "selected_sources": tuple(sources),
        "layer_sizes": {},
        "displayable_identity": displayable_identity,
        "selection_resolved": False,
        "stack_hash": "",
        "resolved_stack": {},
        "pixel_hash": None,
        "proof_image": None,
        "proof_sha256": None,
        "diagnostics": (),
    }
    # The store projection stays active while the proof renders: a screen may
    # still hold a ``ConditionSwitch``, which re-evaluates its condition
    # against the store at render time.
    try:
        return _finish_proof(candidate, proof, displayable, diagnostics, issues)
    finally:
        _restore_store(saved_store)


def _expression_displayable(name):
    """Build the displayable the runtime would build for ``show expression``.

    Ren'Py's own ``renpy.easy.displayable`` turns a string operand into a
    displayable: an operand with a file extension becomes an image loaded
    from the game folder or from an archive, and a bare name becomes an
    image reference.  Using the runtime's own conversion keeps the proof
    faithful to what the game actually shows.
    """

    text = str(name).strip()
    if not text:
        return None
    # Ren'Py's parser keeps the quotes in ``show expression "path.jpg"``.
    # Unwrap them before asking the runtime to open the file, otherwise it
    # searches for a file literally named ``"path.jpg"``.
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        literal, valid = _ast_literal(text)
        if valid and isinstance(literal, str):
            text = literal.strip()
    if not text:
        return None
    if "/" in text or "\\" in text:
        text = text.replace("\\", "/")
    try:
        from renpy import easy

        displayable = easy.displayable(text)
    except Exception as exc:
        _failure("expression_displayable_failed", exc)
        return None
    if displayable is None:
        return None
    return displayable


def _prove_expression(candidate):
    candidate_id = str(candidate.get("candidate_id", ""))
    resolved_name, displayable = _find_registered_image(
        candidate.get("image_name", "")
    )
    if displayable is None:
        # ``show expression "some/file.png"`` names no registered image, so
        # the runtime's own string-to-displayable conversion is used.
        displayable = _expression_displayable(candidate.get("image_name", ""))
        if displayable is not None:
            resolved_name = str(candidate.get("image_name", ""))
    if displayable is None:
        _diagnose("expression_image_unavailable:" + candidate_id[:24])
        return dict(candidate)
    if _find_layered_image(displayable) is not None:
        return _prove_layered(candidate)

    projection = dict(candidate.get("store_projection") or {})
    saved_store = _set_store_projection(projection)
    sources = []
    try:
        _collect_sources(displayable, sources)
    except Exception as exc:
        _failure("expression_proof_failed", exc)
    displayable_identity = _identity(displayable)
    compositor = str(candidate.get("compositor", "passthrough"))
    if compositor not in ("expression", "passthrough"):
        compositor = "expression"
    diagnostics = []
    if sources:
        diagnostics.append("proof_stack:" + _canonical_hash(sources)[:16])
    proof_id = _canonical_hash(
        {
            "candidate_id": candidate_id,
            "image": resolved_name,
            "sources": sources,
            "identity": displayable_identity,
            "projection": projection,
        }
    )
    proof = {
        "proof_id": proof_id,
        "candidate_id": candidate_id,
        "compositor": compositor,
        "image_name": resolved_name,
        "attributes": tuple(
            str(item) for item in _to_list(candidate.get("attributes", ()))
        ),
        "store_projection": projection,
        "resolved_attributes": (),
        "selected_layer_ids": (),
        "selected_sources": tuple(sources),
        "layer_sizes": {},
        "displayable_identity": displayable_identity,
        "selection_resolved": False,
        "stack_hash": "",
        "resolved_stack": {},
        "pixel_hash": None,
        "proof_image": None,
        "proof_sha256": None,
        "diagnostics": (),
    }
    # The store projection stays active while the proof renders: a registered
    # image may still hold a ``ConditionSwitch``, which re-evaluates its
    # condition against the store at render time.
    try:
        return _finish_proof(candidate, proof, displayable, diagnostics, [])
    finally:
        _restore_store(saved_store)


def _scope_background_prefixes():
    """Return the normalized background prefixes from the probe scope."""

    scope = _SCOPE if isinstance(_SCOPE, dict) else {}
    return tuple(
        str(item).replace("\\", "/").lower()
        for item in (scope.get("background_prefixes") or ())
    )


def _scope_allows(image_name):
    """Apply the configured scope inside the runtime before probing."""

    scope = _SCOPE if isinstance(_SCOPE, dict) else {}
    include_layered = bool(scope.get("include_layered", True))
    prefixes = _scope_background_prefixes()
    for image in _IMAGES:
        if image.get("name") != image_name:
            continue
        layered = image.get("kind") == "layeredimage" or image_name in _LAYERED_IMAGE_NAMES
        if layered and include_layered:
            return True
        for source in image.get("asset_paths", ()):
            lowered = str(source).replace("\\", "/").lower()
            if any(lowered.startswith(prefix) for prefix in prefixes):
                return True
        return False
    return bool(include_layered)


def _scope_excludes_by_background_prefixes(image_name):
    """Return whether a known image was excluded by its asset prefixes."""

    prefixes = _scope_background_prefixes()
    for image in _IMAGES:
        if image.get("name") != image_name:
            continue
        for source in image.get("asset_paths", ()):
            lowered = str(source).replace("\\", "/").lower()
            if any(lowered.startswith(prefix) for prefix in prefixes):
                return False
        return True
    return False


def _ast_literal(text):
    try:
        value = ast.literal_eval(text)
    except Exception:
        return None, False
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, float) and not _isfinite(value):
            return None, False
        return value, True
    return None, False


_CONDITION_KEYWORDS = frozenset(("and", "or", "not", "in", "is", "True", "False", "None"))


def _condition_equalities(condition):
    """Extract exact ``name == literal`` facts from one branch condition.

    A branch condition is evidence, not a guess: if the runtime reached the
    statements inside that arm, the equality had to hold.  Only plain equality
    against a scalar literal is read; ranges, modulo, negation, function calls,
    and comparisons between two variables remain unresolved.
    """

    if not isinstance(condition, str) or not condition.strip():
        return {}
    try:
        tree = ast.parse(condition.strip(), mode="eval")
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return {}
    result = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        for operator, comparator in zip(node.ops, node.comparators):
            if not isinstance(operator, ast.Eq):
                continue
            for name_node, value_node in (
                (node.left, comparator),
                (comparator, node.left),
            ):
                if not isinstance(name_node, ast.Name) or not isinstance(
                    value_node, ast.Constant
                ):
                    continue
                name = name_node.id
                if name in _CONDITION_KEYWORDS:
                    continue
                value = value_node.value
                if not (value is None or isinstance(value, (bool, int, float, str))):
                    continue
                if isinstance(value, float) and not _isfinite(value):
                    continue
                result[name] = value
                break
    return result


def _threshold_operator(operator):
    """Map one recognized AST comparison to its Ren'Py operator text."""

    if isinstance(operator, ast.Eq):
        return "=="
    if isinstance(operator, ast.NotEq):
        return "!="
    if isinstance(operator, ast.Lt):
        return "<"
    if isinstance(operator, ast.LtE):
        return "<="
    if isinstance(operator, ast.Gt):
        return ">"
    if isinstance(operator, ast.GtE):
        return ">="
    return None


def _threshold_flip(operator):
    if operator == "==":
        return "=="
    if operator == "!=":
        return "!="
    if operator == "<":
        return ">"
    if operator == ">":
        return "<"
    if operator == "<=":
        return ">="
    if operator == ">=":
        return "<="
    return None


def _threshold_scalar(value):
    """Return a projectable scalar literal, or ``None`` when unsupported."""

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)):
        if isinstance(value, float) and not _isfinite(value):
            return None
        return value
    return None


def _threshold_neighbor(value, direction):
    """Return one typed boundary neighbor of a comparison literal."""

    if isinstance(value, bool):
        return not value
    if isinstance(value, float):
        return value + float(direction)
    if isinstance(value, int):
        return value + direction
    if isinstance(value, str):
        if direction > 0:
            return value + "0"
        if not value:
            return None
        return value[:-1]
    return None


def _threshold_satisfying(operator, value):
    if operator == "==":
        return value
    if operator == "!=":
        return _threshold_neighbor(value, 1)
    if operator == ">":
        return _threshold_neighbor(value, 1)
    if operator == ">=":
        return value
    if operator == "<":
        return _threshold_neighbor(value, -1)
    if operator == "<=":
        return value
    return None


def _threshold_failing(operator, value):
    if operator == "==":
        return None
    if operator == "!=":
        return value
    if operator == ">":
        return value
    if operator == ">=":
        return _threshold_neighbor(value, -1)
    if operator == "<":
        return value
    if operator == "<=":
        return _threshold_neighbor(value, 1)
    return None


def _condition_requirements(source):
    """Parse one condition into strict ``(name, operator, literal)`` facts.

    Only literal comparisons joined by ``and`` are recognized.  Calls,
    attribute access, arithmetic, membership, negation, ``or``, variable-to-
    variable comparisons, interpolation, and non-scalar literals fail closed:
    the caller may not invent a store state for that condition.
    """

    if not isinstance(source, str) or not source.strip():
        return None
    text = source.strip()
    if "[" in text or "]" in text or "{" in text or "}" in text:
        return None
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return None
    result = []

    def collect(node):
        if isinstance(node, ast.BoolOp):
            if not isinstance(node.op, ast.And):
                return False
            for value in node.values:
                if not collect(value):
                    return False
            return True
        if isinstance(node, ast.Compare):
            left = node.left
            for operator, comparator in zip(node.ops, node.comparators):
                symbol = _threshold_operator(operator)
                if symbol is None:
                    return False
                if isinstance(left, ast.Name) and isinstance(comparator, ast.Constant):
                    name = left.id
                    value = _threshold_scalar(comparator.value)
                elif isinstance(left, ast.Constant) and isinstance(comparator, ast.Name):
                    name = comparator.id
                    value = _threshold_scalar(left.value)
                    symbol = _threshold_flip(symbol)
                else:
                    return False
                if value is None:
                    return False
                if symbol in (">", ">=", "<", "<=") and isinstance(value, bool):
                    return False
                result.append((name, symbol, value))
                left = comparator
            return True
        # A bare store name is an exact boolean gate.
        if isinstance(node, ast.Name):
            result.append((node.id, "==", True))
            return True
        return False

    if not collect(tree.body) or not result:
        return None
    return tuple(result[:_MAX_FUZZ_LITERALS_PER_CONDITION])


def _image_condition_texts(image_name):
    """Return the distinct layer condition sources of one image."""

    if not image_name:
        return ()
    for image in _IMAGES:
        if image.get("name") != image_name:
            continue
        result = []
        seen = set()
        for layer in image.get("layers", ()):
            for condition in layer.get("conditions", ()):
                source = condition.get("condition")
                if not isinstance(source, str) or not source.strip():
                    continue
                text = source.strip()
                if text in seen:
                    continue
                seen.add(text)
                result.append(text)
                if len(result) >= _MAX_FUZZ_CONDITIONS_PER_IMAGE:
                    return tuple(result)
        return tuple(result)
    return ()


def _threshold_add_value(values, seen, value):
    if value is None:
        return
    if isinstance(value, float) and not _isfinite(value):
        return
    key = (type(value).__name__, repr(value))
    if key in seen:
        return
    seen.add(key)
    values.append(value)


def _threshold_domains(conditions, variables):
    """Return bounded, type-consistent values around each comparison."""

    wanted = set(variables)
    domains = {}
    seen = {}
    for condition in conditions:
        for name, operator, value in condition:
            if name not in wanted:
                continue
            values = domains.setdefault(name, [])
            keys = seen.setdefault(name, set())
            if len(values) >= _MAX_FUZZ_VALUES_PER_VARIABLE:
                continue
            _threshold_add_value(values, keys, value)
            _threshold_add_value(values, keys, _threshold_satisfying(operator, value))
            _threshold_add_value(values, keys, _threshold_failing(operator, value))
    return {name: tuple(values) for name, values in domains.items()}


def _threshold_arm_projection(requirements, variables):
    """Return one typed projection that reaches a parsed condition arm."""

    wanted = set(variables)
    result = {}
    for name, operator, value in requirements:
        if name not in wanted:
            continue
        satisfying = _threshold_satisfying(operator, value)
        if satisfying is None:
            continue
        if name not in result or operator == "==":
            result[name] = satisfying
    return result or None


def _threshold_fuzz_variants(image_name, condition_names):
    """Return bounded threshold deltas for one image and unsupported count."""

    conditions = []
    unsupported = []
    for source in _image_condition_texts(image_name):
        requirements = _condition_requirements(source)
        if requirements is None:
            unsupported.append(source)
            continue
        conditions.append(requirements)
    if unsupported:
        _diagnose(
            "unsupported_threshold_condition:"
            + image_name
            + ":"
            + _canonical_hash(sorted(unsupported))[:16]
        )
    domains = _threshold_domains(conditions, condition_names)
    variants = []
    seen = set()

    def add(delta, kind):
        if not delta:
            return
        key = _canonical_hash(delta)
        if key in seen:
            return
        seen.add(key)
        variants.append((kind, delta))

    for requirements in conditions:
        add(_threshold_arm_projection(requirements, condition_names), "arm")
    for name in sorted(domains):
        for value in domains[name]:
            add({name: value}, "boundary")
    if len(variants) > _MAX_FUZZ_PROJECTIONS_PER_IMAGE:
        _diagnose("threshold_fuzz_budget_exceeded:" + image_name)
    return tuple(variants[:_MAX_FUZZ_PROJECTIONS_PER_IMAGE]), len(unsupported)


def _ast_if_entries(node):
    entries = getattr(node, "entries", None)
    if not isinstance(entries, (list, tuple)):
        return ()
    result = []
    for entry in entries:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            result.append((entry[0], entry[1]))
    return tuple(result)


def _ast_branch_constraints(statements, if_types, label_types=()):
    """Map statement identities to exact store facts implied by enclosing if arms."""

    constraints = {}
    if not if_types:
        return constraints

    def collect(blocks, inherited, seen):
        for statement in _to_list(blocks):
            marker = id(statement)
            if marker in seen:
                continue
            # ``seen`` is path-local.  Add and remove instead of copying a
            # frozenset at every statement: the old copy made a flat walk over
            # all statements quadratic even before nested blocks were counted.
            seen.add(marker)
            try:
                current = inherited
                if label_types and isinstance(statement, label_types):
                    # A label can be entered directly, bypassing the if arm that
                    # contains it, so the arm's equalities stop being exact here.
                    current = {}
                if isinstance(statement, if_types):
                    local = dict(current)
                    for condition, block in _ast_if_entries(statement):
                        derived = dict(local)
                        derived.update(_condition_equalities(condition))
                        collect(block, derived, seen)
                    # An else arm only proves that the condition was false,
                    # which is not an exact value.  Keep inherited facts and
                    # add nothing.  Do not follow ``next`` here: every sibling
                    # after the ``if`` is already in the enclosing block list,
                    # and walking the suffix once per ``if`` was the stall.
                    continue
                if current:
                    constraints[marker] = dict(current)
                # Ren'Py keeps nested statements both in the block container and
                # in ``all_stmts``.  Walk the container too, but never emit a
                # second candidate from it here.
                collect(getattr(statement, "block", None), current, seen)
            finally:
                seen.remove(marker)

    collect(tuple(statements), {}, set())
    return constraints


def _imspec_tag(imspec):
    """Return the image tag a show/hide/scene statement acts on.

    Ren'Py stores an explicit ``as`` tag only in the six- and seven-element
    forms of ``imspec``.  In the short three-element form the third slot is
    the *layer*, not a tag, so it must not be mistaken for one.
    """

    if not isinstance(imspec, (tuple, list)) or not imspec:
        return ""
    if len(imspec) >= 6 and isinstance(imspec[2], str) and imspec[2]:
        return imspec[2]
    name = imspec[0]
    if isinstance(name, (tuple, list)) and name:
        return str(name[0])
    if isinstance(name, str) and name.strip():
        return name.split()[0]
    return ""


def _imspec_expression(imspec):
    """Return the raw expression slot of a show/scene specifier, if present.

    Only the six- and seven-element forms carry an expression.  In the short
    three-element form slot 1 is the ATL list, not an expression.  Ren'Py sets
    this slot for every ``show expression`` statement, including a simple
    string literal, while slot 0 still holds the *quoted* source text.
    """

    if not isinstance(imspec, (tuple, list)) or len(imspec) < 6:
        return ""
    expression = imspec[1]
    return expression if isinstance(expression, str) and expression.strip() else ""


def _literal_expression_path(expression):
    """Unwrap a string-literal ``show expression`` operand into a file path."""

    if not expression:
        return ""
    value, valid = _ast_literal(expression.strip())
    if valid and isinstance(value, str) and _is_asset_string(value):
        return value.replace("\\", "/").strip()
    return ""


def _merge_sticky_attributes(attributes, sticky, image_name):
    """Merge Ren'Py's carried-over attributes into a consecutive ``show``.

    A second ``show`` of the same tag only lists the attributes it changes.
    Attributes belonging to groups the new statement does not mention stay
    active at runtime.  The image graph records those groups, so stale
    attributes from the same groups can be dropped instead of doubled.
    """

    if not sticky:
        return tuple(attributes)
    mapping = {}
    for image in _IMAGES:
        if image.get("name") == image_name:
            candidate = image.get("attribute_to_groups") or {}
            if isinstance(candidate, dict):
                mapping = candidate
            break
    touched = set()
    for attribute in attributes:
        for group in _to_list(mapping.get(attribute)):
            touched.add(str(group))
    merged = []
    seen = set()
    for attribute in attributes:
        if attribute not in seen:
            seen.add(attribute)
            merged.append(attribute)
    for attribute in sticky:
        groups = set(str(group) for group in _to_list(mapping.get(attribute)))
        if groups and groups & touched:
            continue
        if attribute not in seen:
            seen.add(attribute)
            merged.append(attribute)
    return tuple(merged)


def _ast_show_specs():
    """Harvest concrete ``show``/``scene`` combinations and their literal store state."""

    specs = []
    script = getattr(renpy, "game", None)
    parsed = getattr(getattr(script, "script", None), "all_stmts", ()) if script else ()
    show_types = ()
    scene_types = ()
    hide_types = ()
    label_types = ()
    python_types = ()
    if_types = ()
    ast_module = getattr(renpy, "ast", None)
    if ast_module is not None:
        show_types = tuple(
            item
            for item in (getattr(ast_module, "Show", None), getattr(ast_module, "ShowIf", None))
            if isinstance(item, type)
        )
        scene_types = tuple(
            item for item in (getattr(ast_module, "Scene", None),) if isinstance(item, type)
        )
        hide_types = tuple(
            item for item in (getattr(ast_module, "Hide", None),) if isinstance(item, type)
        )
        label_types = tuple(
            item for item in (getattr(ast_module, "Label", None),) if isinstance(item, type)
        )
        python_types = tuple(
            item
            for item in (getattr(ast_module, "Python", None),)
            if isinstance(item, type)
        )
        if_types = tuple(
            item for item in (getattr(ast_module, "If", None),) if isinstance(item, type)
        )
    _write_progress(18, detail="ast:enter")
    branch_constraints = _ast_branch_constraints(parsed, if_types, label_types)
    _write_progress(19, detail="ast:branch_constraints")
    statement_states = []
    statement_branches = []
    active_assignments = {}
    active_attributes = {}
    parsed_statements = _to_list(parsed)
    for index, node in enumerate(parsed_statements):
        _write_progress(
            19 + (index + 1) // max(1, len(parsed_statements)),
            detail="ast:statements:%d" % (index + 1),
        )
        if python_types and isinstance(node, python_types):
            code = getattr(node, "code", None)
            # Ren'Py 8 stores Python statements as PyCode objects whose source
            # text lives in ``.source``.  Keep the legacy string form working.
            source = getattr(code, "source", code)
            if isinstance(source, str):
                for raw_name, raw_value in re.findall(
                    r"(?m)^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^\r\n#]+)", source
                ):
                    value, valid = _ast_literal(raw_value.strip())
                    if valid:
                        # Last literal assignment before the next show wins.
                        active_assignments[raw_name] = value
        if label_types and isinstance(node, label_types):
            # Neither attributes nor literal store state can be assumed to
            # carry across label boundaries in this linearized view.
            active_attributes = {}
            active_assignments = {}
            continue
        if not (show_types or scene_types or hide_types):
            continue
        is_show = bool(show_types and isinstance(node, show_types))
        is_scene = bool(scene_types and isinstance(node, scene_types))
        is_hide = bool(hide_types and isinstance(node, hide_types))
        if not (is_show or is_scene or is_hide):
            continue
        script_name = _normalize_script_path(getattr(node, "filename", ""))
        if script_name is None:
            # Ren'Py's common library and non-active scripts are outside the
            # configured game states; their ``show`` statements are not ours.
            continue
        if is_scene:
            # ``scene`` clears every tag, even when it shows no image.
            active_attributes = {}
        imspec = getattr(node, "imspec", None)
        if not isinstance(imspec, (tuple, list)) or not imspec:
            continue
        tag = _imspec_tag(imspec)
        if is_hide:
            if tag:
                active_attributes.pop(tag, None)
            continue
        # Ren'Py 7 and 8 both store the image specification in ``imspec[0]``.
        # ``node.name`` is a translation key such as (filename, hash, line),
        # never the image name, so it must not be used here.  For a
        # ``show expression`` statement slot 0 holds the *source text* of the
        # operand (quotes included), while slot 1 holds the same expression.
        # A literal path can be unwrapped into a real candidate; a computed
        # expression has no stable image identity and is skipped cleanly.
        name = imspec[0]
        expression = _imspec_expression(imspec)
        if expression:
            literal_path = _literal_expression_path(expression)
            if not literal_path:
                _diagnose(
                    "dynamic_expression_skipped:"
                    + (tag or "untagged")
                    + ":"
                    + _canonical_hash(expression)[:16]
                )
                continue
            tokens = [literal_path]
        elif not name:
            _diagnose(
                "dynamic_expression_skipped:"
                + (tag or "untagged")
                + ":"
                + _canonical_hash("")[:16]
            )
            continue
        elif isinstance(name, (tuple, list)):
            tokens = [str(item) for item in name if isinstance(item, str)]
        else:
            tokens = str(name).split()
        if not tokens or not tokens[0]:
            continue
        image_name = tokens[0]
        attributes = tuple(tokens[1:])
        explicit = getattr(node, "attrs", None) or getattr(node, "attributes", None)
        if isinstance(explicit, (tuple, list)):
            attributes = tuple(
                sorted(set(attributes) | set(item for item in explicit if isinstance(item, str)))
            )
        attributes = _merge_sticky_attributes(
            attributes, active_attributes.get(tag, ()), image_name
        )
        active_attributes[tag] = attributes
        try:
            line = int(getattr(node, "linenumber", 0) or 0)
        except (TypeError, ValueError):
            line = 0
        branch = dict(branch_constraints.get(id(node), {}))
        state = dict(active_assignments)
        # An enclosing if arm is exact evidence, so it outranks any literal
        # assignment seen earlier on the linearized statement list.
        state.update(branch)
        specs.append((image_name, attributes, script_name, line, is_scene))
        statement_states.append(state)
        statement_branches.append(branch)
    _write_progress(20, detail="ast:complete")
    return specs, statement_states, statement_branches


def _ast_candidate_record(
    image_name,
    attributes,
    script_name,
    line,
    projection,
    diagnostics,
):
    digest = _canonical_hash(
        {
            "compositor": "layeredimage",
            "image_name": image_name,
            "attributes": list(attributes),
            "store_projection": projection,
        }
    )
    return {
        "candidate_id": digest,
        "source": "{0}:{1}".format(script_name or "runtime-ast", line),
        "compositor": (
            "layeredimage" if image_name in _LAYERED_IMAGE_NAMES else "expression"
        ),
        "image_name": image_name,
        "attributes": list(attributes),
        "store_projection": projection,
        "proof_id": None,
        "proven": False,
        "diagnostics": tuple(diagnostics),
    }


def _threshold_candidate_record(
    image_name,
    attributes,
    script_name,
    line,
    base_state,
    delta,
    kind,
    unsupported,
):
    """Build one fuzz proposal; the runtime still decides what it displays."""

    projection = dict(base_state)
    for name, value in delta.items():
        if not isinstance(name, str) or not _IDENTIFIER.match(name):
            continue
        if value is None or not isinstance(value, (bool, int, float, str)):
            continue
        if isinstance(value, float) and not _isfinite(value):
            continue
        projection[name] = value
    diagnostics = ["ast_harvested", "threshold_fuzz"]
    diagnostics.append(
        "threshold_fuzz_arm" if kind == "arm" else "threshold_fuzz_boundary"
    )
    if unsupported:
        diagnostics.append("threshold_fuzz_unsupported")
    return _ast_candidate_record(
        image_name, attributes, script_name, line, projection, diagnostics
    )


def _ast_candidate_proposals():
    """Build runtime-validated candidates from concrete script states."""

    if not _HARVEST_AST_USAGES or _MAX_CANDIDATES <= 0:
        return []
    _write_progress(18, detail="ast:candidates:enter")
    specs, statement_states, statement_branches = _ast_show_specs()
    _write_progress(20, detail="ast:candidates:harvested")
    seen = set()
    proposals = []
    fuzz_by_image = {}
    fuzz_seen = {}
    variant_cache = {}
    for (
        (image_name, attributes, script_name, line, is_scene),
        statement_state,
        branch_state,
    ) in zip(specs, statement_states, statement_branches):
        if not _scope_allows(image_name):
            if is_scene and _scope_excludes_by_background_prefixes(image_name):
                _diagnose(
                    "scope_scene_excluded_by_background_prefixes:"
                    + image_name
                    + ":"
                    + script_name
                    + ":"
                    + str(line)
                )
            continue
        condition_names = tuple(_image_condition_names(image_name)[:16])
        # Assignment hints stay limited to variables the image itself reads.
        # Branch equalities are exact for this statement even when the variable
        # lives only in the enclosing script condition, so they are always part
        # of the proposed projection.  Runtime defaults and all other store
        # variables remain authoritative during proof generation.
        projection = {
            name: value
            for name, value in statement_state.items()
            if name in condition_names or name in branch_state
        }
        diagnostics = ["ast_harvested"]
        if branch_state:
            diagnostics.append("branch_projection:" + _canonical_hash(branch_state)[:16])
        candidate = _ast_candidate_record(
            image_name, attributes, script_name, line, projection, diagnostics
        )
        digest = candidate["candidate_id"]
        if digest not in seen:
            seen.add(digest)
            proposals.append(candidate)
            if len(proposals) >= _MAX_CANDIDATES:
                _write_progress(20, detail="ast:candidates:limit")
                return proposals
        if not condition_names:
            continue
        cache_key = (image_name, condition_names)
        if cache_key not in variant_cache:
            variant_cache[cache_key] = _threshold_fuzz_variants(
                image_name, condition_names
            )
        variants, unsupported = variant_cache[cache_key]
        image_fuzz = fuzz_by_image.setdefault(image_name, [])
        image_digests = fuzz_seen.setdefault(image_name, set())
        for kind, delta in variants:
            if len(image_fuzz) >= _MAX_FUZZ_PROJECTIONS_PER_IMAGE:
                break
            fuzz = _threshold_candidate_record(
                image_name,
                attributes,
                script_name,
                line,
                projection,
                delta,
                kind,
                unsupported,
            )
            fuzz_digest = fuzz["candidate_id"]
            if fuzz_digest in image_digests:
                continue
            image_digests.add(fuzz_digest)
            image_fuzz.append(fuzz)
    _write_progress(20, detail="ast:candidates:fuzz")
    fuzz_images = sorted(
        image_name for image_name, items in fuzz_by_image.items() if items
    )
    for index in range(
        max((len(fuzz_by_image[name]) for name in fuzz_images), default=0)
    ):
        for image_name in fuzz_images:
            items = fuzz_by_image[image_name]
            if index >= len(items):
                continue
            candidate = items[index]
            digest = candidate["candidate_id"]
            if digest in seen:
                continue
            seen.add(digest)
            proposals.append(candidate)
            if len(proposals) >= _MAX_CANDIDATES:
                _write_progress(20, detail="ast:candidates:limit")
                return proposals
    _write_progress(20, detail="ast:candidates:complete")
    return proposals


def _generate_all_proofs():
    # Runtime-harvested show/scene states are authoritative; static host
    # proposals are only a fallback channel.  Put the runtime states first so
    # a bounded run keeps them when the combined set exceeds the cap.
    candidates = list(_ast_candidate_proposals()) if _HARVEST_AST_USAGES else []
    candidates.extend(_REQUEST.get("candidates") or ())
    seen = set()
    unique = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            _diagnose("invalid_candidate_record")
            continue
        key = str(candidate.get("candidate_id", "")) or _canonical_hash(candidate)
        if key in seen:
            continue
        seen.add(key)
        unique.append(candidate)
    if len(unique) > _MAX_CANDIDATES:
        _diagnose("candidate_limit_exceeded")
        unique = unique[:_MAX_CANDIDATES]
    _write_progress(20, detail="proofs:enter")
    total_candidates = max(1, len(unique))
    for index, candidate in enumerate(unique):
        if not isinstance(candidate, dict):
            continue
        compositor = str(candidate.get("compositor", "passthrough"))
        try:
            if compositor == "screen":
                updated = _prove_screen(candidate)
            elif compositor == "layeredimage":
                updated = _prove_layered(candidate)
            elif compositor in ("expression", "passthrough"):
                updated = _prove_expression(candidate)
            else:
                _diagnose("unsupported_candidate_compositor")
                updated = dict(candidate)
        except Exception as exc:
            _failure("proof_failed", exc)
            updated = dict(candidate)
        _PROOF_CANDIDATES.append(updated)
        _write_progress(
            _front_loaded_progress(20, 80, index, total_candidates),
            detail="proofs:%d/%d" % (index + 1, total_candidates),
        )
    _write_progress(80, detail="proofs:complete")


def _candidate_source_location(source):
    text = str(source or "")
    script = ""
    line = 0
    if ":" in text:
        head, tail = text.rsplit(":", 1)
        if tail.isdigit():
            script = _normalize_script_path(head) or ""
            line = int(tail)
    return script, line


def _candidate_layer(name):
    """Return the layer Ren'Py assigns to a candidate's image tag."""

    tag = _safe_text(name[0]) if name else ""
    if not tag:
        return "master"
    return _safe_text(renpy.exports.default_layer(None, tag)) or "master"


def _simulate_usages():
    targets = _PROOF_CANDIDATES[:_MAX_USAGES]
    total_targets = max(1, len(targets))
    if not targets:
        _write_progress(90, detail="usages:complete")
        return
    context = renpy.game.context()
    previous_init = context.init_phase
    context.init_phase = False
    global _CURRENT_CANDIDATE_ID
    global _CURRENT_STATEMENT
    try:
        for index, candidate in enumerate(targets):
            if len(_USAGES) >= _MAX_USAGES:
                break
            candidate_id = str(candidate.get("candidate_id", ""))
            compositor = str(candidate.get("compositor", "passthrough"))
            script, line = _candidate_source_location(candidate.get("source", ""))
            _CURRENT_CANDIDATE_ID = candidate_id
            _CURRENT_STATEMENT = ("candidate", script, line)
            saved_store = _set_store_projection(candidate.get("store_projection", {}))
            try:
                if compositor == "screen":
                    name = str(candidate.get("image_name") or "")
                    if name in _SCREEN_NAMES:
                        renpy.display.screen.show_screen(name)
                        renpy.display.screen.hide_screen(name)
                    else:
                        _diagnose("screen_candidate_unavailable")
                    continue
                resolved_name, displayable = _find_registered_image(
                    candidate.get("image_name", "")
                )
                if displayable is None:
                    _diagnose("usage_image_unavailable")
                    continue
                name = _name_tuple(resolved_name)
                layer = _candidate_layer(name)
                attributes = tuple(
                    str(item) for item in _to_list(candidate.get("attributes", ()))
                )
                renpy.exports.scene(layer)
                renpy.config.show(name=name + attributes, layer=layer)
                # A game may wrap ``renpy.exports.hide`` and expect the
                # string form of the name, so the name is handed over the
                # way the runtime's own statement hands it over.
                renpy.exports.hide(" ".join(name))
            except Exception as exc:
                _failure("usage_capture_failed", exc)
            finally:
                _restore_store(saved_store)
                _write_progress(
                    _front_loaded_progress(80, 90, index, total_targets),
                    detail="usages:%d/%d" % (index + 1, total_targets),
                )
    finally:
        context.init_phase = previous_init
        _CURRENT_CANDIDATE_ID = ""
        _CURRENT_STATEMENT = ("", "", 0)
        _write_progress(90, detail="usages:complete")


def _audit_copy_value(value, depth=0):
    """Copy nested scene-list containers without copying displayable entries."""

    if depth >= 4:
        return value
    if isinstance(value, dict):
        return {
            key: _audit_copy_value(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return tuple(value)
    return value


def _audit_scene_snapshot():
    """Snapshot scene-list attributes so an audit replay can be rolled back."""

    try:
        context = renpy.game.context()
        scene_lists = getattr(context, "scene_lists", None)
        if scene_lists is None:
            return None
        attributes = {
            name: _audit_copy_value(value)
            for name, value in vars(scene_lists).items()
        }
        return context, scene_lists, scene_lists, attributes
    except Exception as exc:
        _failure("script_play_audit_scene_snapshot_failed", exc)
        return None


def _restore_audit_scene(snapshot):
    if snapshot is None:
        return
    context, scene_lists, original_scene_lists, attributes = snapshot
    try:
        current = vars(scene_lists)
        for name in list(current):
            if name not in attributes:
                delattr(scene_lists, name)
        for name, value in attributes.items():
            setattr(scene_lists, name, value)
        if (
            hasattr(context, "scene_lists")
            and getattr(context, "scene_lists", None) is not original_scene_lists
        ):
            context.scene_lists = original_scene_lists
    except Exception as exc:
        _failure("script_play_audit_scene_restore_failed", exc)


def _audit_rollback_snapshot():
    """Suspend rollback checkpoints for the duration of an audit replay."""

    log = getattr(renpy.game, "log", None)
    if log is None:
        return None
    contexts = getattr(renpy.game, "contexts", None)
    first_context = contexts[0] if contexts else None
    snapshot = {
        "log": log,
        "suspended": getattr(log, "checkpointing_suspended", False),
        "current": getattr(log, "current", None),
        "current_not_greedy": getattr(
            getattr(log, "current", None), "not_greedy", None
        ),
        "first_context": first_context,
        "force_checkpoint": getattr(first_context, "force_checkpoint", None),
        "force_checkpoint_present": bool(
            first_context is not None
            and hasattr(first_context, "force_checkpoint")
        ),
    }
    suspend = getattr(log, "suspend_checkpointing", None)
    if callable(suspend):
        try:
            suspend(True)
        except Exception as exc:
            _failure("script_play_audit_rollback_failed", exc)
    return snapshot


def _restore_audit_rollback(snapshot):
    if snapshot is None:
        return
    log = snapshot["log"]
    suspend = getattr(log, "suspend_checkpointing", None)
    if callable(suspend):
        try:
            suspend(snapshot["suspended"])
        except Exception as exc:
            _failure("script_play_audit_rollback_restore_failed", exc)
    current = snapshot["current"]
    if current is not None and hasattr(current, "not_greedy"):
        try:
            current.not_greedy = snapshot["current_not_greedy"]
        except Exception as exc:
            _failure("script_play_audit_rollback_restore_failed", exc)
    if snapshot["force_checkpoint_present"]:
        try:
            snapshot["first_context"].force_checkpoint = snapshot[
                "force_checkpoint"
            ]
        except Exception as exc:
            _failure("script_play_audit_rollback_restore_failed", exc)


def _audit_store_assignments(node):
    code = getattr(node, "code", None)
    source = getattr(code, "source", code)
    if not isinstance(source, str):
        return {}
    assignments = {}
    for raw_name, raw_value in re.findall(
        r"(?m)^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^\r\n#]+)", source
    ):
        name = raw_name.strip()
        value, valid = _ast_literal(raw_value.strip())
        if not valid or not _IDENTIFIER.match(name):
            continue
        assignments[name] = value
        if len(assignments) >= MAX_SCRIPT_PLAY_ASSIGNMENTS:
            break
    return assignments


def _audit_image_tokens(node):
    imspec = getattr(node, "imspec", None)
    if not isinstance(imspec, (tuple, list)) or not imspec:
        return ()
    expression = _imspec_expression(imspec)
    if expression:
        literal_path = _literal_expression_path(expression)
        return (literal_path,) if literal_path else ()
    name = imspec[0]
    if isinstance(name, (tuple, list)):
        return tuple(str(item) for item in name if isinstance(item, str))
    return tuple(str(name).split())


def _audit_line(node):
    try:
        return int(getattr(node, "linenumber", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _audit_store_projection(image_name):
    """Return the condition-relevant store values observed by an audit show."""

    result = {}
    store = renpy.store
    for name in _image_condition_names(image_name)[:16]:
        try:
            value = getattr(store, name)
        except Exception:
            continue
        if value is None or isinstance(value, (bool, int, float, str)):
            if isinstance(value, float) and not _isfinite(value):
                continue
            result[name] = value
    return result


def _audit_candidate_present(image_name, attributes, projection):
    for candidate in _PROOF_CANDIDATES:
        if candidate.get("image_name") != image_name:
            continue
        candidate_attributes = tuple(
            str(item) for item in _to_list(candidate.get("attributes", ()))
        )
        if candidate_attributes != attributes:
            continue
        candidate_projection = candidate.get("store_projection")
        if not isinstance(candidate_projection, dict):
            continue
        normalized = {
            key: value
            for key, value in candidate_projection.items()
            if key in projection
        }
        if normalized == projection:
            return True
    return False


def _audit_observe_show(image_name, attributes):
    if not _scope_allows(image_name):
        return
    resolved_name, displayable = _find_registered_image(image_name)
    if displayable is None:
        _diagnose("script_play_audit_image_unavailable:" + image_name)
        return
    name = _name_tuple(resolved_name)
    if not name:
        return
    layer = _candidate_layer(name)
    renpy.config.show(name=name + tuple(attributes), layer=layer)
    _, visible_stack, _ = _scene_snapshot()
    projection = _audit_store_projection(image_name)
    digest = _canonical_hash(
        {
            "image_name": image_name,
            "attributes": list(attributes),
            "store_projection": projection,
            "visible_stack": list(visible_stack),
        }
    )[:16]
    if digest not in _SCRIPT_PLAY_OBSERVATIONS:
        _SCRIPT_PLAY_OBSERVATIONS.append(digest)
    if not _audit_candidate_present(image_name, attributes, projection):
        _SCRIPT_PLAY_MISSING.add(digest)
        _diagnose("script_play_audit_missing_candidate:" + image_name + ":" + digest)


def _script_play_audit():
    """Replay a bounded active-script sequence as non-authoritative diagnostics."""

    global _SCRIPT_PLAY_AUDIT_ACTIVE
    global _SCRIPT_PLAY_STATEMENTS
    global _CURRENT_CANDIDATE_ID
    global _CURRENT_STATEMENT
    if not _SCRIPT_PLAY_AUDIT:
        return
    budget = max(0, int(_SCRIPT_PLAY_AUDIT_MAX_STATEMENTS))
    if budget <= 0:
        _diagnose("script_play_audit_budget_exceeded:0")
        return
    script = getattr(renpy, "game", None)
    parsed = getattr(getattr(script, "script", None), "all_stmts", ())
    statements = [
        node
        for node in _to_list(parsed)
        if _normalize_script_path(getattr(node, "filename", "")) in _ACTIVE_SCRIPTS
    ]
    if len(statements) > budget:
        _diagnose("script_play_audit_budget_exceeded:" + str(budget))
        statements = statements[:budget]

    ast_module = getattr(renpy, "ast", None)
    show_types = _audit_statement_types(ast_module, ("Show", "ShowIf"))
    scene_types = _audit_statement_types(ast_module, ("Scene",))
    hide_types = _audit_statement_types(ast_module, ("Hide",))
    label_types = _audit_statement_types(ast_module, ("Label",))
    python_types = _audit_statement_types(ast_module, ("Python",))

    context = renpy.game.context()
    previous_init = context.init_phase
    previous_candidate = _CURRENT_CANDIDATE_ID
    previous_statement = _CURRENT_STATEMENT
    rollback_snapshot = _audit_rollback_snapshot()
    scene_snapshot = _audit_scene_snapshot()
    store_saved = {}
    active_attributes = {}
    _SCRIPT_PLAY_AUDIT_ACTIVE = True
    try:
        context.init_phase = False
        _CURRENT_CANDIDATE_ID = ""
        for node in statements:
            _SCRIPT_PLAY_STATEMENTS += 1
            script_name = _normalize_script_path(
                getattr(node, "filename", "")
            ) or ""
            line = _audit_line(node)
            _CURRENT_STATEMENT = ("script_play_audit", script_name, line)
            if label_types and isinstance(node, label_types):
                active_attributes = {}
                continue
            if python_types and isinstance(node, python_types):
                saved = _set_store_projection(_audit_store_assignments(node))
                for key, value in saved.items():
                    if key not in store_saved:
                        store_saved[key] = value
                continue
            if scene_types and isinstance(node, scene_types):
                active_attributes = {}
                try:
                    renpy.exports.scene()
                except Exception as exc:
                    _failure("script_play_audit_scene_failed", exc)
                continue
            if hide_types and isinstance(node, hide_types):
                tag = _imspec_tag(getattr(node, "imspec", None))
                if tag:
                    active_attributes.pop(tag, None)
                    try:
                        renpy.exports.hide(tag)
                    except Exception as exc:
                        _failure("script_play_audit_hide_failed", exc)
                continue
            if show_types and isinstance(node, show_types):
                tokens = _audit_image_tokens(node)
                if not tokens or not tokens[0]:
                    continue
                image_name = tokens[0]
                attributes = tuple(tokens[1:])
                tag = _imspec_tag(getattr(node, "imspec", None)) or image_name
                explicit = getattr(node, "attrs", None) or getattr(
                    node, "attributes", None
                )
                if isinstance(explicit, (tuple, list)):
                    attributes = tuple(
                        sorted(
                            set(attributes)
                            | set(item for item in explicit if isinstance(item, str))
                        )
                    )
                attributes = _merge_sticky_attributes(
                    attributes, active_attributes.get(tag, ()), image_name
                )
                active_attributes[tag] = attributes
                _audit_observe_show(image_name, attributes)
    except Exception as exc:
        _failure("script_play_audit_failed", exc)
    finally:
        _SCRIPT_PLAY_AUDIT_ACTIVE = False
        if store_saved:
            _restore_store(dict(reversed(list(store_saved.items()))))
        _restore_audit_scene(scene_snapshot)
        _restore_audit_rollback(rollback_snapshot)
        context.init_phase = previous_init
        _CURRENT_CANDIDATE_ID = previous_candidate
        _CURRENT_STATEMENT = previous_statement
    _write_progress(
        92,
        detail="script_play_audit:%d:%d"
        % (_SCRIPT_PLAY_STATEMENTS, len(_SCRIPT_PLAY_OBSERVATIONS)),
    )
    _diagnose(
        "script_play_audit_complete:%d:%d:%d"
        % (
            _SCRIPT_PLAY_STATEMENTS,
            len(_SCRIPT_PLAY_OBSERVATIONS),
            len(_SCRIPT_PLAY_MISSING),
        )
    )


def _audit_statement_types(ast_module, names):
    result = []
    for name in names:
        candidate = getattr(ast_module, name, None)
        if isinstance(candidate, type):
            result.append(candidate)
    return tuple(result)


def _construct_interface():
    """Construct the interface the runtime needs to resolve displayables.

    ``Interface()`` construction is cheap and leaves ``renpy.display.draw``
    available for size and stack resolution.  ``interface.start()`` is the
    expensive part and is deferred until a real proof render needs it.
    """

    global _RENDERER_PREPARED
    if _RENDERER_PREPARED:
        return
    try:
        _write_progress(18, detail="renderer:enter")
        if renpy.game.interface is None:
            _write_progress(18, detail="renderer:interface_constructing")
            renpy.display.core.Interface()
            _write_progress(18, detail="renderer:interface_constructed")
        else:
            _write_progress(18, detail="renderer:interface_reused")
        _RENDERER_PREPARED = True
    except Exception as exc:
        _failure("renderer_unavailable", exc)


def _start_renderer():
    """Start the renderer on demand, just before the first real render."""

    global _RENDERER_STARTED
    global _RENDERER_MODE
    if _RENDERER_STARTED:
        return
    _construct_interface()
    if renpy.game.interface is None:
        return
    try:
        _write_progress(19, detail="renderer:starting")
        renpy.game.interface.start()
        _RENDERER_STARTED = True
        _RENDERER_MODE = "proof"
        _write_progress(19, detail="renderer:started")
    except Exception as exc:
        _failure("renderer_unavailable", exc)


def _guard_summary():
    layer_transforms = 0
    layer_transform_args = 0
    layer_group_args = 0
    layer_ifs = 0
    condition_count = 0
    condition_sources = 0
    geometry_layers = 0
    filter_layers = 0
    animation_layers = 0
    image_transforms = 0
    screen_signals = set()
    for image in _IMAGES:
        if image.get("at"):
            image_transforms += 1
        if image.get("transform_args"):
            image_transforms += 1
        if image.get("offer_screen") is True:
            image_transforms += 1
        for layer in image.get("layers", []):
            if layer.get("at"):
                layer_transforms += 1
            if layer.get("transform_args"):
                layer_transform_args += 1
            if layer.get("group_args"):
                layer_group_args += 1
            if layer.get("if_all") or layer.get("if_any") or layer.get("if_not"):
                layer_ifs += 1
            keys = set(layer.get("transform_args", {})) | set(
                layer.get("group_args", {})
            )
            if keys & _GEOMETRY_KEYS:
                geometry_layers += 1
            if keys & _FILTER_KEYS:
                filter_layers += 1
            if keys & _ANIMATION_KEYS:
                animation_layers += 1
            for condition in layer.get("conditions", []):
                condition_count += 1
                if condition.get("condition") is not None:
                    condition_sources += 1
                if condition.get("if_all") or condition.get("if_any") or condition.get(
                    "if_not"
                ):
                    layer_ifs += 1
                if condition.get("at") or condition.get("transform_args") or condition.get(
                    "group_args"
                ):
                    layer_transforms += 1
    for screen in _SCREENS:
        screen_signals.update(screen.get("metadata", {}).get("signals", []))

    guards = {
        "layer_count": sum(len(image.get("layers", [])) for image in _IMAGES),
        "layers_with_at": layer_transforms,
        "layers_with_transform_args": layer_transform_args,
        "layers_with_group_args": layer_group_args,
        "layers_with_if_predicates": layer_ifs,
        "layers_with_geometry": geometry_layers,
        "layers_with_filters": filter_layers,
        "layers_with_animation_keys": animation_layers,
        "images_with_transforms": image_transforms,
        "condition_count": condition_count,
        "conditions_with_source": condition_sources,
        "screen_signals": sorted(screen_signals),
        "renderer_started": _RENDERER_STARTED,
        "candidate_limit": _MAX_CANDIDATES,
        "usage_limit": _MAX_USAGES,
    }
    guards["pillow_fast_path_possible"] = not any(
        (
            guards["layers_with_at"],
            guards["layers_with_transform_args"],
            guards["layers_with_group_args"],
            guards["layers_with_if_predicates"],
            guards["layers_with_geometry"],
            guards["layers_with_filters"],
            guards["layers_with_animation_keys"],
            guards["images_with_transforms"],
            guards["screen_signals"],
        )
    )
    return guards


def _stats():
    return {
        "image_count": len(_IMAGES),
        "layered_image_count": sum(
            1 for image in _IMAGES if image.get("kind") == "layeredimage"
        ),
        "layer_count": sum(len(image.get("layers", [])) for image in _IMAGES),
        "condition_count": sum(
            len(layer.get("conditions", []))
            for image in _IMAGES
            for layer in image.get("layers", [])
        ),
        "group_count": sum(len(image.get("groups", [])) for image in _IMAGES),
        "attribute_count": sum(len(image.get("attributes", [])) for image in _IMAGES),
        "asset_path_count": sum(len(image.get("asset_paths", [])) for image in _IMAGES),
        "screen_count": len(_SCREENS),
        "screen_node_count": sum(len(screen.get("nodes", [])) for screen in _SCREENS),
        "character_count": len(_CHARACTERS),
        "character_alias_count": len(_CHARACTER_ALIASES),
        "speaker_observation_count": len(_SPEAKER_OBSERVATIONS),
        "usage_count": len(_USAGES),
        "candidate_count": len(_PROOF_CANDIDATES),
        "proof_count": len(_PROOFS),
        "diagnostic_count": len(set(_DIAGNOSTICS)),
        "script_play_audit_enabled": _SCRIPT_PLAY_AUDIT,
        "script_play_audit_statements": _SCRIPT_PLAY_STATEMENTS,
        "script_play_audit_observations": len(_SCRIPT_PLAY_OBSERVATIONS),
        "script_play_audit_missing_candidates": len(_SCRIPT_PLAY_MISSING),
        "validation_mode": _VALIDATION_MODE,
        "validation_outcomes": dict(_VALIDATION_OUTCOMES),
        "timings_ms": _TIMER.snapshot() if _TIMER is not None else {},
    }


def _layeredimage_namespace():
    """Return the namespace that holds the layered-image runtime classes."""

    for name in ("layeredimage",):
        namespace = getattr(renpy.store, name, None)
        if namespace is not None:
            return namespace
    module = sys.modules.get("store.layeredimage")
    if module is not None:
        return module
    return renpy.store


def _displayable_arguments_class():
    """Return the runtime's ``DisplayableArguments`` class.

    The class moved from ``renpy.display.core`` to ``renpy.display.displayable``
    during the 7.x series, so the probe asks the runtime instead of assuming.
    """

    for name in ("displayable", "core"):
        module = getattr(renpy.display, name, None)
        if module is None:
            continue
        found = getattr(module, "DisplayableArguments", None)
        if found is not None:
            return found
    return None


def _displayable_arguments_module():
    """Return the module that defines ``DisplayableArguments`` in this runtime.

    The class moved from ``renpy.display.core`` to ``renpy.display.displayable``
    during the 7.x series, so the probe asks the runtime instead of assuming.
    """

    for name in ("displayable", "core"):
        module = getattr(renpy.display, name, None)
        if module is not None and hasattr(module, "DisplayableArguments"):
            return "renpy.display." + name
    return ""


def _capabilities():
    """Report the runtime features this probe depends on.

    Every entry is read from the running engine so that one probe works
    across Ren'Py 7.x through 8.6.x.  The host must never assume a feature
    exists; it only mirrors what the runtime reported.
    """

    config = renpy.config
    draw = getattr(renpy.display, "draw", None)
    namespace = _layeredimage_namespace()
    condition_group = getattr(namespace, "ConditionGroup", None)
    return {
        "python_version": "%d.%d" % (sys.version_info[0], sys.version_info[1]),
        "renderer_prepared": _RENDERER_PREPARED,
        "renderer_started": _RENDERER_STARTED,
        "renderer_mode": _RENDERER_MODE,
        "adjust_attributes": hasattr(config, "adjust_attributes"),
        "default_attribute_callbacks": hasattr(config, "default_attribute_callbacks"),
        "layeredimage_offer_screen": hasattr(config, "layeredimage_offer_screen"),
        "max_texture_size": _pair_size(getattr(config, "max_texture_size", None)),
        "physical_width": getattr(config, "physical_width", None),
        "physical_height": getattr(config, "physical_height", None),
        "screen_width": int(config.screen_width),
        "screen_height": int(config.screen_height),
        "renderer": str((getattr(draw, "info", None) or {}).get("renderer", "unknown")),
        "offscreen_surface": callable(getattr(draw, "render_to_texture", None)),
        "displayable_arguments_module": _displayable_arguments_module(),
        "when_layer": hasattr(namespace, "When"),
        "nested_conditions": callable(
            getattr(condition_group, "branch_displayable", None)
        ),
    }


def _build_manifest():
    runtime_hashes = {}
    if _SOURCE_BINDINGS:
        runtime_hashes["source_bindings"] = _canonical_hash(_SOURCE_BINDINGS)
    determinism = dict(_REQUEST.get("determinism") or {})
    determinism["context_id"] = _DETERMINISM_CONTEXT
    determinism["strict_proofs"] = _STRICT_PROOFS
    determinism["renderer_policy"] = _RENDERER_POLICY
    determinism["validation_mode"] = _VALIDATION_MODE
    guards = _guard_summary()
    guards["validation_mode"] = _VALIDATION_MODE
    guards["renderer_mode"] = _RENDERER_MODE
    current_stacks = sorted(
        set(
            str(proof.get("stack_hash", ""))
            for proof in _PROOFS
            if proof.get("pixel_hash")
            and dict(proof.get("resolved_stack") or {}).get(
                "condition_switch_resolved"
            )
        )
    )
    if _validation_receipt_is_current():
        receipt = dict(_VALIDATION_RECEIPT)
        receipt["accepted"] = True
        receipt["validation_mode"] = "validate"
        receipt["probe_inputs_fingerprint"] = _VALIDATION_FINGERPRINT
    else:
        receipt = {
            "accepted": False,
            "validation_mode": _VALIDATION_MODE,
            "probe_inputs_fingerprint": _VALIDATION_FINGERPRINT,
            "validated_stack_hashes": current_stacks,
            "proof_backed_host_matches": 0,
            "mismatches": 0,
            "outcomes": dict(_VALIDATION_OUTCOMES),
        }
    guards["condition_switch_validation"] = receipt
    return {
        "probe_inputs": dict(_PROBE_INPUTS),
        "runtime": {
            "version": str(getattr(renpy, "version", "unknown")),
            "executable": str(
                getattr(renpy.config, "renpy_base", "bundled-runtime")
                or "bundled-runtime"
            ),
            "runtime_hashes": runtime_hashes,
            "capabilities": _capabilities(),
        },
        "game": {
            "root": str(
                _REQUEST.get("source_game_root")
                or getattr(renpy.config, "basedir", "")
            ),
            "game_dir": str(
                _REQUEST.get("source_game_dir")
                or getattr(renpy.config, "gamedir", "")
            ),
            "script_hashes": dict(_SOURCE_BINDINGS),
            "asset_hashes": {},
            "active_script_set": list(_ACTIVE_SCRIPTS),
        },
        "determinism": determinism,
        "guards": guards,
        "images": _IMAGES,
        "screens": _SCREENS,
        "characters": _CHARACTERS,
        "character_aliases": _CHARACTER_ALIASES,
        "speaker_observations": _SPEAKER_OBSERVATIONS,
        "usages": _USAGES,
        "candidates": _PROOF_CANDIDATES,
        "proofs": _PROOFS,
        "recipes": [],
        "rewrites": [],
        "diagnostics": sorted(set(_DIAGNOSTICS)),
        "stats": _stats(),
    }


def _write_manifest(payload, output_path):
    temporary = output_path + ".tmp"
    with io.open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(
            json.dumps(
                payload,
                sort_keys=True,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            )
            + "\n"
        )
    _atomic_replace(temporary, output_path)


def _finish():
    global _IMAGES
    global _SCREENS
    global _TIMER
    output_path = os.environ.get("RENPY_COMPOSE_PROBE_OUTPUT")
    if not output_path:
        return
    _TIMER = _StageTimer()
    _write_progress(10, detail="probe:finish")
    try:
        try:
            _apply_store_defaults(_REQUEST.get("store_defaults") or {})
            _TIMER.lap("store_defaults")
            _write_progress(12, detail="probe:store_defaults")
            _harvest_characters()
            _TIMER.lap("harvest_characters")
            _IMAGES = _extract_images()
            _TIMER.lap("extract_images")
            _write_progress(15, detail="probe:images")
            _SCREENS = _extract_screens()
            _TIMER.lap("extract_screens")
            _write_progress(18, detail="graph_extraction:complete")
        except Exception as exc:
            _failure("graph_extraction_failed", exc)
        _construct_interface()
        _TIMER.lap("renderer_prepared")
        _write_progress(19, detail="renderer:prepared")
        _generate_all_proofs()
        _TIMER.lap("generate_proofs")
        _simulate_usages()
        _TIMER.lap("simulate_usages")
        _script_play_audit()
        _TIMER.lap("script_play_audit")
        payload = _build_manifest()
        _TIMER.lap("build_manifest")
        _write_manifest(payload, output_path)
        _TIMER.lap("write_manifest")
    except Exception as exc:
        _failure("probe_failure", exc)
        try:
            _write_manifest(_build_manifest(), output_path)
        except Exception as second_exc:
            print("compose probe failed to write manifest: %s" % type(second_exc).__name__)
    finally:
        try:
            renpy.quit(status=0)
        except Exception:
            raise SystemExit(0)


def _force_software_renderer():
    """Pin the runtime to its software renderer before the display starts.

    The GPU renderers blend in floating point, so the same composite can
    differ by a rounding step depending on the machine that rendered it.
    The software renderer blends with the runtime's own integer arithmetic,
    which makes the proof reproducible and lets the host reproduce it
    exactly.

    ``renpy.config.gl2`` has to be cleared as well.  ``Interface.
    get_draw_constructors`` rewrites any renderer that is not a gl2 variant
    back to ``auto`` while ``config.gl2`` is true, and ``auto`` always
    prefers the GPU renderer.
    """

    os.environ["RENPY_RENDERER"] = "sw"
    try:
        renpy.config.gl2 = False
    except Exception as exc:
        _failure("renderer_pin_failed", exc)
    try:
        renpy.session["renderer"] = "sw"
    except Exception as exc:
        _failure("renderer_pin_failed", exc)
    try:
        renpy.game.preferences.renderer = "sw"
    except Exception:
        pass


def main():
    global _REQUEST
    global _ACTIVE_SCRIPTS
    global _SOURCE_BINDINGS
    global _DETERMINISM_CONTEXT
    global _STRICT_PROOFS
    global _RENDERER_POLICY
    global _VALIDATION_MODE
    global _VALIDATION_RECEIPT
    global _VALIDATION_FINGERPRINT
    global _PROBE_INPUTS
    global _MAX_USAGES
    global _MAX_CANDIDATES
    global _SCOPE
    global _CHARACTER_MAP
    global _HARVEST_AST_USAGES
    global _SCRIPT_PLAY_AUDIT
    global _SCRIPT_PLAY_AUDIT_MAX_STATEMENTS
    global _PROOF_PNG_DIR
    global _PROOF_DIR
    global _PROGRESS_PATH
    global _PROGRESS_LAST
    global _PROGRESS_LAST_DETAIL
    _PROGRESS_PATH = os.environ.get("RENPY_COMPOSE_PROGRESS_PATH") or ""
    _PROGRESS_LAST = -1
    _PROGRESS_LAST_DETAIL = ""
    input_path = os.environ.get("RENPY_COMPOSE_PROBE_INPUT")
    output_path = os.environ.get("RENPY_COMPOSE_PROBE_OUTPUT")
    if not input_path or not output_path:
        return
    with io.open(input_path, "r", encoding="utf-8") as handle:
        _REQUEST = json.load(handle)
    _ACTIVE_SCRIPTS = tuple(
        str(item) for item in _REQUEST.get("active_script_set", ())
    )
    _SOURCE_BINDINGS = dict(_REQUEST.get("source_bindings") or {})
    _DETERMINISM_CONTEXT = str(_REQUEST.get("determinism_context", ""))
    _STRICT_PROOFS = bool(_REQUEST.get("strict_proofs", True))
    _RENDERER_POLICY = str(_REQUEST.get("renderer_policy", "capability"))
    requested_mode = str(_REQUEST.get("validation_mode", "validate"))
    _VALIDATION_MODE = requested_mode if requested_mode in ("validate", "optimized") else "validate"
    supplied_receipt = _REQUEST.get("validation_receipt") or {}
    _VALIDATION_RECEIPT = (
        dict(supplied_receipt) if isinstance(supplied_receipt, dict) else {}
    )
    _VALIDATION_FINGERPRINT = str(_REQUEST.get("validation_fingerprint") or "")
    supplied_probe_inputs = _REQUEST.get("probe_inputs") or {}
    _PROBE_INPUTS = (
        dict(supplied_probe_inputs) if isinstance(supplied_probe_inputs, dict) else {}
    )
    _reset_validation_outcomes()
    _MAX_USAGES = int(_REQUEST.get("max_usages", MAX_USAGES))
    _MAX_CANDIDATES = int(_REQUEST.get("max_candidates", MAX_CANDIDATES))
    _SCOPE = dict(_REQUEST.get("scope") or {})
    curated = _REQUEST.get("character_map") or {}
    _CHARACTER_MAP = dict(curated) if isinstance(curated, dict) else {}
    _HARVEST_AST_USAGES = bool(_REQUEST.get("harvest_ast_usages", True))
    _SCRIPT_PLAY_AUDIT = bool(_REQUEST.get("script_play_audit", False))
    try:
        _SCRIPT_PLAY_AUDIT_MAX_STATEMENTS = max(
            0,
            int(
                _REQUEST.get(
                    "script_play_audit_max_statements",
                    MAX_SCRIPT_PLAY_AUDIT_STATEMENTS,
                )
            ),
        )
    except (TypeError, ValueError):
        _SCRIPT_PLAY_AUDIT_MAX_STATEMENTS = MAX_SCRIPT_PLAY_AUDIT_STATEMENTS
    _PROOF_PNG_DIR = str(_REQUEST.get("proof_png_dir") or "")
    _PROOF_DIR = str(_REQUEST.get("proof_dir") or "")
    _force_software_renderer()
    _write_progress(8, detail="probe:init")
    _install_hooks()
    renpy.game.post_init.append(_finish)


main()
