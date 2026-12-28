"""Composite generation orchestration.

Two pipelines:

- **static** (``mode="static"``): best-effort script parsing + composition.
- **runtime** (``mode="both"``): Ren'Py-authoritative. Introspects the staged
  runtime (Mode 1), merges the shard into render plans, renders with
  pyvips/WebP, and writes schema-2 manifests with real script usages. Falls
  back to the static pipeline when introspection is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from cli import error, info, kv, loading, progress_bar, rule, success, warning

from . import renderer
from .config import CompositeConfig, load_composite_config
from .consumption import consumption_from_lines, consumption_names
from .gui_filter import GUI_FILTER_MODES, classify_and_filter
from .integrity import (
    INTEGRITY_VALIDATOR_VERSION,
    build_usage_substitution_index,
    is_render_eligible,
    manifest_status,
    summarize_records,
    suppression_reason,
)
from .manifest import (
    build_character_manifest,
    build_composite_manifest,
    build_usage_index,
    write_json,
)
from .merge import (
    RuntimeState,
    build_character_records,
    build_scene_records,
    build_unresolved_review,
    load_shard,
    merge_playthrough_states,
    plan_composites,
)
from .models import ComponentRef, CompositeRecord, ImageDef
from .parser import parse_scripts
from .playthrough import (
    DEFAULT_MAX_INTERACTIONS,
    DEFAULT_PLAYTHROUGH_TIMEOUT_S,
    read_playthrough_shard,
    run_playthrough_targets,
)
from .renderer import (
    RenderResult,
    render_image_def,
    resolve_component_path,
)
from .runtime_export import (
    DEFAULT_TIMEOUT_S,
    reuse_introspection_shard,
    run_introspection,
    stage_introspection_shard,
    stage_runtime_copy,
)
from .runtime_probe import probe_runtime


def _skip_reason(metadata: Mapping[str, Any]) -> str:
    """The honest skip reason for a non-renderable composite.

    Five DIFFERENT decisions used to collapse into one message ("default
    state resolves to no visible layers"): an emptied-by-strip composite, a
    screen whose compiled function raised, a composite whose every state is
    unresolved, a part consumed by its parents, and a composite that really
    has no visible layers under game defaults. The review file collects
    each bucket by its own marker text.
    """
    if metadata.get("unused"):
        return "no execution usage or inclusion by a used composite; render skipped"
    if metadata.get("gui_emptied"):
        return (
            "every component is a gui/ asset: stripped by the "
            "components half of the gui filter "
            f"(mode={metadata.get('gui', {}).get('mode')}, "
            f"{metadata.get('gui_components_stripped', 0)} components)"
        )
    if metadata.get("screen_eval_failed"):
        return (
            "screen evaluation failed under the walked stores: "
            + str(metadata.get("screen_eval_failed"))
        )
    if metadata.get("all_states_unresolved"):
        return (
            "every planned state is unresolved (store values the walk "
            "could not compute) - listed in the unresolved review, never "
            "rendered"
        )
    standalone = metadata.get("standalone") or {}
    if standalone.get("standalone") is False:
        return str(standalone.get("reason") or standalone.get("status"))
    if metadata.get("integrity_suppressed"):
        return "every planned state failed export integrity validation; see state verdicts"
    if metadata.get("part_of"):
        parents = ", ".join(str(p) for p in metadata.get("part_of") or ())
        return (
            f"part of {parents} - the part has no renderable default "
            "state of its own and no parent state renders it"
        )
    return (
        "default state resolves to no visible layers "
        "(all conditions false under game defaults)"
    )


def _prune_unused_composites(
    composites: list[Any], consumed: set[str] | None = None
) -> int:
    """Skip render work outside the execution/dependency closure.

    Runtime discovery and manifest evidence remain intact. Duplicate names are
    retained conservatively, and playthrough-only definitions are roots because
    their live witness is independent execution evidence. ``consumed`` carries
    static display/screen evidence from the script corpus (see
    ``converter.composite.consumption``); those definitions are roots too, so
    composites a script rewrite could consume are never pruned. Works for both
    runtime records (with ``states``) and static records (without).
    """
    consumed = consumed or set()
    by_name: dict[str, list[Any]] = {}
    for rec in composites:
        by_name.setdefault(str(rec.name), []).append(rec)

    needed: set[int] = set()
    queue: list[Any] = []
    for rec in composites:
        witnessed = any(
            state.state.get("coverage") == "playthrough"
            for state in getattr(rec, "states", ()) or ()
        )
        name = str(rec.name)
        unquoted = name.strip().strip('"')
        token = unquoted.split()[0] if unquoted.split() else unquoted
        if (
            rec.usages
            or witnessed
            or name in consumed
            or unquoted in consumed
            or token in consumed
        ):
            needed.add(id(rec))
            queue.append(rec)

    while queue:
        rec = queue.pop()
        references: set[str] = set()
        for key in (
            "uses_images",
            "uses_images_static",
            "nested_images",
            "control_assets",
        ):
            references.update(str(value) for value in rec.metadata.get(key) or ())
        for component in rec.components:
            if isinstance(component, Mapping) and component.get("kind") == "image":
                references.add(str(component.get("source") or ""))
        for state in getattr(rec, "states", ()) or ():
            for component in state.components:
                if component.kind == "image":
                    references.add(str(component.source))
        for reference in references:
            for dependency in by_name.get(reference, []):
                if id(dependency) in needed:
                    continue
                needed.add(id(dependency))
                queue.append(dependency)

    pruned = 0
    for rec in composites:
        if id(rec) in needed or not rec.metadata.get("renderable"):
            continue
        rec.metadata["renderable"] = False
        rec.metadata["unused"] = True
        pruned += 1
    return pruned


def _derive_associations(
    cfg: CompositeConfig, run_id: str, usages: list[dict[str, Any]]
) -> dict[str, Any]:
    """Derive composite↔character links from executed say/show evidence.

    ``usages`` are the shard's ALREADY-PARSED usage records (say sites carry
    the resolved speaker) — the same records ``load_shard`` collected, passed
    here instead of re-reading the full NDJSON shard. Writes
    ``composite_characters`` through the honest confidence cascade
    (verified own-sprite speech, execution-grounded co-occurrence, inferred
    tag convention, reviews for ambiguity), and returns coverage plus
    derivation stats. Association is enrichment: a failure degrades to an
    error marker in the summary instead of failing the run.
    """
    from .associate import association_coverage, derive_character_associations
    from .associate.derive import load_manual_overrides
    from .storage.db import connect

    manual = load_manual_overrides(cfg.game_folder / "association_manual.json")
    conn = connect(cfg.report_dir / "matrix.sqlite")
    try:
        stats = derive_character_associations(
            conn, run_id, usages, manual_overrides=manual
        )
        coverage = association_coverage(conn, run_id)
    except Exception as exc:  # noqa: BLE001 - enrichment must not fail runs
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()
    return {"ok": True, "derived": asdict(stats), **coverage}


def _safe_name_text(name: str) -> str:
    return name.replace('"', "").replace("/", "__").replace(" ", "_")


def _safe_output_name(rec: Any) -> str:
    safe = _safe_name_text(rec.name)
    if len(safe) > 96:
        safe = safe[:80] + "__" + rec.identity
    if rec.metadata.get("definition_ordinal", 0) or rec.metadata.get("filename_disambiguate"):
        safe += "__" + rec.identity
    return safe


def _cache_origin(cache_path: Path) -> tuple[int, int] | None:
    """Read renderer geometry alongside a cached image; bytes alone are not enough."""
    import json

    metadata_path = Path(str(cache_path) + ".json")
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        return int(payload["origin_x"]), int(payload["origin_y"])
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _restore_cached_output(cached: Path, output: Path) -> bool:
    """Hardlink a cache hit, copying across volumes or filesystems as needed.

    An output that ALREADY exists as a hardlink to the cached file (the
    --no-clean replay case: the previous run stored the output through the
    cache) is a successful restore, not a failure — os.link raises
    FileExistsError and copyfile raises SameFileError against the same
    inode, which used to count as a copy-through failure and re-render
    thousands of already-correct outputs.
    """
    import shutil

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        os.link(cached, output)
        return True
    except OSError:
        pass
    try:
        if output.exists() and os.path.samefile(cached, output):
            return True
    except OSError:
        return False
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cached, output)
        return True
    except OSError:
        return False


def _store_cache_origin(cache_path: Path, origin_x: int, origin_y: int) -> None:
    import json

    metadata_path = Path(str(cache_path) + ".json")
    temporary = Path(str(metadata_path) + ".tmp")
    temporary.write_text(
        json.dumps({"origin_x": int(origin_x), "origin_y": int(origin_y)}),
        encoding="utf-8",
    )
    os.replace(temporary, metadata_path)


def _dedupe_output_files(
    records: list[dict[str, Any]],
    output_dir: Path,
) -> int:
    """Keep one output path per byte-identical image and alias every reference."""
    groups: dict[str, list[Path]] = {}
    current_outputs = {
        Path(state["output_path"]).resolve()
        for record in records
        for state in record.get("states") or []
        if state.get("output_path")
        and Path(state["output_path"]).suffix.lower() in {".webp", ".png"}
    }
    size_groups: dict[int, list[Path]] = {}
    for path in sorted(current_outputs):
        if not path.is_file():
            continue
        size_groups.setdefault(path.stat().st_size, []).append(path)
    for paths in size_groups.values():
        if len(paths) < 2:
            continue
        for path in paths:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            groups.setdefault(digest.hexdigest(), []).append(path.resolve())

    remap: dict[str, Path] = {}
    for paths in groups.values():
        if len(paths) < 2:
            continue
        keeper = paths[0]
        for duplicate_path in paths[1:]:
            remap[str(duplicate_path)] = keeper

    state_by_path: dict[str, str] = {}
    for record in records:
        for state in record.get("states") or []:
            output_path = state.get("output_path")
            if output_path:
                state_by_path[str(Path(output_path).resolve())] = (
                    f"{record.get('name')}{state.get('suffix') or ''}"
                )

    for record in records:
        record_path = record.get("output_path")
        if record_path and str(Path(record_path).resolve()) in remap:
            record["output_path"] = str(remap[str(Path(record_path).resolve())])
        for state in record.get("states") or []:
            state_path = state.get("output_path")
            if not state_path:
                continue
            resolved = str(Path(state_path).resolve())
            keeper_path = remap.get(resolved)
            if keeper_path is None:
                continue
            state["output_path"] = str(keeper_path)
            if not state.get("duplicate_of"):
                state["duplicate_of"] = state_by_path.get(str(keeper_path))

    for duplicate in remap:
        try:
            Path(duplicate).unlink()
        except OSError:
            pass
    return len(remap)


# Definition-provenance regexes for the fused corpus scan: where each
# composite is DEFINED (layeredimage/image/screen statements). The runtime
# ships compiled .rpyc only, so provenance comes from the staged sources.
_LAYERED_DEF_RE = re.compile(r"^layeredimage\s+([^:\s]+)\s*:")
_IMAGE_DEF_RE = re.compile(r"^image\s+([^=:\n]+?)\s*(?:=|:)")
_SCREEN_DEF_RE = re.compile(r"^screen\s+([A-Za-z_][A-Za-z0-9_]*)\s*:")


def _load_corpus_scan_cache(cache_path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != 1
        or not isinstance(payload.get("consumption"), list)
        or not isinstance(payload.get("definition_index"), dict)
    ):
        return None
    return payload


def _store_corpus_scan_cache(cache_path: Path, payload: dict[str, Any]) -> None:
    """Persist the fused scan atomically; a failure just costs the next run."""
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = cache_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, sort_keys=True), encoding="utf-8"
        )
        os.replace(temporary, cache_path)
    except OSError:
        pass


class CompositeGenerator:
    def __init__(self, config: CompositeConfig):
        self.config = config
        # Per-run caches (reset by _run_runtime): layer stat identities for
        # render-cache keys, and the fused corpus scan.
        self._layer_stats: dict[str, list[Any]] = {}
        self._corpus_scan_result: tuple[set[str], dict[str, dict[str, Any]]] | None = None

    def _scan_script_corpus(
        self,
    ) -> tuple[set[str], dict[str, dict[str, Any]]]:
        """One-pass consumption + definition scan over the staged scripts.

        Replaces the two separate full-corpus reads per run — the
        consumption scanner (``consumption_names``) and the definition
        provenance index (the old ``_build_definition_index``) — with one
        read pass, memoized under ``composite-cache`` keyed on the
        (path, size, mtime_ns) census of every scanned script. That is the
        same identity scheme as the introspection and render caches, so the
        result refreshes whenever a script changes and ``--cold`` re-scans.

        Definition provenance regexes apply to ``.rpy`` files only (matching
        the old index); consumption statements apply to ``.rpy`` and
        ``*_ren.py`` (matching the old scanner).
        """
        if self._corpus_scan_result is not None:
            return self._corpus_scan_result
        script_paths = self._script_paths()
        census: list[list[Any]] = []
        for path in script_paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            try:
                location = path.resolve().as_posix()
            except OSError:
                location = path.as_posix()
            census.append([location, int(stat.st_size), int(stat.st_mtime_ns)])
        census.sort()
        digest = hashlib.sha256(
            json.dumps(census, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:32]
        cache_root = self.config.output_dir.parent / "composite-cache" / "corpus-scan"
        cache_path = cache_root / f"{digest}.json"
        payload = _load_corpus_scan_cache(cache_path)
        if payload is None:
            game = self.config.game_folder
            consumed: set[str] = set()
            def_index: dict[str, dict[str, Any]] = {}
            for path in script_paths:
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                consumed |= consumption_from_lines(text.splitlines())
                if path.suffix.lower() != ".rpy":
                    continue
                try:
                    relative = path.relative_to(game).as_posix()
                except ValueError:
                    relative = path.as_posix()
                for lineno, line in enumerate(text.splitlines(), start=1):
                    stripped = line.strip()
                    matched = _LAYERED_DEF_RE.match(stripped) or _IMAGE_DEF_RE.match(stripped)
                    if matched is None:
                        matched = _SCREEN_DEF_RE.match(stripped)
                    if not matched:
                        continue
                    name = matched.group(1).strip().strip("\"'")
                    if name and name not in def_index:
                        def_index[name] = {"file": relative, "line": lineno}
            payload = {
                "schema": 1,
                "consumption": sorted(consumed),
                "definition_index": def_index,
            }
            _store_corpus_scan_cache(cache_path, payload)
        result = (
            set(payload["consumption"]),
            dict(payload["definition_index"]),
        )
        self._corpus_scan_result = result
        return result

    @classmethod
    def from_config(cls, config_path: Path | None = None) -> CompositeGenerator:
        return cls(load_composite_config(config_path) if config_path else load_composite_config())

    def _script_paths(self) -> list[Path]:
        # Scan all staged scripts for discovery, but exclude extracted archive dirs
        # (a directory next to a same-named .rpa file).
        game = self.config.game_folder
        archive_dirs = {p.with_suffix("") for p in game.rglob("*.rpa")}
        paths: list[Path] = []
        for p in sorted(game.rglob("*.rpy")):
            if any(ad in p.parents for ad in archive_dirs):
                continue
            paths.append(p)
        for p in sorted(game.rglob("*_ren.py")):
            if any(ad in p.parents for ad in archive_dirs):
                continue
            paths.append(p)
        # Deduplicate, preserve order
        seen = set()
        out = []
        for p in paths:
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            out.append(p)
        return out


    def _resolve_image_refs(self, components, image_by_name, depth=0):
        if depth > 4:
            return list(components)
        out = []
        for c in components:
            src = c.source
            if c.kind in ("file",) and ("/" in src or "." in src):
                out.append(c)
                continue
            target = image_by_name.get(src)
            if target is None and " " not in src:
                target = image_by_name.get(src)
            if target is not None and target.components:
                resolved = self._resolve_image_refs(target.components, image_by_name, depth + 1)
                for rc in resolved:
                    out.append(ComponentRef(
                        source=rc.source,
                        kind=rc.kind,
                        layer=rc.layer or c.layer,
                        group=rc.group or c.group,
                        attribute=rc.attribute or c.attribute,
                        condition=c.condition or rc.condition,
                        transform=rc.transform or c.transform,
                        x=rc.x if (rc.x or rc.y) else c.x,
                        y=rc.y if (rc.x or rc.y) else c.y,
                        zorder=rc.zorder if rc.zorder else c.zorder,
                    ))
                continue
            out.append(c)
        seen: set[tuple] = set()
        ded: list[ComponentRef] = []
        for c in out:
            k = (c.source, c.kind, c.layer, c.group, c.attribute, c.condition, c.transform, c.x, c.y, c.zorder)
            if k in seen:
                continue
            seen.add(k)
            ded.append(c)
        return ded

    def _plan_variants(self, img: ImageDef, components: list[ComponentRef], usages: list[dict[str, Any]]):
        """Return list of (name_suffix, components, state_metadata)."""
        fileish = [c for c in components if c.kind in ("file", "image")]
        if not fileish:
            return [("", components, {"kind": img.kind})]

        if img.kind == "conditionswitch":
            variants: list[tuple[str, list[ComponentRef], dict[str, Any]]] = []
            for i, c in enumerate(fileish):
                cond = c.condition or f"branch_{i}"
                safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in cond).strip("_")[:60] or f"branch_{i}"
                variants.append((f"__{safe}", [c], {"kind": img.kind, "condition": cond, "branch_index": i}))
            return variants or [("", fileish, {"kind": img.kind})]

        if img.kind == "layeredimage":
            base = [c for c in fileish if not c.attribute and not c.condition]
            # include default attribute from each group in base for usability
            default_attrs = (img.metadata or {}).get("default_attributes", {}) if isinstance(getattr(img, "metadata", None), dict) else {}
            group_defaults: dict[str, ComponentRef] = {}
            for c in fileish:
                if c.attribute and c.group:
                    def_attr = default_attrs.get(c.group)
                    a = c.attribute.lower()
                    if (def_attr and c.attribute == def_attr) or ("def" in a or a == "default"):
                        group_defaults.setdefault(c.group, c)
            base_with_defaults = list(base)
            for g, c in group_defaults.items():
                if not any(b.group == g and b.attribute for b in base_with_defaults):
                    base_with_defaults.append(c)
            li_variants: list[tuple[str, list[ComponentRef], dict[str, Any]]] = []
            li_variants.append(("", base_with_defaults, {"kind": img.kind, "variant": "base_default", "default_attributes": default_attrs}))
            # per-attribute variants: base + attribute-specific components
            attr_map: dict[str, list[ComponentRef]] = {}
            for c in fileish:
                if c.attribute:
                    attr_map.setdefault(c.attribute, []).append(c)
            for attr, comps in attr_map.items():
                safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in attr).strip("_")[:60]
                # keep base components not in same group as attr component where possible
                groups = {c.group for c in comps if c.group}
                vcomps = [b for b in base if not (b.group and b.group in groups)]
                vcomps.extend(comps)
                li_variants.append((f"__{safe}", vcomps, {"kind": img.kind, "attribute": attr, "groups": sorted(groups)}))
            # condition-only components as variants
            for i, c in enumerate([c for c in fileish if c.condition and not c.attribute]):
                cond = c.condition or f"cond_{i}"
                safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in cond).strip("_")[:60] or f"cond_{i}"
                vcomps = list(base)
                vcomps.append(c)
                li_variants.append((f"__if_{safe}", vcomps, {"kind": img.kind, "condition": cond}))
            # observed show combos from usages (bounded)
            combos: list[tuple[str, ...]] = []
            for u in usages:
                ctx = str(u.get("context", "")).strip()
                if not ctx:
                    continue
                attrs = tuple(a for a in ctx.split() if a in attr_map)
                if attrs:
                    combos.append(attrs)
            seen_combos: set[tuple[str, ...]] = set()
            for combo in combos:
                if combo in seen_combos:
                    continue
                seen_combos.add(combo)
                combo_groups: set[str] = set()
                vcomps = list(base)
                for a in combo:
                    for c in attr_map.get(a, []):
                        if c.group:
                            combo_groups.add(c.group)
                vcomps = [b for b in vcomps if not (b.group and b.group in combo_groups)]
                for a in combo:
                    vcomps.extend(attr_map.get(a, []))
                suffix = "__" + "__".join("".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in a).strip("_")[:30] for a in combo)[:80]
                li_variants.append((suffix, vcomps, {"kind": img.kind, "attributes": list(combo)}))
                if len(seen_combos) >= 20:
                    break
            # dedupe by (component sources + positions)
            ded: list[tuple[str, list[ComponentRef], dict[str, Any]]] = []
            seen_keys: set[tuple] = set()
            for name, vcomps, state in li_variants:
                key = tuple((c.source, c.x, c.y, c.zorder, c.condition, c.attribute) for c in vcomps)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                ded.append((name, vcomps, state))
            return ded or [("", fileish, {"kind": img.kind})]

        if img.kind in ("composite", "simple", "atl"):
            return [("", fileish, {"kind": img.kind})]

        return [("", fileish, {"kind": img.kind})]

    def _clean_outputs(self) -> None:
        import shutil

        for p in (self.config.output_dir, self.config.report_dir):
            if p.exists():
                shutil.rmtree(p)

    def run(
        self,
        *,
        mode: str = "static",
        runtime_probe: bool = False,
        output_format: str = "webp",
        clean: bool = False,
        introspect_timeout: float = DEFAULT_TIMEOUT_S,
        workers: int = 8,
        playthrough: bool = False,
        playthrough_strict: bool = False,
        max_interactions: int = DEFAULT_MAX_INTERACTIONS,
        playthrough_timeout: float = DEFAULT_PLAYTHROUGH_TIMEOUT_S,
        quality: int = renderer.webp_profile()[0],
        effort: int = renderer.webp_profile()[1],
        enumerate_unobserved: bool = False,
        bench: int = 0,
        allow_static_fallback: bool = False,
        gui_filter: str = "off",
        playthrough_targets: tuple[str, ...] | None = None,
        playthrough_target_stores: Mapping[str, Mapping[str, Any]] | None = None,
        playthrough_shards: tuple[Path, ...] | None = None,
        render_cache_dir: Path | None = None,
        introspection_shard: Path | None = None,
        export_json: bool = False,
    ) -> dict[str, Any]:
        """Generate composites.

        ``mode="both"`` runs the runtime pipeline (introspect → merge →
        playthrough capture → render → manifests). When the runtime worker
        fails the command errors out LOUDLY; the old static pipeline is only
        used when ``allow_static_fallback`` is set (it is less faithful —
        no runtime grounding or provenance — and slow).

        ``workers`` is the size of the render process pool. Rendering is
        per-sprite: each worker decodes the sprite's unique layers once and
        composites all of its states from memory (libvips pinned to one
        thread, operation cache disabled). Measured 11x faster than per-state
        file rendering on the sample game.

        ``playthrough`` opts into the Mode 2 interactive capture (fast-skip
        playthrough with automatic selection). Default off: the init-time
        pipeline (compile + registry + symbolic expansion) already covers the
        used state combinations, and interactive screens with mixed UI/story
        hotspots can stall the capture. A per-screen visit guard aborts a
        stuck screen and salvages partial results when it is enabled.

        ``quality``/``effort`` tune the WebP output profile (P1.2: fast
        defaults are Q75/effort 0).

        Raises:
            ValueError: on an unknown ``gui_filter`` mode — checked BEFORE
                the runtime pipeline starts (the introspection alone is
                minutes; failing afterwards wasted the whole run).

        ``enumerate_unobserved`` opts into P0.8 items 2+4 (per-group
        singletons + pairwise group sweeps tagged
        "unobserved-constructible"). These combinations are NOT produced by
        any execution path, so they are excluded from the default
        script-grounded enumeration.

        ``bench`` renders only the N heaviest sprites with per-stage timing
        (decode/composite+encode per state) instead of a full run.
        """
        # Validate BEFORE any pipeline stage: an unknown mode used to fail
        # only at planning time, after the multi-minute introspection.
        if str(gui_filter or "").strip().lower() not in GUI_FILTER_MODES:
            raise ValueError(
                "gui filter mode must be one of: " + ", ".join(GUI_FILTER_MODES)
            )
        if mode == "both":
            summary = self._run_runtime(
                output_format=output_format,
                clean=clean,
                introspect_timeout=introspect_timeout,
                workers=workers,
                playthrough=playthrough,
                playthrough_strict=playthrough_strict,
                max_interactions=max_interactions,
                playthrough_timeout=playthrough_timeout,
                quality=quality,
                effort=effort,
                enumerate_unobserved=enumerate_unobserved,
                bench=bench,
                gui_filter=gui_filter,
                playthrough_targets=playthrough_targets,
                playthrough_target_stores=playthrough_target_stores,
                playthrough_shards=playthrough_shards,
                render_cache_dir=render_cache_dir,
                introspection_shard=introspection_shard,
                export_json=export_json,
            )
            if summary.get("engine") in ("runtime", "runtime-bench"):
                return summary
            # The static pipeline is the old best-effort parser: less
            # faithful (no runtime grounding, no provenance) and slow. It is
            # OPT-IN so a runtime failure is loud instead of silently
            # producing old-parser output.
            if not allow_static_fallback:
                error(
                    "Runtime pipeline failed; refusing the static fallback "
                    "(pass --allow-static-fallback to permit it)."
                )
                for err in (summary.get("introspection", {}).get("errors") or [])[:3]:
                    error(err)
                return summary
            warning("Runtime introspection failed; falling back to the static pipeline.")
            tail = (summary.get("introspection", {}).get("worker_log_tail") or "")[-800:]
            if tail:
                warning("Worker log tail: " + tail)
            static_summary = self._run_static(
                runtime_probe=runtime_probe,
                output_format=output_format,
                clean=False,
                gui_filter=gui_filter,
            )
            static_summary["runtime_fallback"] = {
                "reason": summary.get("introspection", {}).get("errors", ["unknown"])[:2],
                "worker_log_tail": tail,
            }
            return static_summary
        return self._run_static(
            runtime_probe=runtime_probe,
            output_format=output_format,
            clean=clean,
            gui_filter=gui_filter,
        )

    def _run_runtime(
        self,
        *,
        output_format: str = "webp",
        clean: bool = False,
        introspect_timeout: float = DEFAULT_TIMEOUT_S,
        workers: int = 8,
        playthrough: bool = False,
        playthrough_strict: bool = False,
        max_interactions: int = DEFAULT_MAX_INTERACTIONS,
        playthrough_timeout: float = DEFAULT_PLAYTHROUGH_TIMEOUT_S,
        quality: int = renderer.webp_profile()[0],
        effort: int = renderer.webp_profile()[1],
        enumerate_unobserved: bool = False,
        bench: int = 0,
        gui_filter: str = "off",
        playthrough_targets: tuple[str, ...] | None = None,
        playthrough_target_stores: Mapping[str, Mapping[str, Any]] | None = None,
        playthrough_shards: tuple[Path, ...] | None = None,
        render_cache_dir: Path | None = None,
        introspection_shard: Path | None = None,
        export_json: bool = False,
    ) -> dict[str, Any]:
        cfg = self.config
        fmt = output_format.lower().lstrip(".")
        if fmt not in {"png", "webp"}:
            raise ValueError("output_format must be png or webp")
        staged_introspection = (
            stage_introspection_shard(cfg, introspection_shard)
            if introspection_shard is not None
            else None
        )
        # Staging happens BEFORE clean: the supplied shard may live under the
        # previous report directory and must survive output regeneration.
        if clean:
            self._clean_outputs()

        # P1.2: fast WebP profile defaults, tunable per run.
        # Pool workers re-import renderer on spawn and would revert to the
        # module defaults — publish the profile through the environment the
        # initializer's children inherit (renderer reads it per call).
        os.environ["RENPY_EXPORT_WEBP_QUALITY"] = str(int(quality))
        os.environ["RENPY_EXPORT_WEBP_EFFORT"] = str(int(effort))
        # Per-run caches: layer mtimes are only stable within one run.
        self._layer_stats = {}
        self._corpus_scan_result = None

        rule("Composite generation (runtime)")
        kv("Game folder", str(cfg.game_folder))
        kv("Runtime gamedir", str(cfg.runtime_base / "game"))
        kv("Output dir", str(cfg.output_dir))
        kv("Report dir", str(cfg.report_dir))
        kv("Clean", str(clean))
        kv("Format", fmt)
        kv("WebP profile", f"Q{quality}/effort{effort}")
        if enumerate_unobserved:
            kv("Unobserved enumeration", "ON (constructible, not script-reached)")
        kv("GUI filter", gui_filter if gui_filter != "off" else "off (classify only)")

        timings: dict[str, float] = {}
        t0 = time.monotonic()

        # Playthrough ∥ introspection overlap: the live capture consumes
        # nothing from the introspection shard (labels come from the CLI),
        # but both runners write a temporary hook and isolate archives/saves
        # INSIDE the runtime gamedir — so the parallel playthrough runs
        # against its own hardlink-tree copy of the runtime (a playthrough
        # hook compiled by the introspection worker would apply the game's
        # `default` statements into the walked store). Saves the whole
        # capture stage (~55-70s) on every default cold run. Set
        # RENPY_COMPOSITE_SEQUENTIAL=1 to force the old sequential order.
        _playthrough_parallel = (
            playthrough
            and not playthrough_shards
            and os.environ.get("RENPY_COMPOSITE_SEQUENTIAL", "") != "1"
        )
        _pt_results: list = []
        _pt_error: list = []
        _pt_thread: threading.Thread | None = None
        if _playthrough_parallel:
            kv("Playthrough", "capturing in parallel with introspection (isolated runtime copy)")

            def _run_playthrough_parallel() -> None:
                _copy_base: Path | None = None
                try:
                    _copy_base = stage_runtime_copy(cfg)
                    _pt_cfg = replace(cfg, runtime_base=_copy_base)
                    _pt_results.append(
                        run_playthrough_targets(
                            _pt_cfg,
                            cfg.report_dir / "shards",
                            playthrough_targets or ("start",),
                            max_interactions=max_interactions,
                            timeout=playthrough_timeout,
                            target_stores=playthrough_target_stores,
                        )
                    )
                except BaseException as exc:  # noqa: BLE001 - re-raised on join
                    _pt_error.append(exc)
                finally:
                    if _copy_base is not None:
                        shutil.rmtree(_copy_base, ignore_errors=True)

            _pt_thread = threading.Thread(
                target=_run_playthrough_parallel,
                name="composite-playthrough",
                daemon=True,
            )
            _pt_thread.start()

        shard_dir = cfg.report_dir / "shards"
        try:
            if staged_introspection is not None:
                with loading("Reusing explicitly supplied runtime introspection shard"):
                    result = reuse_introspection_shard(staged_introspection, shard_dir)
            else:
                with loading("Running Ren'Py runtime introspection (headless worker)"):
                    result = run_introspection(
                        cfg,
                        shard_dir,
                        timeout=introspect_timeout,
                        enumerate_unobserved=enumerate_unobserved,
                    )
        finally:
            # An exception here must not orphan the parallel playthrough:
            # join it so its runner can terminate the engine cleanly.
            if _pt_thread is not None and _pt_thread.is_alive():
                info("Waiting for the parallel playthrough capture to finish")
                _pt_thread.join()
        timings["introspect_s"] = round(time.monotonic() - t0, 2)
        # A timed-out worker can still leave a USABLE partial shard (the
        # meta record and every image_def written before the kill). Salvage
        # it instead of discarding the minutes already spent — the merged
        # summary records the partial coverage.
        partial_shard = (
            result.timed_out
            and result.shard_path is not None
            and result.record_counts.get("image_def", 0) > 0
        )
        if (not result.ok or result.shard_path is None) and not partial_shard:
            # A failed introspection must not orphan the parallel
            # playthrough either: join it before reporting the failure.
            if _pt_thread is not None and _pt_thread.is_alive():
                info("Waiting for the parallel playthrough capture to finish")
                _pt_thread.join()
            warning(
                f"Introspection failed (returncode={result.returncode}, "
                f"timed_out={result.timed_out}, duration={result.duration_s:.1f}s)"
            )
            for err in result.errors[:3]:
                warning(err)
            return {"engine": "runtime-failed", "introspection": {
                "ok": False,
                "errors": result.errors[:5],
                "worker_log_tail": result.worker_log_tail[-1500:],
            }}
        if partial_shard:
            warning(
                f"Introspection TIMED OUT after {result.duration_s:.1f}s "
                f"({result.record_counts.get('image_def', 0)} image defs "
                "written); salvaging the partial shard."
            )

        kv("Shard", str(result.shard_path))
        for rtype in ("image_def", "usage", "character", "error"):
            kv(f"  {rtype}", str(result.record_counts.get(rtype, 0)))

        merge_t0 = time.monotonic()
        # partial_shard (above) guarantees shard_path is set on this path.
        with loading("Planning composites from execution evidence"):
            shard = load_shard(result.shard_path)  # type: ignore[arg-type]
            composites, tag_summaries = plan_composites(shard, gui_filter=gui_filter)
        if shard.decode_errors:
            warning(
                f"Introspection shard had {shard.decode_errors} unparsable "
                "line(s) (truncated by a killed worker?); those records are lost."
            )
        timings["merge_s"] = round(time.monotonic() - merge_t0, 2)

        playthrough_info: dict[str, Any] = {"enabled": bool(playthrough)}
        _pt_strict_failed = False
        pending_states: list[dict[str, Any]] = []
        replay_states_total = 0
        replay_errors = 0
        replayed_shards: list[str] = []
        for replay_path in progress_bar(
            playthrough_shards or (),
            desc="Replaying witnesses",
            unit="shard",
        ):
            replay_states, _replay_meta, replay_errors_list = read_playthrough_shard(
                replay_path
            )
            pending_states.extend(replay_states)
            replay_states_total += len(replay_states)
            replay_errors += len(replay_errors_list)
            replayed_shards.append(str(replay_path))
        if playthrough_shards:
            playthrough_info.update(
                {
                    "replayed": True,
                    "shards": replayed_shards,
                    "errors": replay_errors,
                    "states": replay_states_total,
                }
            )
            if replay_errors:
                warning(
                    f"Replayed playthrough shards contained {replay_errors} capture errors."
                )
        live_read_errors = 0
        if playthrough:
            pt_t0 = time.monotonic()
            if _pt_thread is not None:
                # The capture started before introspection; only the
                # residual wall time lands here (the rest is already inside
                # introspect_s).
                if _pt_thread.is_alive():
                    with loading("Waiting for the parallel playthrough capture"):
                        _pt_thread.join()
                if _pt_error:
                    raise _pt_error[0]
                target_results = _pt_results[0] if _pt_results else []
            else:
                with loading("Running playthrough capture (headless, fast-skip)"):
                    target_results = run_playthrough_targets(
                        cfg,
                        cfg.report_dir / "shards",
                        playthrough_targets or ("start",),
                        max_interactions=max_interactions,
                        timeout=playthrough_timeout,
                        target_stores=playthrough_target_stores,
                    )
            timings["playthrough_s"] = round(time.monotonic() - pt_t0, 2)
            target_infos: list[dict[str, Any]] = []
            labels = tuple(playthrough_targets or ("start",))
            for pt, label in zip(target_results, labels, strict=False):
                target_info: dict[str, Any] = {
                    "label": label,
                    "store_overrides": dict(
                        (playthrough_target_stores or {}).get(label) or {}
                    ),
                    "ok": pt.ok,
                    "done_reason": pt.done_reason,
                    "timed_out": pt.timed_out,
                    "returncode": pt.returncode,
                    "errors": pt.errors,
                    "states": pt.states,
                    "interactions": pt.interactions,
                }
                if pt.ok and pt.shard_path is not None:
                    # run_playthrough already parsed the shard for its own
                    # summary — reuse that parse instead of re-reading the
                    # file (the result carries the parsed witness states;
                    # pt.errors is the same capture-error count).
                    pt_states = (
                        pt.parsed_states
                        if pt.parsed_states is not None
                        else read_playthrough_shard(pt.shard_path)[0]
                    )
                    pending_states.extend(pt_states)
                    live_read_errors += pt.errors
                else:
                    warning(
                        f"Playthrough capture did not complete ({pt.done_reason or 'no states'}); "
                        "continuing with static states."
                    )
                target_infos.append(target_info)
            overall_ok = bool(target_results) and all(pt.ok for pt in target_results)
            playthrough_info.update(
                {
                    "ok": overall_ok,
                    "targets": target_infos,
                    "errors": (
                        replay_errors
                        + live_read_errors
                        + sum(pt.errors for pt in target_results)
                    ),
                    "states": (
                        replay_states_total
                        + sum(pt.states for pt in target_results)
                    ),
                    "interactions": sum(pt.interactions for pt in target_results),
                    # The capture ran concurrently with introspection on an
                    # isolated runtime copy: its wall time mostly lives in
                    # introspect_s, so playthrough_s is the residual join.
                    "parallel": _playthrough_parallel,
                }
            )
            if playthrough_info["errors"]:
                warning(
                    f"Playthrough captured {playthrough_info['states']} states with "
                    f"{playthrough_info['errors']} capture errors (see the playthrough shards)."
                )
            # `no-new-states` counts as ok=True (a legitimate loop exit), but
            # it can also mean a long same-visuals dialogue stretch stopped
            # the capture BEFORE later CGs/states were witnessed. That
            # completeness limit must be a decision, not a silent early end.
            stalled = [
                str(t.get("label"))
                for t in target_infos
                if t.get("done_reason") in ("no-new-states", "no-progress")
            ]
            if stalled:
                warning(
                    "Playthrough capture stopped early on "
                    + ", ".join(stalled)
                    + " (stall guard without new states). Later-game "
                    "states after that point were not witnessed; use "
                    "--target-label to witness them explicitly."
                )
                playthrough_info["stalled_targets"] = stalled
            if playthrough_strict and not overall_ok:
                failed = next((pt.done_reason for pt in target_results if not pt.ok), "no states")
                error(
                    "Playthrough capture failed (strict mode): "
                    f"{failed} with {playthrough_info['errors']} capture errors — "
                    "the run is not complete."
                )
                _pt_strict_failed = True

        # Seal the complete witness corpus BEFORE merging any parent state.
        # merge_playthrough_states() pre-scans this full list so a child hover
        # discovered in a later shard also partitions earlier parent captures.
        added = (
            merge_playthrough_states(composites, pending_states)
            if pending_states
            else 0
        )
        playthrough_info["added"] = added
        if playthrough_shards:
            kv("Replayed playthrough states", str(added))
        if playthrough:
            kv("Playthrough states added", str(added))

        if self.config.render_unused:
            kv(
                "Unused composite prune",
                "disabled by config (render_unused=true)",
            )
        else:
            consumed, _corpus_index = self._scan_script_corpus()
            unused_pruned = _prune_unused_composites(composites, consumed)
            if unused_pruned:
                kv("Unused composites skipped", str(unused_pruned))

        gui_filtered_recs = [
            c for c in composites if c.metadata.get("gui_filtered")
        ]
        renderable = [
            c
            for c in composites
            if c.metadata.get("renderable") and not c.metadata.get("gui_filtered")
        ]
        total_states = sum(
            1
            for composite in renderable
            for state in composite.states
            if is_render_eligible(state.state)
        )
        kv("Renderable composites", str(len(renderable)))
        kv("States to render", str(total_states))
        if gui_filtered_recs:
            kv(
                "GUI-filtered composites",
                f"{len(gui_filtered_recs)} "
                f"({sum(len(c.states) for c in gui_filtered_recs)} states, "
                f"mode={gui_filter})",
            )
        # The components half of the filter: mixed composites lose their
        # gui/ layers, and composites whose every state was gui/ art have
        # nothing left to render. Both are decisions, counted here and
        # recorded per composite — before this, 14 protected screens were
        # stripped to empty files and showed up only as per-state skips.
        _gui_stripped_recs = [
            c for c in composites if c.metadata.get("gui_components_stripped")
        ]
        if _gui_stripped_recs:
            kv(
                "GUI components stripped",
                f"{sum(c.metadata.get('gui_components_stripped', 0) for c in _gui_stripped_recs)} "
                f"components across {len(_gui_stripped_recs)} composites",
            )
        _gui_emptied_recs = [c for c in composites if c.metadata.get("gui_emptied")]
        if _gui_emptied_recs:
            kv(
                "GUI-emptied composites (not renderable)",
                f"{len(_gui_emptied_recs)} "
                f"({sum(len(c.metadata.get('gui_states_emptied') or []) for c in _gui_emptied_recs)} states)",
            )

        # Per-sprite tasks: decode each unique layer ONCE, then composite every
        # state of that sprite from memory (see renderer.render_sprite_task).
        safe_name_counts: dict[tuple[str, str], int] = {}
        for rec in renderable:
            key = (rec.character or "shared", _safe_name_text(rec.name))
            safe_name_counts[key] = safe_name_counts.get(key, 0) + 1
        sprite_tasks: list[dict[str, Any]] = []
        sprite_recs: list[Any] = []
        for rec in renderable:
            if safe_name_counts[(rec.character or "shared", _safe_name_text(rec.name))] > 1:
                rec.metadata["filename_disambiguate"] = True
            sprite_tasks.append(self._build_sprite_task(rec, fmt, quality, effort))
            sprite_recs.append(rec)

        # Render cache: a state whose render inputs (ordered placements +
        # layer file identities + profile) match a cached output is NOT
        # rendered - the cached file is the state's output. New outputs are
        # hardlinked into the cache after the render (copy on link
        # failure). The cache lives outside the --clean-wiped tree.
        _rc_root = render_cache_dir or (
            self.config.output_dir.parent / "composite-cache" / "render"
        )
        _rc_hits: dict[tuple[int, int], tuple[str, str, int, int]] = {}
        _rc_pending: dict[tuple[int, int], str] = {}
        _rc_misses = 0
        _rc_stores = 0
        _rc_copy_failures = 0
        for sprite_i, task in enumerate(sprite_tasks):
            for state_idx, rck in enumerate(
                task.get("render_cache_keys") or []
            ):
                if not rck:
                    continue
                _rc_path = _rc_root / f"{rck}.{fmt}"
                cached_origin = _cache_origin(_rc_path) if _rc_path.exists() else None
                if _rc_path.exists() and cached_origin is not None:
                    # COPY-THROUGH: the state's output is its NORMAL path in
                    # output_dir (hardlinked to the cached bytes where the
                    # volume allows) - output_dir stays fully populated for
                    # --clean semantics and every directory-scanning
                    # consumer (the parity checker, the byte sweep). A
                    # failed link/copy leaves the task INTACT: the pool
                    # renders it (never a silently missing output).
                    _orig = task["states"][state_idx][0]
                    if _restore_cached_output(_rc_path, Path(_orig)):
                        _rc_hits[(sprite_i, state_idx)] = (
                            str(_rc_path),
                            str(_orig),
                            cached_origin[0],
                            cached_origin[1],
                        )
                        # Keep the ORIGINAL output path in the task: the
                        # dedupe's canonical mapping and every record must
                        # point into output_dir, never the cache store.
                        sprite_tasks[sprite_i]["states"][state_idx] = (
                            _orig,
                            [],
                        )
                    else:
                        _rc_copy_failures += 1
                        _rc_pending[(sprite_i, state_idx)] = str(_rc_path)
                else:
                    _rc_misses += 1
                    _rc_pending[(sprite_i, state_idx)] = str(_rc_path)
        if _rc_hits:
            kv("Render cache hits", str(len(_rc_hits)))
        if _rc_misses:
            kv("Render cache misses", str(_rc_misses))
        if _rc_copy_failures:
            kv("Render cache copy-through failures", str(_rc_copy_failures))
        if _rc_pending:
            kv("Render cache stores pending", str(len(_rc_pending)))

        # Content dedupe: ~16% of the states rendered byte-identical files
        # (attribute defaults resolving to the same visible stack). A state
        # whose placement fingerprint was already rendered shares that file —
        # its placements are blanked so the renderer no-ops, and the manifest
        # points at the first written output.
        #
        # CONTRACT for consumers: the state's `output_path` is the CANONICAL
        # file (shared with the state it duplicates) and `duplicate_of` names
        # that state ("name+suffix"). A one-to-one file-per-state listing of
        # output_dir is therefore NOT the state count — read duplicate_of to
        # recover which states share a file.
        fp_registry: dict[Any, str] = {}
        canonical_by_path: dict[str, tuple[int, int]] = {}
        dup_outputs: dict[tuple[int, int], dict[str, Any]] = {}
        deduped_count = 0
        for sprite_i, task in enumerate(sprite_tasks):
            for state_idx, fp in enumerate(task["fingerprints"]):
                if fp is None:
                    continue
                first = fp_registry.get(fp)
                if first is None:
                    canonical_out = task["states"][state_idx][0]
                    fp_registry[fp] = canonical_out
                    canonical_by_path[str(canonical_out)] = (sprite_i, state_idx)
                    continue
                dup_outputs[(sprite_i, state_idx)] = {
                    "output_path": first,
                    "duplicate_of": None,
                }
                deduped_count += 1
        # Resolve duplicate_of references after the registry is complete: map
        # the first output path back to its (name, suffix).
        first_by_path: dict[str, tuple[str, str]] = {}
        for task in sprite_tasks:
            for (out_path, _pl), suffix in zip(task["states"], task["suffixes"]):
                first_by_path.setdefault(out_path, (task["name"], suffix))
        for dup_key, dup in dup_outputs.items():
            sprite_i, state_idx = dup_key
            first_name_suffix = first_by_path.get(dup["output_path"])
            dup["duplicate_of"] = (
                f"{first_name_suffix[0]}{first_name_suffix[1]}"
                if first_name_suffix
                else None
            )
            # Blank the duplicate's placements: identical pixels are already
            # on disk, rendering it again would only re-encode the same bytes.
            sprite_tasks[sprite_i]["states"][state_idx] = (dup["output_path"], [])
        if deduped_count:
            kv("Duplicate states (content dedupe)", str(deduped_count))



        # --bench N (Phase 0 measurement harness): render only the N heaviest
        # sprites and report per-stage timing instead of a full run.
        if bench and bench > 0:
            order = sorted(
                range(len(sprite_tasks)),
                key=lambda i: (
                    -sum(len(placements) for _out, placements in sprite_tasks[i]["states"]),
                    -len(sprite_tasks[i]["layers"]),
                ),
            )[: int(bench)]
            bench_tasks = [sprite_tasks[i] for i in order]
            bench_recs = [sprite_recs[i] for i in order]
            kv("Bench sprites", str(len(bench_tasks)))
            renderer._configure_worker()
            bench_rows: list[dict[str, Any]] = []
            for task, rec in zip(bench_tasks, bench_recs):
                t_b0 = time.monotonic()
                results = renderer.render_sprite_task(task)
                wall = time.monotonic() - t_b0
                decode_s = max(
                    (r.get("timing", {}).get("decode_s", 0.0) for r in results),
                    default=0.0,
                )
                state_s = sum(r.get("timing", {}).get("state_s", 0.0) for r in results)
                bench_rows.append(
                    {
                        "sprite": task["name"],
                        "states": len(task["states"]),
                        "layers": len(task["layers"]),
                        "placements": sum(
                            len(pl) for _out, pl in task["states"]
                        ),
                        "wall_s": round(wall, 3),
                        "decode_s": round(decode_s, 4),
                        "composite_encode_s": round(state_s, 3),
                        "s_per_state": round(wall / max(1, len(task["states"])), 4),
                        "status": sorted({r["status"] for r in results}),
                    }
                )
                info(
                    f"bench {task['name']}: {len(task['states'])} states, "
                    f"{len(task['layers'])} layers, wall {wall:.2f}s "
                    f"(decode {decode_s:.3f}s, composite+encode {state_s:.2f}s)"
                )
            return {
                "engine": "runtime-bench",
                "bench": bench_rows,
                "webp_profile": dict(zip(("quality", "effort"), renderer.webp_profile())),
                "workers": 1,
            }

        render_t0 = time.monotonic()
        records: list[dict[str, Any]] = []
        records_by_id: dict[str, dict[str, Any]] = {}
        rendered = skipped = errored = 0
        states_with_missing = 0
        dedup = 0

        worker_count = max(1, min(int(workers), len(sprite_tasks) or 1))
        kv("Render workers", str(worker_count))
        # P1.3 chunking: split big sprites into work items. Fixed 24-state
        # chunks re-decoded a 390-state sprite's layers ~17x (the decoded
        # cache is per chunk); sizing chunks so a big sprite fills the pool
        # ONCE keeps the parallelism while decoding each layer ~workers
        # times at most. The 24-state floor keeps small sprites single-item.
        work_items: list[tuple[int, int, int]] = []  # (sprite_idx, start, end)
        for i, t in enumerate(sprite_tasks):
            n_states = len(t["states"])
            chunk_size = max(24, -(-n_states // max(1, worker_count)))
            if n_states <= chunk_size:
                work_items.append((i, 0, n_states))
            else:
                for s in range(0, n_states, chunk_size):
                    work_items.append((i, s, min(n_states, s + chunk_size)))
        completed_results: dict[int, dict[int, dict[str, Any]]] = {}

        def _sliced_task(si: int, start: int, end: int) -> dict[str, Any]:
            # Pickle only the chunk's slice: submitting the FULL task
            # re-pickled every state and layer path of the sprite for each
            # 24-state chunk.
            t = sprite_tasks[si]
            return {
                "name": t["name"],
                "layers": t["layers"],
                "states": t["states"][start:end],
                "suffixes": t["suffixes"][start:end],
                "missing": [
                    (idx - start, src)
                    for idx, src in t.get("missing", [])
                    if start <= idx < end
                ],
                "character": t.get("character"),
            }

        if worker_count > 1:
            # Children inherit the env at spawn; the initializer re-asserts it.
            os.environ["VIPS_CONCURRENCY"] = "1"
            with ProcessPoolExecutor(
                max_workers=worker_count, initializer=renderer._configure_worker
            ) as pool:
                futures = {
                    pool.submit(
                        renderer.render_sprite_task,
                        _sliced_task(si, start, end),
                        0,
                        end - start,
                    ): (si, start)
                    for si, start, end in work_items
                }
                with progress_bar(total=len(futures), desc="Rendering", unit="chunk") as bar:
                    for fut in as_completed(futures):
                        sprite_i, offset = futures[fut]
                        bucket = completed_results.setdefault(sprite_i, {})
                        for res in fut.result():
                            # Sliced tasks report slice-relative indices.
                            bucket[offset + int(res["index"])] = res
                        bar.update(1)
        else:
            renderer._configure_worker()
            for si, start, end in progress_bar(
                work_items, desc="Rendering", unit="chunk"
            ):
                bucket = completed_results.setdefault(si, {})
                for res in renderer.render_sprite_task(sprite_tasks[si], start, end):
                    bucket[int(res["index"])] = res

        render_origins: dict[str, tuple[int, int]] = {}
        for sprite_i, rec in enumerate(sprite_recs):
            bucket = completed_results.get(sprite_i, {})
            task_skipped: dict[int, list[str]] = {}
            for s_idx, src in sprite_tasks[sprite_i].get("skipped_components", []):
                task_skipped.setdefault(int(s_idx), []).append(str(src))
            for state_idx, state in enumerate(rec.states):
                if not is_render_eligible(state.state):
                    skipped += 1
                    self._record_state(
                        rec,
                        state,
                        RenderResult(
                            output_path=None,
                            status=manifest_status(state.state),
                            error=suppression_reason(state.state),
                            rendered_components=[],
                        ),
                        records,
                        records_by_id,
                    )
                    continue
                _rc_hit = _rc_hits.get((sprite_i, state_idx))
                if _rc_hit is not None:
                    # Cache hit: the hit-detection pass already restored the
                    # state's NORMAL output path from the cached bytes
                    # (hardlink, copy on link failure) — a hit is only
                    # recorded after that restore succeeded. Re-storing here
                    # always failed with FileExistsError and then either
                    # no-opped on the same inode or duplicated a full byte
                    # copy, so just record through the standard helper.
                    _rc_cached, _rc_out, origin_x, origin_y = _rc_hit
                    render_origins[_rc_out] = (origin_x, origin_y)
                    self._record_state(
                        rec,
                        state,
                        RenderResult(
                            output_path=Path(_rc_out),
                            status="rendered",
                            error=None,
                            rendered_components=[],
                            duplicate_of=None,
                            skipped_components=None,
                            origin_x=origin_x,
                            origin_y=origin_y,
                        ),
                        records,
                        records_by_id,
                    )
                    rendered += 1
                    continue
                dup_info = dup_outputs.get((sprite_i, state_idx))
                if dup_info is not None:
                    # Content dedupe: identical pixels already on disk under
                    # the first state's name; no separate file is written —
                    # but ONLY when the canonical state actually rendered.
                    # A failed canonical (missing art, encoder error) used to
                    # leave every duplicate recorded "rendered" against an
                    # output that was never written. Duplicates share the
                    # canonical's layers, so re-rendering would fail
                    # identically; record the failure honestly instead.
                    duplicate_path = str(dup_info["output_path"])
                    canonical_pos = canonical_by_path.get(duplicate_path)
                    canonical_rendered = False
                    canonical_error: str | None = None
                    if canonical_pos is not None:
                        if canonical_pos in _rc_hits:
                            canonical_rendered = True
                        else:
                            canonical_res = completed_results.get(
                                canonical_pos[0], {}
                            ).get(canonical_pos[1])
                            if canonical_res is not None:
                                canonical_rendered = (
                                    canonical_res.get("status") == "rendered"
                                )
                                canonical_error = canonical_res.get("error")
                    if canonical_rendered:
                        origin_x, origin_y = render_origins.get(duplicate_path, (0, 0))
                        rr = RenderResult(
                            output_path=Path(dup_info["output_path"]),
                            status="rendered",
                            error=None,
                            rendered_components=[],
                            duplicate_of=dup_info.get("duplicate_of"),
                            skipped_components=task_skipped.get(state_idx) or None,
                            origin_x=origin_x,
                            origin_y=origin_y,
                        )
                    else:
                        rr = RenderResult(
                            output_path=None,
                            status="error",
                            error=(
                                "duplicate of a state that failed to render: "
                                + str(canonical_error or "unknown render failure")
                            ),
                            rendered_components=[],
                        )
                else:
                    default_res: dict[str, Any] = {
                        "output_path": None,
                        "status": "error",
                        "error": "missing chunk result",
                        "rendered_components": [],
                    }
                    chunk_res = bucket.get(state_idx, default_res)
                    rr = RenderResult(
                        output_path=Path(chunk_res["output_path"]) if chunk_res["output_path"] else None,
                        status=chunk_res["status"],
                        error=chunk_res["error"],
                        rendered_components=chunk_res["rendered_components"] or None,
                        skipped_components=task_skipped.get(state_idx) or None,
                        origin_x=int(chunk_res.get("origin_x", 0) or 0),
                        origin_y=int(chunk_res.get("origin_y", 0) or 0),
                    )
                    if rr.output_path is not None:
                        render_origins[str(rr.output_path)] = (rr.origin_x, rr.origin_y)
                if rr.status == "rendered":
                    rendered += 1
                    _rck_pending = _rc_pending.get((sprite_i, state_idx))
                    if _rck_pending and rr.output_path is not None:
                        # Store the fresh output into the render cache
                        # (hardlink on the same volume, copy otherwise).
                        try:
                            import shutil as _shutil

                            _rc_root.mkdir(parents=True, exist_ok=True)
                            try:
                                os.link(Path(rr.output_path), Path(_rck_pending))
                            except OSError:
                                _shutil.copyfile(
                                    rr.output_path, _rck_pending
                                )
                            _store_cache_origin(
                                Path(_rck_pending), rr.origin_x, rr.origin_y
                            )
                            _rc_stores += 1
                        except OSError:
                            pass
                    if rr.duplicate_of:
                        dedup += 1
                    if rr.error:
                        states_with_missing += 1
                elif rr.status == "error":
                    errored += 1
                else:
                    skipped += 1
                self._record_state(rec, state, rr, records, records_by_id)

        # Byte-level sweep: states whose PLACEMENTS differ can still render
        # identical pixels (a layer fully occluded by another). Hash the
        # written outputs; drop the later file of each identical group and
        # repoint every manifest reference at the kept file. Paths are
        # canonicalized to forward slashes — the manifest records them that
        # way, while task paths carry the OS separator.
        byte_dups = _dedupe_output_files(records, cfg.output_dir)
        if byte_dups:
            dedup += byte_dups
            kv("Duplicate outputs removed (byte sweep)", str(byte_dups))

        # Non-renderable defs (every condition false under game defaults —
        # the runtime truth is that nothing shows) stay in the manifest as
        # skipped rather than vanishing.  A composite emptied by the gui
        # component strip gets its own reason: "no visible layers" would
        # hide the decision that removed the layers.
        for rec in composites:
            if rec.metadata.get("renderable") or rec.metadata.get("gui_filtered"):
                continue
            skipped += 1
            _skip_error = _skip_reason(rec.metadata)
            # Keep the REAL planned states (dims, provenance, unresolved
            # coverage) instead of an empty synthetic __base: for an
            # all-unresolved composite the unresolved records ARE the
            # manifest content a human needs.
            _real_states: list[dict[str, Any]] = [
                {
                    "suffix": st.suffix or "__base",
                    "state": st.state,
                    "status": (
                        manifest_status(st.state)
                        if not is_render_eligible(st.state)
                        else "skipped"
                    ),
                    "error": suppression_reason(st.state) or _skip_error,
                    "output_path": None,
                    "rendered_components": [],
                }
                for st in rec.states
            ]
            records.append(
                {
                    "name": rec.name,
                    "composite_id": rec.identity,
                    "tag": rec.tag,
                    "kind": rec.kind,
                    "character": rec.character,
                    "output_path": None,
                    "components": rec.components,
                    "usages": rec.usages,
                    "states": _real_states
                    or [
                        {
                            "suffix": "__base",
                            "state": {"kind": rec.kind, "coverage": "runtime-resolved"},
                            "status": "skipped",
                            "error": _skip_error,
                            "output_path": None,
                            "rendered_components": [],
                        }
                    ],
                    "missing_components": None,
                    "metadata": rec.metadata,
                }
            )

        # GUI-filtered composites keep their REAL states in the manifest:
        # the filter is a declared decision, not a silent drop.  The states
        # are marked "filtered" with the category/reason that removed them.
        for rec in gui_filtered_recs:
            skipped += 1
            gui_meta = rec.metadata.get("gui") or {}
            category = str(gui_meta.get("category") or "gui")
            reason = str(gui_meta.get("reason") or "GUI filter")
            message = f"gui-filtered[{category}]: {reason}"
            filtered_states: list[dict[str, Any]] = [
                {
                    "suffix": state.suffix or "__base",
                    "state": state.state,
                    "status": "filtered",
                    "error": message,
                    "output_path": None,
                    "rendered_components": [],
                }
                for state in rec.states
            ]
            if not filtered_states:
                filtered_states = [
                    {
                        "suffix": "__base",
                        "state": {"kind": rec.kind, "coverage": "runtime-resolved"},
                        "status": "filtered",
                        "error": message,
                        "output_path": None,
                        "rendered_components": [],
                    }
                ]
            records.append(
                {
                    "name": rec.name,
                    "composite_id": rec.identity,
                    "tag": rec.tag,
                    "kind": rec.kind,
                    "character": rec.character,
                    "output_path": None,
                    "components": rec.components,
                    "usages": rec.usages,
                    "states": filtered_states,
                    "missing_components": None,
                    "metadata": rec.metadata,
                }
            )
        records.sort(key=lambda r: str(r["name"]))

        # Provenance: where each composite is DEFINED (.rpy source) and a
        # site -> composite usage index for downstream substitution. The
        # fused corpus scan already ran for the unused-composite prune; this
        # reuses its cached result instead of re-reading every script.
        _consumed, def_index = self._scan_script_corpus()
        if not def_index:
            # A game staged without decompile ships only .rpyc, so the
            # source index is silently empty and every `defined_at` falls
            # back to the runtime record (or disappears). Report the gap
            # instead of letting the manifest silently lose provenance.
            warning(
                "definition index is empty: no .rpy sources under "
                f"{self.config.game_folder} — run decompile first for "
                "definition provenance."
            )
        for r in records:
            defined = def_index.get(str(r["name"]))
            if defined is None and " " not in str(r["name"]):
                defined = def_index.get(str(r["tag"]))
            if defined is None:
                # Screen composites carry the runtime location of their
                # `screen` statement (the source index misses screens that
                # live in the runtime tree only).
                defined = (r.get("metadata") or {}).get("defined_at")
            if defined:
                r["defined_at"] = defined
        usage_index, substitution_report = build_usage_substitution_index(records)
        timings["render_s"] = round(time.monotonic() - render_t0, 2)

        manifest_t0 = time.monotonic()
        char_records = build_character_records(shard.characters, shard.usages, tag_summaries)
        var_to_display = {
            str(c.get("variable")): str(c.get("name"))
            for c in shard.characters
            if c.get("variable") is not None
        }
        scene_records = build_scene_records(shard.usages, var_to_display)
        comp_manifest = {
            "schema": 2,
            "engine": "runtime",
            "composites": records,
        }
        char_manifest = {"schema": 2, "engine": "runtime", "characters": char_records}
        scene_manifest = {"schema": 2, "engine": "runtime", "scenes": scene_records}

        cfg.report_dir.mkdir(parents=True, exist_ok=True)
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        char_path = cfg.report_dir / "characters.json"
        comp_path = cfg.report_dir / "composites.json"
        scene_path = cfg.report_dir / "scenes.json"
        summary_path = cfg.report_dir / "summary.json"
        usage_path = cfg.report_dir / "usage_index.json"
        review_path = cfg.report_dir / "unresolved_review.json"
        if export_json:
            write_json(char_path, char_manifest)
            write_json(comp_path, comp_manifest)
            write_json(scene_path, scene_manifest)
            write_json(review_path, build_unresolved_review(shard, records))
            write_json(
                usage_path,
                {
                    "schema": 2,
                    "engine": "runtime",
                    "apply_ready": substitution_report["apply_ready"],
                    "substitution_status": substitution_report["substitution_status"],
                    "note": (
                        "site -> composites shown there (downstream substitution "
                        "index); per-state provenance lives in normalized SQLite "
                        "states and definition_usages"
                    ),
                    "sites": usage_index,
                },
            )
        timings["manifests_s"] = round(time.monotonic() - manifest_t0, 2)
        timings["total_s"] = round(time.monotonic() - t0, 2)

        empty_usages = sum(1 for r in records if not r.get("usages"))

        # P0.10: per-tag coverage accounting — the measurable definition of
        # "we did not miss any composite".
        coverage_by_tag: dict[str, dict[str, Any]] = {}
        for r in records:
            tag = str(r.get("tag") or r.get("name") or "?")
            row = coverage_by_tag.setdefault(
                tag,
                {
                    "observed_attr_sets": 0,
                    "planned_states": 0,
                    "rendered": 0,
                    "deduped": 0,
                    "partial": 0,
                    "truncated": 0,
                    "non_renderable": 0,
                    "gui_filtered": 0,
                    "missing_assets": 0,
                },
            )
            meta_r = r.get("metadata") or {}
            if meta_r.get("gui_filtered"):
                row["gui_filtered"] += 1
                row["planned_states"] += len(r.get("states") or [])
            elif meta_r.get("renderable"):
                row["planned_states"] += len(r.get("states") or [])
                for st_entry in r.get("states") or []:
                    st_meta = st_entry.get("state") or {}
                    if st_meta.get("coverage") == "partial":
                        row["partial"] += 1
                    if st_entry.get("status") == "rendered":
                        row["rendered"] += 1
                    if st_entry.get("duplicate_of"):
                        row["deduped"] += 1
                    if st_entry.get("error") and "missing" in str(
                        st_entry.get("error")
                    ):
                        row["missing_assets"] += 1
            else:
                row["non_renderable"] += 1
        for d in shard.image_defs:
            tag = str(d.get("tag") or "?")
            if tag in coverage_by_tag:
                coverage_by_tag[tag]["observed_attr_sets"] = max(
                    int(d.get("observed_attr_sets", 0) or 0),
                    int(coverage_by_tag[tag]["observed_attr_sets"]),
                )
                budget = d.get("state_budget") or {}
                truncated = int(
                    budget.get("attr_sets_truncated", 0) or 0
                ) + int(budget.get("site_states_truncated", 0) or 0) + int(
                    budget.get("combos_truncated", 0) or 0
                )
                if d.get("kind") == "screen":
                    # `sites_in - states` is NOT truncation: many sites
                    # render the SAME composition (the screen draws the
                    # same thing under different variable values) and are
                    # deduplicated — counting them as dropped states
                    # reported 1,154 phantom truncations on a run that
                    # lost nothing. The real signals are the per-screen
                    # state cap and the screen phase's time budget, and
                    # they are reported as named lists.
                    sb = d.get("screen_state_budget") or {}
                    if sb.get("truncated") or sb.get("budget_exceeded"):
                        truncated += 1
                coverage_by_tag[tag]["truncated"] = truncated

        # The screen phase's own limits. A screen that hit the state cap has
        # MORE states than the export keeps; a screen that ran out of the
        # phase's time budget is emitted with ZERO states. Both are silent
        # failures unless they are named here.
        screens_state_capped = sorted(
            str(d.get("tag") or d.get("name") or "?")
            for d in shard.image_defs
            if (d.get("screen_state_budget") or {}).get("truncated")
        )
        screens_budget_exceeded = sorted(
            str(d.get("tag") or d.get("name") or "?")
            for d in shard.image_defs
            if (d.get("screen_state_budget") or {}).get("budget_exceeded")
        )
        # The walk itself may have been truncated (step or time budget), and
        # the carried-seed discovery has its own caps: the unified coverage
        # block (hook v11.7+) enumerates every bounded search that hit a
        # limit. A silent truncation is exactly what produced empty
        # composites in the first place — name it.
        _coverage = (shard.meta or {}).get("coverage") or {}
        walk_truncated = bool(
            (shard.meta or {}).get("walk_step_budget_exceeded")
            or (shard.meta or {}).get("walk_time_budget_exceeded")
            or _coverage.get("walk_step_budget_exceeded")
            or _coverage.get("walk_time_budget_exceeded")
            or _coverage.get("carried_total_cap_exceeded")
            or int(_coverage.get("carried_site_cap_hits", 0) or 0) > 0
        )
        # States dropped because a persistent-gated click re-showed a screen
        # whose variables the path never scene-grounded (the headless photo
        # previews). Loud by the same rule as every other truncation: a
        # number nobody sees is a decision nobody made.
        progress_gated_dropped = sum(
            int(d.get("progress_gated_dropped", 0) or 0) for d in shard.image_defs
        )
        # States that are REAL but unrenderable: the walk assigns a dim a
        # value it cannot compute (renpy.random, opaque expressions), so
        # rendering would guess. They are recorded in the manifests with
        # coverage "unresolved" — surfaced here so the count is a decision,
        # not a silent loss.
        unresolved_states_total = sum(
            1
            for d in shard.image_defs
            for s in d.get("states") or []
            if s.get("renderable") is False
        )
        unresolved_tags = sorted(
            {
                str(d.get("tag") or d.get("name") or "?")
                for d in shard.image_defs
                if any(s.get("renderable") is False for s in d.get("states") or [])
            }
        )

        # GUI classification is always recorded; filtering is an explicit
        # mode.  Keep both the applied filter and the full category census so
        # a future mode change can be judged against what was available.
        gui_class_counts: dict[str, int] = {}
        gui_filtered_by_category: dict[str, int] = {}
        for rec in composites:
            gui_meta = rec.metadata.get("gui") or {}
            category = str(gui_meta.get("category") or "unknown")
            gui_class_counts[category] = gui_class_counts.get(category, 0) + 1
            if rec.metadata.get("gui_filtered"):
                gui_filtered_by_category[category] = (
                    gui_filtered_by_category.get(category, 0) + 1
                )
        gui_filtered_states = sum(len(c.states) for c in gui_filtered_recs)
        integrity_summary = summarize_records(records)

        summary = {
            "schema": 2,
            "engine": "runtime",
            # Total grounded states the state budget dropped (never rendered,
            # never in the manifest). A green run with this > 0 is NOT full
            # coverage — raise RENPY_EXPORT_STATE_BUDGET / --introspect-timeout.
            "coverage_truncated_total": sum(
                int(v.get("truncated", 0) or 0) for v in coverage_by_tag.values()
            ),
            # Screens whose state cap cut states off, and screens the screen
            # phase ran out of time on (those have ZERO states).
            "screens_state_capped": screens_state_capped,
            "screens_budget_exceeded": screens_budget_exceeded,
            # The program walk stopped early (step/time budget): the points
            # after the cut-off were never reached.
            "walk_truncated": walk_truncated,
            # The hook's unified coverage block, verbatim: every bounded
            # search that hit a limit, plus informational rejection counts.
            "coverage": _coverage,
            "coverage_partial": bool((shard.meta or {}).get("partial")),
            "walk_steps": (shard.meta or {}).get("walk_steps"),
            "walk_sites": (shard.meta or {}).get("walk_sites"),
            "progress_gated_dropped": progress_gated_dropped,
            "unresolved_states_total": unresolved_states_total,
            "unresolved_states_tags": unresolved_tags,
            "integrity_validator_version": INTEGRITY_VALIDATOR_VERSION,
            "state_integrity": integrity_summary,
            "invalid_unreachable_states": integrity_summary["invalid-unreachable"],
            "invalid_incomplete_states": integrity_summary["invalid-incomplete"],
            "apply_ready": substitution_report["apply_ready"],
            "substitution_status": substitution_report["substitution_status"],
            "substitution": substitution_report,
            # GUI/UI filtering: mode "off" still classifies every composite
            # (metadata["gui"] in composites.json); a non-off mode names the
            # composites it removed and the states they contained.
            "gui_filter": {
                "mode": gui_filter,
                "filtered_composites": len(gui_filtered_recs),
                "filtered_states": gui_filtered_states,
                "by_category": dict(sorted(gui_filtered_by_category.items())),
                "names": sorted(c.name for c in gui_filtered_recs),
            },
            "gui_classification": dict(sorted(gui_class_counts.items())),
            "playthrough": playthrough_info,
            # Strict mode: a requested-but-failed playthrough means the run
            # is NOT a successful complete capture (CLI exits 1).
            "playthrough_strict_failed": _pt_strict_failed,
            "game_folder": str(cfg.game_folder),
            "output_dir": str(cfg.output_dir),
            "report_dir": str(cfg.report_dir),
            "shard": str(result.shard_path),
            "renpy_version": (shard.meta or {}).get("renpy_version"),
            "screen": [
                (shard.meta or {}).get("screen_width"),
                (shard.meta or {}).get("screen_height"),
            ],
            "images_found": len(shard.image_defs),
            "characters_found": len(shard.characters),
            "usage_records": len(shard.usages),
            "composites_rendered": rendered,
            "composites_skipped": skipped,
            "composites_errored": errored,
            "composites_with_usages": len(records) - empty_usages,
            "composites_without_usages": empty_usages,
            "states_with_missing_components": states_with_missing,
            "states_deduplicated": dedup,
            "render_workers": worker_count,
            "render_cache": {
                "directory": str(_rc_root),
                "hits": len(_rc_hits),
                "misses": _rc_misses,
                "copy_through_failures": _rc_copy_failures,
                "stores": _rc_stores,
            },
            # True when the introspection worker hit the subprocess timeout
            # and a partial shard was salvaged: the coverage numbers above
            # describe the partial run, not the full game.
            "introspect_timed_out": bool(result.timed_out),
            "webp_profile": dict(zip(("quality", "effort"), renderer.webp_profile())),
            "coverage_by_tag": coverage_by_tag,
            "timings": timings,
            "manifests": (
                {
                    "characters": str(char_path),
                    "composites": str(comp_path),
                    "scenes": str(scene_path),
                    "summary": str(summary_path),
                    "usage_index": str(usage_path),
                }
                if export_json
                else {}
            ),
        }
        if staged_introspection is not None:
            summary["introspection_reused"] = {
                "reason": "explicitly trusted introspection shard",
                "shard": str(introspection_shard),
                "staged_shard": str(staged_introspection),
            }
        from .storage.pipeline import (
            persist_runtime_run,
            runtime_run_id,
            shard_identity,
        )

        storage_options = {
            "format": fmt,
            "quality": int(quality),
            "effort": int(effort),
            "gui_filter": gui_filter,
            "integrity_validator": INTEGRITY_VALIDATOR_VERSION,
            "playthrough_shards": [
                shard_identity(path)
                for path in progress_bar(
                    sorted(playthrough_shards or (), key=lambda item: str(item)),
                    desc="Hashing witnesses",
                    unit="shard",
                )
            ],
        }
        shard_path = result.shard_path
        if shard_path is None:
            raise ValueError("runtime generation did not produce an introspection shard")
        run_id = runtime_run_id(shard_path, storage_options)
        storage = persist_runtime_run(
            database=cfg.report_dir / "matrix.sqlite",
            run_id=run_id,
            shard_path=shard_path,
            composite_payload=comp_manifest,
            game_folder=cfg.game_folder,
            options=storage_options,
            run_summary=summary,
            playthrough_shards=playthrough_shards or (),
        )
        summary["storage"] = storage
        summary["legacy_substitution"] = substitution_report
        summary["apply_ready"] = storage["apply_ready"]
        summary["substitution_status"] = "ready" if storage["apply_ready"] else "partial"
        summary["substitution"] = storage["matrix"]
        timings["storage_s"] = storage["elapsed_s"]
        summary["association"] = _derive_associations(cfg, run_id, shard.usages)
        timings["total_s"] = round(time.monotonic() - t0, 2)
        if export_json:
            write_json(summary_path, summary)

        success(
            f"Rendered {rendered} states across {len(renderable)} composites "
            f"(skipped {skipped}, errors {errored}, deduped {dedup})."
        )
        if gui_filtered_recs:
            kv(
                "GUI filter",
                f"mode={gui_filter}: {len(gui_filtered_recs)} composites / "
                f"{gui_filtered_states} states kept in the manifest as "
                "'filtered' (not rendered)",
            )
        # A truncated tag means GROUNDED states were dropped: the run is not
        # full coverage even though it exits 0. Say so loudly.
        _trunc_total = sum(
            int(v.get("truncated", 0) or 0) for v in coverage_by_tag.values()
        )
        if _trunc_total:
            worst = sorted(
                coverage_by_tag.items(),
                key=lambda kv: int(kv[1].get("truncated", 0) or 0),
                reverse=True,
            )[:5]
            warning(
                f"Coverage INCOMPLETE: {_trunc_total} grounded states were "
                "truncated by the per-tag state budget (they were never "
                "rendered). Raise RENPY_EXPORT_STATE_BUDGET or "
                "--introspect-timeout. Worst tags: "
                + ", ".join(
                    f"{t}={int(v.get('truncated', 0) or 0)}" for t, v in worst
                )
            )
        if screens_state_capped:
            warning(
                f"Coverage INCOMPLETE: {len(screens_state_capped)} screens hit "
                "the per-screen state cap (more states exist than were kept): "
                + ", ".join(screens_state_capped[:10])
            )
        if screens_budget_exceeded:
            warning(
                f"Coverage INCOMPLETE: the screen phase ran out of its time "
                f"budget; {len(screens_budget_exceeded)} screens were emitted "
                "with zero or partial states: "
                + ", ".join(screens_budget_exceeded[:10])
                + ". Raise --introspect-timeout."
            )
        if walk_truncated:
            # Name the ACTUAL limits that fired: the carried-seed caps
            # (16k total, per-pair site caps) are the ones this game hits
            # on every run — the old message blamed "step or time" and the
            # summary reported zero truncation while the caps silently
            # bounded seed diversity.
            _cov_bits = [
                f"{k}={v}"
                for k, v in (_coverage or {}).items()
                if (isinstance(v, bool) and v) or (isinstance(v, int) and v > 0 and "cap" in k)
            ]
            warning(
                "Coverage INCOMPLETE: bounded search limits were hit ("
                + "; ".join(_cov_bits[:6])
                + "). The program points or seed paths beyond them were "
                "never explored, so some screens are under-covered. "
                "Raise --introspect-timeout (and RENPY_EXPORT_WALK_BUDGET "
                "for the step budget)."
            )
        if progress_gated_dropped:
            # Not a truncation: these states are FICTIONS (a persistent-gated
            # gallery click re-showing a screen whose variables the path
            # never scene-grounded). Reported so the drop is a decision, not
            # a silent loss.
            kv(
                "Progress-gated states dropped",
                f"{progress_gated_dropped} (gallery previews resting on "
                "default-guessed scene variables; see ANALYSIS_REPORT §14.3)",
            )
        if unresolved_states_total:
            kv(
                "Unresolved states (real, unrenderable)",
                f"{unresolved_states_total} across {len(unresolved_tags)} tags: "
                + ", ".join(unresolved_tags[:8])
                + " — diagnosed per state in SQLite (or --export-json review)",
            )
        kv("Composites with usages", f"{len(records) - empty_usages}/{len(records)}")
        kv("SQLite run", f"{run_id} ({storage['lifecycle']})")
        _association = summary.get("association") or {}
        if _association.get("ok"):
            derived = _association.get("derived") or {}
            kv(
                "Character associations",
                f"{_association.get('composite_character_links', 0)} links / "
                f"{derived.get('definitions_associated', 0)} definitions "
                f"(verified {derived.get('verified_links', 0)}, grounded "
                f"{derived.get('grounded_links', 0)}, inferred "
                f"{derived.get('inferred_links', 0)}, manual "
                f"{derived.get('manual_links', 0)}, reviews "
                f"{_association.get('review_open', 0)})",
            )
        else:
            warning(
                "Character association derivation failed: "
                + str(_association.get("error"))
            )
        kv("SQLite database", str(cfg.report_dir / "matrix.sqlite"))
        if export_json:
            kv("Characters manifest", str(char_path))
            kv("Composites manifest", str(comp_path))
            kv("Scenes manifest", str(scene_path))
            kv("Unresolved review", str(review_path))
        for stage, secs in timings.items():
            kv(f"Timing {stage}", f"{secs:.2f}s")
        return summary

    RENDER_CACHE_VERSION = 5

    def _render_cache_key(
        self,
        fmt: str,
        quality: int,
        effort: int,
        layer_paths: list[str],
        placements: tuple,
        integrity_verdict: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Content key for one rendered state: the ordered placements, the
        layer FILES' identities (path, size, mtime), the output profile, the
        cache version, the renderer logic version + encoder identity, and
        the integrity_validator/verdict. None when any layer file is
        missing."""
        import hashlib

        # Layer files are static during a run and repeat across a sprite's
        # states — stat each unique layer once (the old per-state stat cost
        # ~37k os.stat calls on the production corpus).
        ident = []
        for lp in layer_paths:
            stat = self._layer_stats.get(lp)
            if stat is None:
                try:
                    st = os.stat(lp)
                except OSError:
                    return None
                stat = [lp, st.st_size, st.st_mtime_ns]
                self._layer_stats[lp] = stat
            ident.append(stat)
        payload = {
            "v": self.RENDER_CACHE_VERSION,
            "integrity_validator": INTEGRITY_VALIDATOR_VERSION,
            "integrity_verdict": dict(integrity_verdict or {}),
            "fmt": fmt,
            "q": quality,
            "e": effort,
            # Compositing semantics and encoder identity: a cache entry is
            # only valid for the exact renderer that produced it.
            "renderer": renderer.RENDERER_LOGIC_VERSION,
            "encoder": renderer.encode_backend(),
            "layers": sorted(ident),
            "placements": [list(p) for p in placements],
        }
        import json as _json

        return hashlib.sha256(
            _json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest()[:32]

    def _build_sprite_task(
        self, rec: Any, fmt: str, quality: int, effort: int,
    ) -> dict[str, Any]:
        """Build a picklable per-sprite render task (unique layers + states)."""
        from .renderer import _is_image_file

        layers: list[str] = []
        layer_index: dict[str, int] = {}
        states: list[tuple[str, list[tuple[int, int, int, int, bool, bool, float | None, float | None, tuple[int, int, int, int] | None, float | None, float | None, float | None]]]] = []
        fingerprints: list[tuple | None] = []
        render_cache_keys: list[str | None] = []
        suffixes: list[str] = []
        missing: list[tuple[int, str]] = []
        skipped_components: list[tuple[int, str]] = []

        # Strip quotes too: playthrough dynamic tags carry the raw
        # expression (`show image "…"`), and a quote in the filename is
        # an illegal path on Windows (libvips failed to open for write).
        safe_name = _safe_output_name(rec)
        out_dir = self.config.output_dir / (rec.character or "shared")
        for state_idx, state in enumerate(rec.states):
            # The suffix is used verbatim: an EMPTY suffix must keep naming
            # the base file `<tag>.webp` (the parity gate and downstream
            # substitution both look it up by tag).
            out_path = out_dir / f"{safe_name}{state.suffix}.{fmt}"
            if len(str(out_path)) > 240:
                # Windows MAX_PATH guard: a long cumulative attribute set
                # must never produce an un-writable path. Keep the head and
                # disambiguate with the state index.
                head_limit = max(0, 220 - len(safe_name) - len(fmt) - 12)
                head = (state.suffix or "")[:head_limit]
                out_path = out_dir / f"{safe_name}{head}__s{state_idx}.{fmt}"
            if not is_render_eligible(state.state):
                # Keep positional alignment for manifest recording, but do not
                # resolve assets, create cache identity, or enter dedupe.
                states.append((str(out_path), []))
                fingerprints.append(None)
                render_cache_keys.append(None)
                suffixes.append(state.suffix or "__base")
                continue
            ordered = sorted(state.components, key=lambda c: c.zorder)
            placements: list[tuple[int, int, int, int, bool, bool, float | None, float | None, tuple[int, int, int, int] | None, float | None, float | None, float | None]] = []
            for comp in ordered:
                if comp.kind not in ("file", "image") or not _is_image_file(comp.source):
                    # Non-renderable component (Solid/Text/Frame/colour or an
                    # unresolvable image reference). Record it — a silent
                    # drop would under-report what the composite shows.
                    skipped_components.append((state_idx, f"{comp.kind}:{comp.source}"))
                    continue
                if comp.transform:
                    # The hook flattens a transform's position effects into
                    # x/y/anchors, but any RESIDUAL transform (rotate, blur,
                    # custom ATL) cannot be applied by the renderer. Drawing
                    # the layer without it would fabricate pixels the game
                    # does not show — skip it and record why. (No component
                    # in the production corpus carries a residual transform;
                    # this is the honest path if one ever does.)
                    skipped_components.append(
                        (state_idx, f"transform:{comp.transform}:{comp.source}")
                    )
                    continue
                pth = resolve_component_path(comp.source, self.config.game_folder)
                if pth is None:
                    missing.append((state_idx, comp.source))
                    continue
                key = str(pth)
                if key not in layer_index:
                    layer_index[key] = len(layers)
                    layers.append(key)
                placements.append(
                    (
                        layer_index[key],
                        comp.zorder,
                        comp.x,
                        comp.y,
                        comp.flip_x,
                        comp.flip_y,
                        comp.alpha,
                        comp.zoom,
                        comp.crop,
                        comp.xanchor,
                        comp.yanchor,
                        # zoom_y reached ComponentRef and the renderer's
                        # prep/composite path, but was dropped HERE: a
                        # component with zoom_y != zoom rendered with
                        # square zoom.
                        comp.zoom_y,
                    )
                )
            # Drop duplicate placements (same file, position and transforms)
            # only when OPAQUE: a translucent layer drawn twice double-blends,
            # so its repeat changes pixels and must render (the visual
            # fingerprint retains translucent repeats for the same reason).
            seen: set[tuple] = set()
            deduped: list[tuple] = []
            for p in placements:
                if p in seen and (p[6] is None or float(p[6]) >= 1.0):
                    continue
                seen.add(p)
                deduped.append(p)
            states.append((str(out_path), deduped))
            # Content fingerprint: the same placements over the same layer
            # FILES render byte-identical output. The fingerprint must carry
            # the resolved layer PATHS, not the per-task layer indices —
            # indices collide across sprites (layer 0 of dndXS8 is not layer
            # 0 of haXS2Blow) and merged unrelated composites.
            fingerprints.append(
                tuple((layers[p[0]], *p[1:]) for p in deduped) if deduped else None
            )
            # Render-cache key: only for states that would actually render.
            _rck = None
            missing_for_state = any(index == state_idx for index, _source in missing)
            if deduped and not missing_for_state:
                cache_integrity = dict(state.state.get("integrity") or {})
                if state.state.get("standalone"):
                    cache_integrity["standalone"] = state.state["standalone"]
                cache_placements = tuple(
                    (layers[p[0]], *p[1:]) for p in deduped
                )
                _rck = self._render_cache_key(
                    fmt,
                    quality,
                    effort,
                    [layers[p[0]] for p in deduped],
                    cache_placements,
                    cache_integrity,
                )
            render_cache_keys.append(_rck)
            suffixes.append(state.suffix or "__base")
        return {
            "name": rec.name,
            "layers": layers,
            "states": states,
            "fingerprints": fingerprints,
            "render_cache_keys": render_cache_keys,
            "suffixes": suffixes,
            "missing": missing,
            "skipped_components": skipped_components,
            "character": rec.character,
        }

    def _record_state(
        self,
        rec: Any,
        state: RuntimeState,
        rr: Any,
        records: list[dict[str, Any]],
        records_by_id: dict[str, dict[str, Any]],
    ) -> None:
        """Append/merge a rendered-state entry into the runtime manifest records."""
        state_metadata = dict(state.state)
        if getattr(rr, "origin_x", 0) or getattr(rr, "origin_y", 0):
            state_metadata["render_origin"] = {
                "x": int(rr.origin_x),
                "y": int(rr.origin_y),
            }
        entry = {
            "suffix": state.suffix or "__base",
            "state": state_metadata,
            "status": rr.status,
            "error": rr.error,
            "output_path": (
                str(rr.output_path).replace("\\", "/") if rr.output_path is not None else None
            ),
            "rendered_components": rr.rendered_components or [],
        }
        if state.state.get("coverage") == "playthrough":
            entry["components"] = [asdict(component) for component in state.components]
        if rr.skipped_components:
            entry["skipped_components"] = rr.skipped_components
        if rr.duplicate_of:
            entry["duplicate_of"] = rr.duplicate_of
        # O(1) merge by composite identity — the previous linear scan over
        # the accumulating records list made the record loop O(states ×
        # composites).
        existing = records_by_id.get(rec.identity)
        if existing is not None:
            existing["states"].append(entry)
            if rr.status == "rendered" and existing.get("output_path") is None:
                existing["output_path"] = entry["output_path"]
            if rr.status == "rendered" and rr.error:
                existing["missing_components"] = rr.error
            return
        record = {
            "name": rec.name,
            "composite_id": rec.identity,
            "tag": rec.tag,
            "kind": rec.kind,
            "character": rec.character,
            "output_path": entry["output_path"] if rr.status == "rendered" else None,
            "components": rec.components,
            "usages": rec.usages,
            "states": [entry],
            "missing_components": rr.error if (rr.status == "rendered" and rr.error) else None,
            "metadata": rec.metadata,
        }
        records.append(record)
        records_by_id[rec.identity] = record

    def _run_static(
        self,
        *,
        runtime_probe: bool = False,
        output_format: str = "webp",
        clean: bool = False,
        gui_filter: str = "off",
    ) -> dict[str, Any]:
        cfg = self.config
        fmt = output_format.lower().lstrip(".")
        if fmt not in {"png", "webp"}:
            raise ValueError("output_format must be png or webp")
        if clean:
            self._clean_outputs()
        rule("Composite generation")
        kv("Game folder", str(cfg.game_folder))
        kv("Output dir", str(cfg.output_dir))
        kv("Report dir", str(cfg.report_dir))
        kv("Clean", str(clean))
        kv("Format", fmt)

        script_paths = self._script_paths()
        active = set(self.config.active_script_set)
        info(f"Parsing {len(script_paths)} scripts ({len(active)} active root scripts in config)...")
        parsed = parse_scripts(script_paths, game_root=cfg.game_folder)
        usages_by_tag = build_usage_index(parsed.usages)

        runtime_info: dict[str, Any] = {"ok": False, "skipped": not runtime_probe}
        if runtime_probe:
            info("Running optional runtime probe...")
            runtime_info = probe_runtime(cfg)

        # Character association: image_tag -> display name/variable
        char_by_tag: dict[str, str] = {}
        for c in parsed.characters:
            if c.image_tag:
                char_by_tag[c.image_tag] = c.display_name or c.variable

        image_by_name = {img.name: img for img in parsed.images}
        records: list[CompositeRecord] = []
        planned: list[tuple[CompositeRecord, ImageDef, list[Any]]] = []
        rendered = skipped = errored = 0
        for img in parsed.images:
            tag = img.name.strip().split()[0]
            character = char_by_tag.get(tag)
            rel_source = img.source_file.replace("\\", "/")
            resolved_components = self._resolve_image_refs(img.components, image_by_name, depth=0)
            variants = self._plan_variants(img, resolved_components, usages_by_tag.get(tag, []))
            rec = CompositeRecord(
                name=img.name,
                kind=img.kind,
                source_file=rel_source,
                line=img.line,
                components=[asdict(c) for c in resolved_components],
                usages=usages_by_tag.get(tag, []),
                character=character,
                metadata={
                    "attributes": img.attributes,
                    "groups": img.groups,
                    "conditions": img.conditions,
                    "variants": img.variants,
                    "raw": img.raw[:4000],
                    "source_in_active_script_set": rel_source in active,
                    "resolved_component_count": len(resolved_components),
                    "planned_variants": len(variants),
                    "renderable": True,
                },
            )
            verdict = classify_and_filter(
                name=img.name,
                kind=img.kind,
                defined_at={"file": rel_source, "line": img.line},
                sources=[c.source for c in resolved_components],
                action_classes=(),
                mode=gui_filter,
            )
            # The static fallback has no action evidence, no config-declared
            # screen names and no component stripping: the same --gui-filter
            # classifies LESS here than in the runtime pipeline. Recorded so
            # a reader of the manifest knows why the two disagree.
            rec.metadata["gui"] = dict(verdict.as_dict(), mode=gui_filter)
            rec.metadata["gui_evidence"] = "static (no action_classes, no config screen names)"
            if verdict.filtered:
                rec.metadata["gui_filtered"] = True
                rec.status = "filtered"
                rec.error = (
                    f"gui-filtered[{verdict.category}]: {verdict.reason}"
                )
            records.append(rec)
            planned.append((rec, img, variants))

        # Consumption closure before ANY render work, mirroring the runtime
        # pipeline: a composite the scripts can never display and no used
        # composite includes would never be consumed by a script rewrite,
        # so rendering it would emit an orphan output. Static display/screen
        # statements count as consumption even when the walk never ran.
        if not cfg.render_unused:
            consumed = consumption_names(script_paths)
            unused_pruned = _prune_unused_composites(records, consumed)
            if unused_pruned:
                kv("Unused composites skipped", str(unused_pruned))

        for rec, img, variants in planned:
            if rec.metadata.get("gui_filtered"):
                skipped += 1
                continue
            if not rec.metadata.get("renderable", True):
                rec.status = "skipped"
                rec.error = _skip_reason(rec.metadata)
                skipped += 1
                continue
            out_dir = cfg.output_dir / (rec.character or "shared")
            rendered_variants: list[dict[str, Any]] = []
            any_rendered = False
            first_out: str | None = None
            for vname, vcomponents, vstate in variants:
                render_img = ImageDef(
                    name=f"{img.name}{vname}",
                    kind=img.kind,
                    source_file=img.source_file,
                    line=img.line,
                    raw=img.raw,
                    components=vcomponents,
                    attributes=img.attributes,
                    groups=img.groups,
                    conditions=img.conditions,
                    variants=img.variants,
                    tags=img.tags,
                    metadata=img.metadata,
                )
                render_img._output_ext = fmt  # type: ignore[attr-defined]
                rr = render_image_def(render_img, cfg.game_folder, out_dir)
                entry: dict[str, Any] = {
                    "variant": vname or "base",
                    "state": vstate,
                    "status": rr.status,
                    "error": rr.error,
                }
                if rr.status == "rendered" and rr.output_path is not None:
                    outp = (
                        str(rr.output_path.resolve().relative_to(cfg.project_root)).replace("\\", "/")
                        if rr.output_path.is_relative_to(cfg.project_root)
                        else str(rr.output_path)
                    )
                    entry["output_path"] = outp
                    entry["rendered_components"] = rr.rendered_components or []
                    any_rendered = True
                    if first_out is None:
                        first_out = outp
                rendered_variants.append(entry)
            rec.metadata["rendered_variants"] = rendered_variants
            if any_rendered:
                rec.status = "rendered"
                rec.output_path = first_out
                miss = [v.get("error") for v in rendered_variants if v.get("status") == "rendered" and v.get("error")]
                if miss:
                    rec.error = "; ".join([m for m in miss if m][:3])
                    rec.metadata["has_missing_components"] = True
                rendered += 1
            else:
                errs = [v.get("error") for v in rendered_variants if v.get("status") == "error"]
                if errs:
                    rec.status = "error"
                    rec.error = "; ".join([e for e in errs if e][:3])
                    errored += 1
                else:
                    rec.status = "skipped"
                    rec.error = rendered_variants[0].get("error") if rendered_variants else "no variants"
                    skipped += 1

        char_manifest = build_character_manifest(parsed.characters, parsed.images, parsed.usages)
        comp_manifest = build_composite_manifest(records)

        cfg.report_dir.mkdir(parents=True, exist_ok=True)
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        char_path = cfg.report_dir / "characters.json"
        comp_path = cfg.report_dir / "composites.json"
        scene_path = cfg.report_dir / "scenes.json"
        summary_path = cfg.report_dir / "summary.json"

        # enrich character manifest with composite records
        comps_by_tag: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            tag = r.name.strip().split()[0]
            comps_by_tag.setdefault(tag, []).append({"name": r.name, "kind": r.kind, "status": r.status, "output_path": r.output_path})
        for c in char_manifest["characters"]:
            tag = c.get("image_tag")
            c["composite_records"] = comps_by_tag.get(tag, []) if tag else []

        scene_manifest = self._build_scene_associations(parsed, char_manifest)

        write_json(char_path, char_manifest)
        write_json(comp_path, comp_manifest)
        write_json(scene_path, scene_manifest)

        gui_filtered_records = [
            r for r in records if (r.metadata or {}).get("gui_filtered")
        ]
        summary = {
            "schema": 1,
            "engine": "static",
            "gui_filter": {
                "mode": gui_filter,
                "filtered_composites": len(gui_filtered_records),
                "names": sorted(r.name for r in gui_filtered_records),
            },
            "game_folder": str(cfg.game_folder),
            "output_dir": str(cfg.output_dir),
            "report_dir": str(cfg.report_dir),
            "scripts_parsed": len(script_paths),
            "images_found": len(parsed.images),
            "characters_found": len(parsed.characters),
            "composites_rendered": rendered,
            "composites_skipped": skipped,
            "composites_errored": errored,
            "runtime_probe": runtime_info,
            "manifests": {
                "characters": str(char_path),
                "composites": str(comp_path),
                "scenes": str(scene_path),
                "summary": str(summary_path),
            },
        }
        write_json(summary_path, summary)

        success(f"Rendered {rendered} composites, skipped {skipped}, errors {errored}.")
        kv("Characters manifest", str(char_path))
        kv("Composites manifest", str(comp_path))
        kv("Scenes manifest", str(scene_path))
        return summary

    def _build_scene_associations(self, parsed, char_manifest: dict[str, Any]) -> dict[str, Any]:
        # Heuristic: track current scene/background by show/scene statements and
        # associate speakers seen while that scene is active.
        var_to_char: dict[str, dict[str, Any]] = {}
        for c in char_manifest.get("characters", []):
            for v in c.get("speaker_variables", []):
                var_to_char[v] = c
            v = c.get("variable")
            if v:
                var_to_char[v] = c

        scenes: dict[str, dict[str, Any]] = {}
        current_scene: str | None = None
        for u in parsed.usages:
            if u.statement in ("scene", "show"):
                # treat backgrounds/scenes as scene anchors; simple heuristic: names containing bg/scene or statement==scene
                name = u.composite_name
                if u.statement == "scene" or name.lower().startswith(("bg", "scene", "bgs/")):
                    current_scene = name
                    rec = scenes.setdefault(name, {
                        "name": name,
                        "source_file": u.source_file,
                        "line": u.line,
                        "speakers": set(),
                        "speaker_variables": set(),
                        "characters": set(),
                        "usages": 0,
                    })
                    rec["usages"] += 1
                continue
            if u.statement == "dialogue" and u.speaker:
                if current_scene is None:
                    continue
                rec = scenes.setdefault(current_scene, {
                    "name": current_scene,
                    "source_file": u.source_file,
                    "line": u.line,
                    "speakers": set(),
                    "speaker_variables": set(),
                    "characters": set(),
                    "usages": 0,
                })
                rec["speaker_variables"].add(u.speaker)
                ch = var_to_char.get(u.speaker)
                if ch:
                    rec["characters"].add(ch.get("display_name") or ch.get("variable"))
                    rec["speakers"].add(ch.get("display_name") or u.speaker)
                else:
                    rec["speakers"].add(u.speaker)

        out = []
        for name, rec in scenes.items():
            out.append({
                "name": rec["name"],
                "source_file": rec["source_file"],
                "line": rec["line"],
                "usages": rec["usages"],
                "speaker_variables": sorted(rec["speaker_variables"]),
                "speakers": sorted(rec["speakers"]),
                "characters": sorted(rec["characters"]),
            })
        out.sort(key=lambda r: (r["source_file"], r["line"], r["name"]))
        return {"schema": 1, "scenes": out}
