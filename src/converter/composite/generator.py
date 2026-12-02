"""Composite generation orchestration.

Two pipelines:

- **static** (``mode="static"``): best-effort script parsing + composition.
- **runtime** (``mode="both"``): Ren'Py-authoritative. Introspects the staged
  runtime (Mode 1), merges the shard into render plans, renders with
  pyvips/WebP, and writes schema-2 manifests with real script usages. Falls
  back to the static pipeline when introspection is unavailable.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cli import info, kv, loading, progress_bar, rule, success, warning

from . import renderer
from .config import CompositeConfig, load_composite_config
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
    run_playthrough,
)
from .renderer import (
    WEBP_EFFORT,
    WEBP_QUALITY,
    RenderResult,
    build_file_index,
    render_image_def,
    resolve_component_path,
)
from .runtime_export import DEFAULT_TIMEOUT_S, run_introspection
from .runtime_probe import probe_runtime


class CompositeGenerator:
    def __init__(self, config: CompositeConfig):
        self.config = config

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
        max_interactions: int = DEFAULT_MAX_INTERACTIONS,
        playthrough_timeout: float = DEFAULT_PLAYTHROUGH_TIMEOUT_S,
        quality: int = WEBP_QUALITY,
        effort: int = WEBP_EFFORT,
        enumerate_unobserved: bool = False,
        bench: int = 0,
    ) -> dict[str, Any]:
        """Generate composites.

        ``mode="both"`` runs the runtime pipeline (introspect → merge →
        playthrough capture → render → manifests) and falls back to the static
        pipeline when the runtime worker is unavailable. ``mode="static"``
        runs the static pipeline only.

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

        ``enumerate_unobserved`` opts into P0.8 items 2+4 (per-group
        singletons + pairwise group sweeps tagged
        "unobserved-constructible"). These combinations are NOT produced by
        any execution path, so they are excluded from the default
        script-grounded enumeration.

        ``bench`` renders only the N heaviest sprites with per-stage timing
        (decode/composite+encode per state) instead of a full run.
        """
        if mode == "both":
            summary = self._run_runtime(
                output_format=output_format,
                clean=clean,
                introspect_timeout=introspect_timeout,
                workers=workers,
                playthrough=playthrough,
                max_interactions=max_interactions,
                playthrough_timeout=playthrough_timeout,
                quality=quality,
                effort=effort,
                enumerate_unobserved=enumerate_unobserved,
                bench=bench,
            )
            if summary.get("engine") == "runtime":
                return summary
            warning("Runtime introspection failed; falling back to the static pipeline.")
        return self._run_static(runtime_probe=runtime_probe, output_format=output_format, clean=clean)

    def _run_runtime(
        self,
        *,
        output_format: str = "webp",
        clean: bool = False,
        introspect_timeout: float = DEFAULT_TIMEOUT_S,
        workers: int = 8,
        playthrough: bool = False,
        max_interactions: int = DEFAULT_MAX_INTERACTIONS,
        playthrough_timeout: float = DEFAULT_PLAYTHROUGH_TIMEOUT_S,
        quality: int = WEBP_QUALITY,
        effort: int = WEBP_EFFORT,
        enumerate_unobserved: bool = False,
        bench: int = 0,
    ) -> dict[str, Any]:
        cfg = self.config
        fmt = output_format.lower().lstrip(".")
        if fmt not in {"png", "webp"}:
            raise ValueError("output_format must be png or webp")
        if clean:
            self._clean_outputs()

        # P1.2: fast WebP profile defaults, tunable per run.
        renderer.WEBP_QUALITY = int(quality)
        renderer.WEBP_EFFORT = int(effort)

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

        timings: dict[str, float] = {}
        t0 = time.monotonic()

        shard_dir = cfg.report_dir / "shards"
        with loading("Running Ren'Py runtime introspection (headless worker)"):
            result = run_introspection(
                cfg,
                shard_dir,
                timeout=introspect_timeout,
                enumerate_unobserved=enumerate_unobserved,
            )
        timings["introspect_s"] = round(time.monotonic() - t0, 2)
        if not result.ok or result.shard_path is None:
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

        kv("Shard", str(result.shard_path))
        for rtype in ("image_def", "usage", "character", "error"):
            kv(f"  {rtype}", str(result.record_counts.get(rtype, 0)))

        merge_t0 = time.monotonic()
        shard = load_shard(result.shard_path)
        composites, tag_summaries = plan_composites(shard)
        timings["merge_s"] = round(time.monotonic() - merge_t0, 2)

        playthrough_info: dict[str, Any] = {"enabled": bool(playthrough)}
        if playthrough:
            pt_t0 = time.monotonic()
            with loading("Running playthrough capture (headless, fast-skip)"):
                pt = run_playthrough(
                    cfg,
                    cfg.report_dir / "shards",
                    max_interactions=max_interactions,
                    timeout=playthrough_timeout,
                )
            timings["playthrough_s"] = round(time.monotonic() - pt_t0, 2)
            if pt.ok and pt.shard_path is not None:
                pt_states, _pt_meta, _pt_errors = read_playthrough_shard(pt.shard_path)
                added = merge_playthrough_states(composites, pt_states)
                playthrough_info = {
                    "enabled": True,
                    "ok": True,
                    "done_reason": pt.done_reason,
                    "interactions": pt.interactions,
                    "states": pt.states,
                    "added": added,
                }
                kv("Playthrough states added", str(added))
            else:
                playthrough_info.update(
                    {
                        "ok": False,
                        "done_reason": pt.done_reason,
                        "timed_out": pt.timed_out,
                        "returncode": pt.returncode,
                    }
                )
                warning(
                    f"Playthrough capture did not complete ({pt.done_reason or 'no states'}); "
                    "continuing with static states."
                )

        renderable = [c for c in composites if c.metadata.get("renderable")]
        total_states = sum(len(c.states) for c in renderable)
        kv("Renderable composites", str(len(renderable)))
        kv("States to render", str(total_states))

        # Per-sprite tasks: decode each unique layer ONCE, then composite every
        # state of that sprite from memory (see renderer.render_sprite_task).
        file_index = build_file_index(cfg.game_folder)
        sprite_tasks: list[dict[str, Any]] = []
        sprite_recs: list[Any] = []
        for rec in renderable:
            sprite_tasks.append(self._build_sprite_task(rec, fmt, file_index))
            sprite_recs.append(rec)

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
                "webp_profile": {"quality": renderer.WEBP_QUALITY, "effort": renderer.WEBP_EFFORT},
                "workers": 1,
            }

        render_t0 = time.monotonic()
        records: list[dict[str, Any]] = []
        rendered = skipped = errored = 0
        states_with_missing = 0

        worker_count = max(1, min(int(workers), len(sprite_tasks) or 1))
        kv("Render workers", str(worker_count))
        # P1.3 chunking: split big sprites into ~24-state work items. The
        # bench showed decode is only ~2s/sprite while compositing+encode is
        # ~0.7s/state, so a 390-state sprite was a 270s single-worker
        # critical path; chunks keep the pool busy and cut wall time.
        chunk_size = 24
        work_items: list[tuple[int, int, int]] = []  # (sprite_idx, start, end)
        for i, t in enumerate(sprite_tasks):
            n_states = len(t["states"])
            if n_states <= chunk_size * 2:
                work_items.append((i, 0, n_states))
            else:
                for s in range(0, n_states, chunk_size):
                    work_items.append((i, s, min(n_states, s + chunk_size)))
        completed_results: dict[int, dict[int, dict[str, Any]]] = {}
        if worker_count > 1:
            # Children inherit the env at spawn; the initializer re-asserts it.
            os.environ["VIPS_CONCURRENCY"] = "1"
            with ProcessPoolExecutor(
                max_workers=worker_count, initializer=renderer._configure_worker
            ) as pool:
                futures = {
                    pool.submit(
                        renderer.render_sprite_task,
                        sprite_tasks[si],
                        start,
                        end,
                    ): si
                    for si, start, end in work_items
                }
                with progress_bar(total=len(futures), desc="Rendering", unit="chunk") as bar:
                    for fut in as_completed(futures):
                        sprite_i = futures[fut]
                        bucket = completed_results.setdefault(sprite_i, {})
                        for res in fut.result():
                            bucket[int(res["index"])] = res
                        bar.update(1)
        else:
            renderer._configure_worker()
            for si, start, end in progress_bar(
                work_items, desc="Rendering", unit="chunk"
            ):
                bucket = completed_results.setdefault(si, {})
                for res in renderer.render_sprite_task(sprite_tasks[si], start, end):
                    bucket[int(res["index"])] = res

        for sprite_i, rec in enumerate(sprite_recs):
            bucket = completed_results.get(sprite_i, {})
            for state_idx, state in enumerate(rec.states):
                res = bucket.get(
                    state_idx,
                    {
                        "output_path": None,
                        "status": "error",
                        "error": "missing chunk result",
                        "rendered_components": [],
                    },
                )
                rr = RenderResult(
                    output_path=Path(res["output_path"]) if res["output_path"] else None,
                    status=res["status"],
                    error=res["error"],
                    rendered_components=res["rendered_components"] or None,
                )
                if rr.status == "rendered":
                    rendered += 1
                    if rr.error:
                        states_with_missing += 1
                elif rr.status == "error":
                    errored += 1
                else:
                    skipped += 1
                self._record_state(rec, state, rr, records)

        # Non-renderable defs (every condition false under game defaults —
        # the runtime truth is that nothing shows) stay in the manifest as
        # skipped rather than vanishing.
        for rec in composites:
            if rec.metadata.get("renderable"):
                continue
            skipped += 1
            records.append(
                {
                    "name": rec.name,
                    "tag": rec.tag,
                    "kind": rec.kind,
                    "character": rec.character,
                    "output_path": None,
                    "components": rec.components,
                    "usages": rec.usages,
                    "states": [
                        {
                            "suffix": "__base",
                            "state": {"kind": rec.kind, "coverage": "runtime-resolved"},
                            "status": "skipped",
                            "error": (
                                "default state resolves to no visible layers "
                                "(all conditions false under game defaults)"
                            ),
                            "output_path": None,
                            "rendered_components": [],
                        }
                    ],
                    "missing_components": None,
                    "metadata": rec.metadata,
                }
            )
        records.sort(key=lambda r: str(r["name"]))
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
        write_json(char_path, char_manifest)
        write_json(comp_path, comp_manifest)
        write_json(scene_path, scene_manifest)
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
                    "missing_assets": 0,
                },
            )
            meta_r = r.get("metadata") or {}
            if meta_r.get("renderable"):
                row["planned_states"] += len(r.get("states") or [])
                for st_entry in r.get("states") or []:
                    st_meta = st_entry.get("state") or {}
                    if st_meta.get("coverage") == "partial":
                        row["partial"] += 1
                    if st_entry.get("status") == "rendered":
                        row["rendered"] += 1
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
                coverage_by_tag[tag]["truncated"] = int(
                    budget.get("attr_sets_truncated", 0) or 0
                ) + int(budget.get("site_states_truncated", 0) or 0) + int(
                    budget.get("combos_truncated", 0) or 0
                )
                coverage_by_tag[tag]["deduped"] = int(
                    budget.get("attr_sets_in", 0) or 0
                ) - int(budget.get("attr_sets_planned", 0) or 0)

        summary = {
            "schema": 2,
            "engine": "runtime",
            "playthrough": playthrough_info,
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
            "render_workers": worker_count,
            "webp_profile": {"quality": renderer.WEBP_QUALITY, "effort": renderer.WEBP_EFFORT},
            "coverage_by_tag": coverage_by_tag,
            "timings": timings,
            "manifests": {
                "characters": str(char_path),
                "composites": str(comp_path),
                "scenes": str(scene_path),
                "summary": str(summary_path),
            },
        }
        write_json(summary_path, summary)

        success(
            f"Rendered {rendered} states across {len(renderable)} composites "
            f"(skipped {skipped}, errors {errored})."
        )
        kv("Composites with usages", f"{len(records) - empty_usages}/{len(records)}")
        kv("Characters manifest", str(char_path))
        kv("Composites manifest", str(comp_path))
        kv("Scenes manifest", str(scene_path))
        for stage, secs in timings.items():
            kv(f"Timing {stage}", f"{secs:.2f}s")
        return summary

    def _build_sprite_task(
        self, rec: Any, fmt: str, file_index: dict[str, list[Path]]
    ) -> dict[str, Any]:
        """Build a picklable per-sprite render task (unique layers + states)."""
        from .renderer import _is_image_file

        layers: list[str] = []
        layer_index: dict[str, int] = {}
        states: list[tuple[str, list[tuple[int, int, int, int, bool, bool, float | None, float | None, tuple[int, int, int, int] | None]]]] = []
        missing: list[tuple[int, str]] = []

        safe_name = rec.name.replace("/", "__").replace(" ", "_")
        out_dir = self.config.output_dir / (rec.character or "shared")
        for state_idx, state in enumerate(rec.states):
            out_path = out_dir / f"{safe_name}{state.suffix}.{fmt}"
            ordered = sorted(state.components, key=lambda c: c.zorder)
            placements: list[tuple[int, int, int, int, bool, bool, float | None, float | None, tuple[int, int, int, int] | None]] = []
            for comp in ordered:
                if comp.kind not in ("file", "image") or not _is_image_file(comp.source):
                    continue
                pth = resolve_component_path(comp.source, self.config.game_folder, file_index=file_index)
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
                    )
                )
            # Drop duplicate placements (same file, position and transforms).
            seen: set[tuple] = set()
            deduped: list[tuple] = []
            for p in placements:
                if p in seen:
                    continue
                seen.add(p)
                deduped.append(p)
            states.append((str(out_path), deduped))
        return {
            "name": rec.name,
            "layers": layers,
            "states": states,
            "missing": missing,
            "character": rec.character,
        }

    def _record_state(
        self,
        rec: Any,
        state: RuntimeState,
        rr: Any,
        records: list[dict[str, Any]],
    ) -> None:
        """Append/merge a rendered-state entry into the runtime manifest records."""
        entry = {
            "suffix": state.suffix or "__base",
            "state": state.state,
            "status": rr.status,
            "error": rr.error,
            "output_path": (
                str(rr.output_path).replace("\\", "/") if rr.output_path is not None else None
            ),
            "rendered_components": rr.rendered_components or [],
        }
        for existing in records:
            if existing["name"] == rec.name:
                existing["states"].append(entry)
                if rr.status == "rendered" and existing.get("output_path") is None:
                    existing["output_path"] = entry["output_path"]
                if rr.status == "rendered" and rr.error:
                    existing["missing_components"] = rr.error
                return
        records.append(
            {
                "name": rec.name,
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
        )

    def _run_static(self, *, runtime_probe: bool = False, output_format: str = "webp", clean: bool = False) -> dict[str, Any]:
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
        file_index = build_file_index(cfg.game_folder)
        records: list[CompositeRecord] = []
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
                },
            )
            out_dir = cfg.output_dir / (character or "shared")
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
                rr = render_image_def(render_img, cfg.game_folder, out_dir, file_index=file_index)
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
            records.append(rec)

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

        summary = {
            "schema": 1,
            "engine": "static",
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
