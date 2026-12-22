"""Composite renderer using pyvips (default) with Pillow fallback."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .models import ComponentRef, ImageDef

try:
    import pyvips  # type: ignore
    HAS_PYVIPS = True
except Exception:  # noqa: BLE001
    pyvips = None  # type: ignore
    HAS_PYVIPS = False

try:
    from PIL import Image
except Exception:  # noqa: BLE001
    Image = None  # type: ignore

# Bump whenever compositing/encoding SEMANTICS change (anchor math, blend
# order, encoder settings...). The render cache key includes this, so a
# renderer change can never serve stale cached pixels without a version
# bump — the manual cache-version constant alone did not cover renderer.py
# itself.
RENDERER_LOGIC_VERSION = 1


def encode_backend() -> str:
    """Which encoder produces output bytes ('vips' or 'pillow').

    The two encoders differ (quality mapping, alpha handling), so the
    encoder identity is part of the render-cache key: a cache entry written
    on a pyvips-less machine must not be linked as the output of a pyvips
    state.
    """
    return "vips" if HAS_PYVIPS else "pillow"


@dataclass
class RenderResult:
    output_path: Path | None
    status: str
    error: str | None = None
    rendered_components: list[str] | None = None
    timing: dict[str, float] | None = None
    # Content dedupe: when set, this state's pixels are byte-identical to the
    # referenced state's output (same placement fingerprint) and no separate
    # file was written.
    duplicate_of: str | None = None
    # Components present in the plan but not renderable (Solid/Text/Frame or
    # an unresolvable image reference). Reported so nothing is dropped
    # silently.
    skipped_components: list[str] | None = None
    # Game-space origin of the output canvas. Negative values mean the
    # renderer shifted the stack into non-negative space to avoid clipping.
    origin_x: int = 0
    origin_y: int = 0


# WebP output profile (P1.2): fast defaults, tunable via CLI
# (--quality / --effort). libvips 8.12+ supports effort/alpha_q/
# reduction_effort/smart_subsample; unknown kwargs fall back below.
# Read from the environment on every call rather than stored in module
# state: pool workers re-import this module on spawn, so a value set only on
# the parent's module object never reached the pool and --quality was
# silently ignored.


def webp_profile() -> tuple[int, int]:
    """(quality, effort) for WebP output; environment-overridable."""
    return (
        int(os.environ.get("RENPY_EXPORT_WEBP_QUALITY", "75")),
        int(os.environ.get("RENPY_EXPORT_WEBP_EFFORT", "0")),
    )


def _write_webp(canvas, out_path: Path, quality: int, effort: int) -> None:
    """Write a WebP with the fast profile; fall back if a kwarg is
    unsupported by the installed libvips.

    ``smart_subsample`` is deliberately OFF: it is libwebp's sharp-YUV
    chroma resampler and it triples the encode time (65 ms -> 21 ms on a
    reference 848x1200 composite) for no visible gain at Q75 — the corpus
    is game art with flat colour regions, exactly where default 4:2:0
    subsampling is fine. ``reduction_effort=0`` is free (measured within
    noise) and keeps the shipped fast profile."""
    try:
        canvas.write_to_file(
            str(out_path),
            Q=quality,
            effort=effort,
            lossless=False,
            smart_subsample=False,
            alpha_q=80,
            reduction_effort=0,
            strip=True,
        )
    except Exception:  # noqa: BLE001 — older libvips: retry minimal
        canvas.write_to_file(str(out_path), Q=quality, lossless=False, strip=True)


def _is_image_file(source: str) -> bool:
    return source.lower().endswith((".png", ".webp", ".jpg", ".jpeg", ".avif"))


def build_file_index(game_folder: Path) -> dict[str, list[Path]]:
    index: dict[str, list[Path]] = {}

    def visit(folder: Path, relative_folder: str) -> None:
        with os.scandir(folder) as entries:
            for entry in entries:
                relative = (
                    f"{relative_folder}/{entry.name}"
                    if relative_folder
                    else entry.name
                )
                if entry.is_dir(follow_symlinks=False):
                    visit(Path(entry.path), relative)
                    continue
                if not entry.is_file(follow_symlinks=True):
                    continue
                if os.path.splitext(entry.name)[1].lower() not in {
                    ".png",
                    ".webp",
                    ".jpg",
                    ".jpeg",
                    ".avif",
                }:
                    continue
                index.setdefault(relative.lower(), []).append(Path(entry.path))

    visit(game_folder, "")
    return index


@lru_cache(maxsize=8)
def cached_file_index(game_folder: Path) -> dict[str, list[Path]]:
    """Memoized file index per game folder (repo-standard lru_cache pattern)."""
    return build_file_index(game_folder)


@lru_cache(maxsize=8)
def cached_suffix_file_index(game_folder: Path) -> dict[str, list[Path]]:
    """Map every path-boundary suffix to the same candidates as a full scan."""
    suffix_index: dict[str, list[Path]] = {}
    for rel, paths in cached_file_index(game_folder).items():
        parts = rel.split("/")
        for start in range(len(parts)):
            suffix = "/".join(parts[start:])
            suffix_index.setdefault(suffix, []).extend(paths)
    return suffix_index


def resolve_component_path(
    source: str,
    game_folder: Path,
    file_index: dict[str, list[Path]] | None = None,
) -> Path | None:
    """Resolve a component source to a file, memoized per (game folder, source).

    Memoization matters at corpus scale: archive-backed sources
    (`chars/...` living under `archive/chars/...`) miss the exact index and
    fall into a suffix scan of every index entry, so the pre-render task
    build spent ~99% of its wall clock re-resolving the same ~3k paths tens
    of thousands of times (~72k calls → 420-600 s single-threaded). The
    result depends only on the game folder's content, which is stable for
    the lifetime of a run, so caching by (folder, source) is exact; the
    index itself comes from the per-folder lru_cache above.

    A caller-supplied ``file_index`` (the static path and tests may pass a
    custom one) bypasses the memo: it is not guaranteed to be the folder's
    own index, so its verdicts must not be cached under that key.
    """
    if not source:
        return None
    if file_index is not None:
        return _resolve_component_path(source, game_folder, file_index)
    return _resolve_component_path_memoized(source, str(game_folder))


@lru_cache(maxsize=65536)
def _resolve_component_path_memoized(source: str, game_folder: str) -> Path | None:
    return _resolve_component_path(source, Path(game_folder), None)


def _resolve_component_path(
    source: str,
    game_folder: Path,
    file_index: dict[str, list[Path]] | None,
) -> Path | None:
    if not source:
        return None
    raw = Path(source)
    if raw.is_absolute() and raw.is_file():
        return raw

    # The game's own scripts contain double slashes
    # ("bgs/mess/broken//bgMessMorning.jpg") — os.path/Path tolerate them,
    # but the index/suffix matchers below are exact-string, so collapse
    # them first or the main layer resolves to None and is silently
    # dropped from the composite.
    norm = re.sub(r"/+", "/", source.replace("\\", "/").lstrip("./"))
    norm_l = norm.lower()
    direct = (game_folder / norm).resolve()
    if direct.is_file():
        return direct

    if not _is_image_file(source):
        return None

    suffix_index: dict[str, list[Path]] | None = None
    if file_index is None:
        file_index = cached_file_index(game_folder)
        suffix_index = cached_suffix_file_index(game_folder)

    exact = file_index.get(norm_l, [])
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        # P0.9: ambiguous matches previously returned None (silent missing
        # component). Pick deterministically instead: shortest relative path,
        # lexicographic tie-break.
        return min(exact, key=lambda p: (len(p.as_posix()), p.as_posix()))

    if suffix_index is not None:
        suffix_matches = suffix_index.get(norm_l, [])
    else:
        suffix_matches = []
        for rel, paths in file_index.items():
            if rel == norm_l or rel.endswith("/" + norm_l):
                suffix_matches.extend(paths)
    uniq = sorted({p.resolve() for p in suffix_matches})
    if len(uniq) == 1:
        return uniq[0]
    if len(uniq) > 1:
        return min(uniq, key=lambda p: (len(p.as_posix()), p.as_posix()))
    return None


def _pos_from_component(comp: ComponentRef) -> tuple[int, int]:
    if comp.x or comp.y:
        return (int(comp.x), int(comp.y))
    t = comp.transform or ""
    if t.startswith("pos:"):
        try:
            xy = t.split(":", 1)[1]
            x, y = xy.split(",", 1)
            return int(float(x)), int(float(y))
        except (ValueError, TypeError):
            return (0, 0)
    return (0, 0)


def _apply_anchor(x: int, y: int, img_width: int, img_height: int, xanchor: Any, yanchor: Any) -> tuple[int, int]:
    """Engine place() tail: subtract the anchor, scaled by the child size.

    float anchor = fraction of the (cropped/flipped/zoomed) image; int = px."""
    if xanchor is not None:
        try:
            ax = float(xanchor)
            x -= round(ax * img_width) if isinstance(xanchor, float) else int(xanchor)
        except (TypeError, ValueError):
            pass
    if yanchor is not None:
        try:
            ay = float(yanchor)
            y -= round(ay * img_height) if isinstance(yanchor, float) else int(yanchor)
        except (TypeError, ValueError):
            pass
    return x, y


def _ensure_rgba_vips(img):
    if img.interpretation == pyvips.Interpretation.GREY16 or img.format == "ushort":
        img = (img / 256).cast("uchar")
    if img.bands == 1:
        img = img.bandjoin([img, img])
    if img.bands == 2:
        # grey + alpha
        g = img.extract_band(0)
        a = img.extract_band(1)
        img = g.bandjoin([g, g, a])
    if img.bands == 3:
        alpha = img.new_from_image(255).extract_band(0)
        img = img.bandjoin(alpha)
    if img.bands > 4:
        img = img.extract_band(0, n=4)
    while img.bands < 4:
        img = img.bandjoin(img.new_from_image(255).extract_band(0))
    img = img.cast("uchar")
    img = img.copy(interpretation=pyvips.Interpretation.SRGB if hasattr(pyvips.Interpretation,'SRGB') else 'srgb')
    return img


def _render_vips(layers: list[tuple[Path, tuple[int, int], float | None, float | None]], out_path: Path) -> RenderResult:
    """Composite the layers onto a content bounding box.

    SIZING CONTRACT: the canvas spans (0, 0) of GAME SPACE to the union of
    the placed layers — not the game resolution. Component x/y are
    game-space coordinates, so pasting the output at (0, 0) reproduces the
    engine's placement; measured on this shard, no component carries a
    negative x/y, so the origin never shifts. Downstream consumers that
    need the frame size can read the state's component extents from the
    manifest. The parity gate (engine render vs composite, alpha_rms 1.00)
    validates the sizing end to end.
    """
    assert pyvips is not None
    imgs = []
    for p, (x, y), xa, ya in layers:
        im = pyvips.Image.new_from_file(str(p), access="sequential")
        im = _ensure_rgba_vips(im)
        x, y = _apply_anchor(x, y, im.width, im.height, xa, ya)
        imgs.append((im, x, y, p))
    ox = min([0] + [x for _im, x, _y, _p in imgs])
    oy = min([0] + [y for _im, _x, y, _p in imgs])
    if ox or oy:
        imgs = [(im, x - ox, y - oy, p) for im, x, y, p in imgs]
    w = max(x + im.width for im, x, y, _ in imgs)
    h = max(y + im.height for im, x, y, _ in imgs)
    canvas = pyvips.Image.black(w, h, bands=4).cast("uchar")
    canvas = (canvas + [0, 0, 0, 0]).cast("uchar")
    canvas = canvas.copy(interpretation=pyvips.Interpretation.SRGB if hasattr(pyvips.Interpretation,'SRGB') else 'srgb')
    for im, x, y, _ in imgs:
        canvas = canvas.composite2(im, "over", x=x, y=y)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".webp":
        _write_webp(canvas, out_path, *webp_profile())
    else:
        canvas.write_to_file(str(out_path), compression=6, strip=True)
    return RenderResult(
        output_path=out_path,
        status="rendered",
        rendered_components=[str(p) for _, _, _, p in imgs],
        origin_x=ox,
        origin_y=oy,
    )


def _render_pillow(layers: list[tuple[Path, tuple[int, int], float | None, float | None]], out_path: Path) -> RenderResult:
    if Image is None:
        return RenderResult(output_path=None, status="error", error="Pillow not available")
    opened = []
    for p, (x, y), xa, ya in layers:
        im = Image.open(p).convert("RGBA")
        x, y = _apply_anchor(x, y, im.width, im.height, xa, ya)
        opened.append((im, x, y, p))
    ox = min([0] + [x for _im, x, _y, _p in opened])
    oy = min([0] + [y for _im, _x, y, _p in opened])
    if ox or oy:
        opened = [(im, x - ox, y - oy, p) for im, x, y, p in opened]
    w = max(x + im.width for im, x, y, _ in opened)
    h = max(y + im.height for im, x, y, _ in opened)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for im, x, y, _ in opened:
        canvas.alpha_composite(im, (x, y))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".webp":
        # Follow the active WebP profile (Q75/effort-0 by default) instead of
        # the old hardcoded Q90/method-6: method-6 is the SLOWEST effort, and
        # the mismatch made Pillow renders diverge from the documented
        # output profile (the cache key now records the encoder identity).
        # Pillow's `method` and libvips' `effort` share the scale
        # (0 = fastest ... 6 = slowest/best).
        quality, effort = webp_profile()
        canvas.save(
            out_path,
            format="WEBP",
            quality=int(quality),
            method=max(0, min(6, int(effort))),
        )
    else:
        canvas.save(out_path)
    return RenderResult(
        output_path=out_path,
        status="rendered",
        rendered_components=[str(p) for _, _, _, p in opened],
        origin_x=ox,
        origin_y=oy,
    )


def render_file_stack(
    components: Iterable[ComponentRef],
    game_folder: Path,
    out_path: Path,
) -> RenderResult:
    ordered = sorted(components, key=lambda c: getattr(c, "zorder", 0))
    layers: list[tuple[Path, tuple[int, int], float | None, float | None]] = []
    missing: list[str] = []
    unrenderable_transforms: list[str] = []
    for comp in ordered:
        if comp.kind not in ("file", "image") or not _is_image_file(comp.source):
            continue
        if getattr(comp, "transform", None):
            # A residual transform the renderer cannot apply (the hook
            # flattens position effects into x/y/anchors; rotate/blur/custom
            # ATL do not survive). Drawing the layer without it would
            # fabricate pixels — fail the state instead of guessing.
            unrenderable_transforms.append(f"{comp.transform}:{comp.source}")
            continue
        pth = resolve_component_path(comp.source, game_folder)
        if pth is not None:
            layers.append((pth, _pos_from_component(comp), comp.xanchor, comp.yanchor))
        else:
            missing.append(comp.source)
    if unrenderable_transforms:
        return RenderResult(
            output_path=None,
            status="error",
            error=(
                "component carries a residual transform the renderer cannot "
                "apply: " + ", ".join(unrenderable_transforms[:8])
            ),
        )
    if missing:
        return RenderResult(
            output_path=None,
            status="error",
            error="missing components: " + ", ".join(missing[:8]),
        )
    if not layers:
        return RenderResult(
            output_path=None,
            status="skipped",
            error="no renderable file components",
        )
    try:
        if HAS_PYVIPS:
            rr = _render_vips(layers, out_path)
        else:
            rr = _render_pillow(layers, out_path)
        return rr
    except Exception as exc:  # noqa: BLE001
        return RenderResult(output_path=None, status="error", error=str(exc))



def render_image_def(
    idef: ImageDef, game_folder: Path, output_dir: Path
) -> RenderResult:
    ext = getattr(idef, "_output_ext", "webp")
    # Playthrough captures can name a dynamic tag after the raw expression
    # (`show image "bgs/intro/introFrame.png"` -> tag `"bgs/intro/…"` WITH
    # quotes); the quotes make an illegal filename and libvips fails to
    # open the output. Strip them before path-ifying.
    safe_name = idef.name.replace('"', "").replace("/", "__").replace(" ", "_")
    comps = [c for c in (idef.components or []) if c.kind in ("file", "image")]

    if idef.kind in ("simple", "atl", "composite", "conditionswitch", "layeredimage"):
        out = output_dir / f"{safe_name}.{ext}"
        return render_file_stack(comps, game_folder, out)

    if idef.kind in ("dynamicdisplayable", "side", "unknown"):
        return RenderResult(output_path=None, status="skipped", error=f"static renderer does not render kind={idef.kind}")

    return RenderResult(output_path=None, status="skipped", error="unsupported kind")


# --------------------------------------------------------------------------- #
# Memory-resident per-sprite rendering (parallel-friendly).
#
# Measured on the sample game: driving pyvips from many Python threads over
# raw .png paths is slower than sequential — libvips's operation cache takes
# a global lock per op, and every state re-decodes the same layer files.
# The fix (per design review): decode each unique layer ONCE per sprite into
# RAM (new_from_file + copy_memory), composite all of the sprite's states
# from memory, disable the operation cache (cache_set_max(0)), and pin
# VIPS_CONCURRENCY=1 so parallelism comes from worker PROCESSES, not libvips
# threads.
# --------------------------------------------------------------------------- #


def _configure_worker() -> None:
    """Pool initializer: single-threaded libvips, no operation cache."""
    if HAS_PYVIPS:
        pyvips.cache_set_max(0)
        pyvips.concurrency_set(1)


def _prep_placement(
    decoded: dict[str, Any],
    key: str,
    placement: dict[str, Any],
    cache: dict[tuple, Any] | None = None,
    decode_fn: Any = None,
) -> Any:
    """Apply per-component crop/flip/zoom/alpha to a pre-decoded buffer.

    P1.4: results are cached per (layer, transform) within a chunk — sprites
    with many states reuse the same prepped layers most of the time.
    """
    # The cache key must name every input the prep reads, with the SAME
    # equivalence classes the prep applies:
    # - zoom_y changes the vertical scale, so it belongs in the key (an
    #   omission collapsed a uniform zoom with a yzoom);
    # - alpha is grouped by its effect, not its raw value: None (no alpha
    #   property) and 1.0 both leave the buffer opaque, while 0.0 makes it
    #   fully transparent — mapping None to 0.0 reused an INVISIBLE buffer
    #   for an opaque placement.
    _zoom = placement.get("zoom")
    _zoom_y = placement.get("zoom_y")
    _alpha = placement.get("alpha")
    zoom_key = float(_zoom) if _zoom is not None else 1.0
    zoom_y_key = float(_zoom_y) if _zoom_y is not None else zoom_key
    cache_key = (
        key,
        placement.get("crop"),
        bool(placement.get("flip_x")),
        bool(placement.get("flip_y")),
        zoom_key,
        zoom_y_key,
        float(_alpha) if _alpha is not None and float(_alpha) < 1.0 else None,
    )
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    if decode_fn is not None:
        img = decode_fn(key)
    else:
        img = decoded[key]
    crop = placement.get("crop")
    if crop:
        cx, cy, cw, ch = (int(v) for v in crop)
        if cw > 0 and ch > 0:
            img = img.extract_area(cx, cy, cw, ch)
    if placement.get("flip_x"):
        img = img.flip("horizontal")
    if placement.get("flip_y"):
        img = img.flip("vertical")
    zoom = placement.get("zoom")
    zoom_y = placement.get("zoom_y")
    if zoom is not None or zoom_y is not None:
        # `zoom 2` scales both axes, `yzoom 2` scales height only. libvips
        # resize takes separate horizontal/vertical scales. zoom 0 is
        # invisible, not a request to retain the original size.
        zx = float(zoom) if zoom is not None else 1.0
        zy = float(zoom_y) if zoom_y is not None else zx
        if zx == 0.0 or zy == 0.0:
            img = pyvips.Image.black(1, 1, bands=4).cast("uchar")
            if cache is not None:
                cache[cache_key] = img
            return img
        try:
            img = img.resize(zx, vscale=zy)
        except TypeError:
            # Older libvips without vscale: uniform.
            img = img.resize(zx)
    alpha = placement.get("alpha")
    if alpha is not None and float(alpha) < 1.0:
        a = float(alpha)
        # A 3-band (RGB JPEG/PNG) layer cannot be multiplied by a 4-element
        # vector — libvips raises "unable to call linear". Promote first.
        img = _ensure_rgba_vips(img)
        img = (img * [1.0, 1.0, 1.0, a]).cast("uchar")
    if cache is not None:
        cache[cache_key] = img
    return img


def _composite_memory(
    decoded: dict[str, Any],
    placements: list[dict[str, Any]],
    out_path: Path,
    prep_cache: dict[tuple, Any] | None = None,
    decode_fn: Any = None,
) -> RenderResult:
    """Composite placement dicts (key/x/y + transforms) from decoded buffers."""
    # P0.4: stack order is zorder (stable — the hook emits components in
    # definition order within a layer index). The old y-sort silently
    # reordered overlapping pieces once y offsets appear.
    ordered = sorted(placements, key=lambda p: p["zorder"])
    if not ordered:
        return RenderResult(output_path=None, status="skipped", error="no renderable placements")
    try:
        prepped: list[tuple[Any, int, int, str]] = []
        for p in ordered:
            img = _prep_placement(decoded, p["key"], p, prep_cache, decode_fn)
            x, y = _apply_anchor(
                int(p["x"]),
                int(p["y"]),
                img.width,
                img.height,
                p.get("xanchor"),
                p.get("yanchor"),
            )
            prepped.append((img, x, y, p["key"]))
        # The canvas is the content bounding box. A placement with a negative
        # x/y (an anchored part shifted off the origin) would be CLIPPED by
        # composite2, so shift the whole stack into non-negative space.
        ox = min([0] + [x for _img, x, _y, _k in prepped])
        oy = min([0] + [y for _img, _x, y, _k in prepped])
        if ox or oy:
            prepped = [(img, x - ox, y - oy, k) for img, x, y, k in prepped]
        w = max(x + img.width for img, x, y, _ in prepped)
        h = max(y + img.height for img, x, y, _ in prepped)
        canvas = pyvips.Image.black(w, h, bands=4).cast("uchar")
        canvas = canvas.copy(
            interpretation=pyvips.Interpretation.SRGB
            if hasattr(pyvips.Interpretation, "SRGB")
            else "srgb"
        )
        for img, x, y, _ in prepped:
            canvas = canvas.composite2(img, "over", x=x, y=y)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() == ".webp":
            _write_webp(canvas, out_path, *webp_profile())
        else:
            canvas.write_to_file(str(out_path), compression=6, strip=True)
        return RenderResult(
            output_path=out_path,
            status="rendered",
            rendered_components=[key for _img, _x, _y, key in prepped],
            origin_x=ox,
            origin_y=oy,
        )
    except Exception as exc:  # noqa: BLE001
        return RenderResult(output_path=None, status="error", error=str(exc))


def render_sprite_task(
    task: dict[str, Any], start: int = 0, end: int | None = None
) -> list[dict[str, Any]]:
    """Render a RANGE of one sprite's states (P1.3 chunking).

    ``task`` shape (plain dicts/lists — picklable for ProcessPoolExecutor):
    - ``layers``: ``[str, ...]`` unique layer file paths for the sprite.
    - ``states``: ``[(out_path, [(layer_index, zorder, x, y), ...]), ...]``
      with layer order already back-to-front and placements deduplicated.
    - ``missing``: ``[(state_index, source), ...]`` dangling component refs to
      surface in the result.

    ``start``/``end`` select a slice of ``states`` (absolute indices) so a
    large sprite can be split across the pool: the bench showed decode is
    only ~2s per sprite while compositing+encode is ~0.7s per state, so
    chunking a 390-state sprite removes a 270s single-worker critical path.
    Layers decode lazily on first reference (per chunk) and prepped
    (cropped/flipped/zoomed/alpha) buffers are cached per chunk (P1.4).

    Returns one result dict per rendered state with its ABSOLUTE index:
    ``{"index", "output_path", "status", "error", "rendered_components",
    "timing"}``.
    """
    all_states = task["states"]
    if end is None:
        end = len(all_states)
    lo, hi = max(0, int(start)), min(len(all_states), int(end))
    if not HAS_PYVIPS:
        return [
            {
                "index": i,
                "output_path": None,
                "status": "error",
                "error": "pyvips unavailable for memory rendering",
                "rendered_components": [],
                "timing": {},
            }
            for i in range(lo, hi)
        ]
    _configure_worker()
    decoded: dict[str, Any] = {}
    decode_s = 0.0

    def _get(key: str) -> Any:
        nonlocal decode_s
        img = decoded.get(key)
        if img is None:
            t_dec0 = time.monotonic()
            # sequential + copy_memory: the file is read exactly once and
            # fully into RAM; "random" pays random-access overhead for no
            # benefit on a one-shot copy.
            img = pyvips.Image.new_from_file(key, access="sequential").copy_memory()
            decode_s += time.monotonic() - t_dec0
            decoded[key] = img
        return img

    missing_by_state: dict[int, list[str]] = {}
    for idx, source in task.get("missing", []):
        missing_by_state.setdefault(idx, []).append(source)

    prep_cache: dict[tuple, Any] = {}

    results: list[dict[str, Any]] = []
    for idx in range(lo, hi):
        state = all_states[idx]
        out_path = Path(state[0])
        missing = missing_by_state.get(idx, [])
        if missing:
            results.append(
                {
                    "index": idx,
                    "output_path": None,
                    "status": "error",
                    "error": "missing components: " + ", ".join(missing[:8]),
                    "rendered_components": [],
                    "timing": {"decode_s": round(decode_s, 4), "state_s": 0.0},
                }
            )
            continue
        placements = []
        for (
            li,
            zorder,
            x,
            y,
            fx,
            fy,
            alpha,
            zoom,
            crop,
            xanchor,
            yanchor,
            zoom_y,
        ) in state[1]:
            key = task["layers"][li]
            _get(key)  # lazy decode: only layers this chunk references
            placements.append(
                {
                    "key": key,
                    "zorder": int(zorder),
                    "x": x,
                    "y": y,
                    "flip_x": bool(fx),
                    "flip_y": bool(fy),
                    "alpha": alpha,
                    "zoom": zoom,
                    # Tuple, not list: the crop lands in _prep_placement's
                    # cache key, and a list makes that dict key unhashable
                    # (TypeError) for any game using im.Crop.
                    "crop": tuple(crop) if crop else None,
                    "xanchor": xanchor,
                    "yanchor": yanchor,
                    "zoom_y": zoom_y,
                }
            )
        t0 = time.monotonic()
        rr = _composite_memory(
            decoded, placements, out_path, prep_cache=prep_cache, decode_fn=_get
        )
        state_s = time.monotonic() - t0
        results.append(
            {
                "index": idx,
                "output_path": str(rr.output_path) if rr.output_path else None,
                "status": rr.status,
                "error": rr.error,
                "rendered_components": rr.rendered_components or [],
                "origin_x": rr.origin_x,
                "origin_y": rr.origin_y,
                "timing": {
                    "decode_s": round(decode_s, 4),
                    "state_s": round(state_s, 4),
                },
            }
        )
    return results
