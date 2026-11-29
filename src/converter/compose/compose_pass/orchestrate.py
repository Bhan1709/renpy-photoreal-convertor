"""Runtime-backed compose orchestration.

The orchestrator is the only place that combines candidate generation, the
Ren'Py runtime probe, recipe construction, rendering, and publication.  Dry
runs never launch the runtime: they only discover candidates and inspect the
existing render cache.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from PIL import Image

from ...utility.atomic import (
    AtomicWriteError,
    atomic_write_bytes_files,
    atomic_write_json,
)
from ...utility.immutability import JsonValue, thaw_json
from ..config import GameConfig
from ..errors import ComposeError, RenderError
from ..manifest import load_runtime_manifest, write_runtime_manifest
from ..reachability import collect_store_defaults, generate_candidates
from ..recipes import build_recipe_records, generated_declaration_text
from ..render.guards import normalize_source_path
from ..render.hashes import decoded_alpha_canonical_hash, decoded_pixel_hash
from ..render.pillow import render_pillow
from ..render.renpy_renderer import render_renpy, validate_runtime_proof
from ..runtime_manifest.schema import CandidateRecord, RecipeRecord, RuntimeManifest
from ..runtime_probe import PROBE_PROGRESS_TOTAL, ProbeRequest, run_probe
from .verify import verify_runtime_manifest

ComposeProgress = Callable[[str, int, int], None]
"""Callback receiving ``(stage, completed, total)`` during one compose run."""


def _print_stage_start(label: str) -> None:
    """Mark the beginning of a long-running stage in redirected output."""

    print(f"[timing] {label}: started", flush=True)


def _print_elapsed(label: str, started: float) -> None:
    """Print stage timing even when the CLI progress bar is suppressed.

    Redirected output is not a TTY, so Rich hides the progress display.  The
    timings still need to be visible in the captured log to diagnose long
    probe and render phases.
    """

    print(f"[timing] {label}: {time.monotonic() - started:.2f}s", flush=True)


@dataclass(frozen=True)
class DryRunReport:
    """The probe-free result of candidate discovery and cache inspection."""

    candidates: tuple[CandidateRecord, ...]
    cached_stacks: tuple[str, ...]
    unrendered_stacks: tuple[str, ...]
    diagnostics: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a report-friendly representation."""

        return {
            "schema": "renpy-compose-dry-run-v1",
            "candidates": len(self.candidates),
            "cached_stacks": list(self.cached_stacks),
            "unrendered_stacks": list(self.unrendered_stacks),
            "diagnostics": list(self.diagnostics),
        }


class Composer:
    """Run the runtime-backed compose pipeline for one :class:`GameConfig`."""

    def __init__(self, config: GameConfig) -> None:
        self.config = config

    def probe(
        self,
        *,
        publish: bool = True,
        progress: ComposeProgress | None = None,
    ) -> RuntimeManifest:
        """Run one authoritative runtime probe driven by real script states."""
        paths = self.config.resolved_paths()
        # The runtime harvests actual show/scene statements from
        # renpy.game.script.all_stmts.  Host-generated static candidates are
        # global permutations reserved for the probe-free preview; sending
        # them here would flood the bounded runtime proof pass.
        candidates: tuple[CandidateRecord, ...] = ()
        proof_dir: Path | None = None
        if publish:
            # The runtime's own bytes are the ground truth for a composite,
            # so the probe writes them into the real game folder and the
            # published recipe points at that artifact.
            proof_dir = self._proof_directory()
            proof_dir.mkdir(parents=True, exist_ok=True)
        request = ProbeRequest(
            game_base=self.config.runtime_base,
            game_dir=self.config.game_root,
            manifest_path=paths["manifest_path"] if publish else None,
            workspace_root=self.config.probe_workspace_root,
            proof_dir=proof_dir,
            python_executable=self.config.runtime_executable,
            launcher_name=self.config.launcher_name,
            timeout_seconds=self.config.probe_timeout_seconds,
            max_usages=self.config.probe_max_usages,
            max_candidates=self.config.probe_max_candidates,
            max_output_bytes=self.config.probe_max_output_bytes,
            determinism=dict(self.config.determinism),
            active_script_set=self.config.active_script_set,
            candidates=candidates,
            strict_proofs=self.config.strict_proofs,
            renderer_policy=self.config.renderer_policy,
            scope={
                "include_layered": self.config.render_scope.include_layered,
                "background_prefixes": tuple(
                    self.config.render_scope.background_prefixes
                ),
            },
            harvest_ast_usages=True,
            store_defaults=collect_store_defaults(
                self.config.active_script_set,
                self.config.game_root,
            ),
        )
        return run_probe(request, progress=progress)

    def _proof_directory(self) -> Path:
        """Return the directory that holds the runtime proof artifacts."""

        return _proof_directory(self.config)

    def compose(
        self,
        *,
        dry_run: bool = False,
        clean_output: bool = False,
        progress: ComposeProgress | None = None,
    ) -> RuntimeManifest | DryRunReport:
        """Probe, resolve, render, and publish one compose run.

        A dry run never launches the Ren'Py runtime.  It only discovers
        candidates and inspects the existing render cache.
        """

        def report(stage: str, completed: int, total: int) -> None:
            if progress is not None:
                progress(stage, completed, total)

        run_started = time.monotonic()
        report("clean", 0, 1)
        clean_started = time.monotonic()
        if clean_output and not dry_run:
            clean_generated_output(self.config)
        _print_elapsed("clean", clean_started)
        report("clean", 1, 1)

        if dry_run:
            report("plan", 0, 1)
            _print_stage_start("plan")
            plan_started = time.monotonic()
            plan = self.plan_dry_run()
            _print_elapsed("plan", plan_started)
            _print_elapsed("compose total (dry run)", run_started)
            report("plan", 1, 1)
            return plan

        report("probe", 0, PROBE_PROGRESS_TOTAL)
        _print_stage_start("probe")
        probe_started = time.monotonic()
        manifest = self.probe(publish=True, progress=progress)
        _print_elapsed("probe", probe_started)
        report("probe", PROBE_PROGRESS_TOTAL, PROBE_PROGRESS_TOTAL)

        report("recipes", 0, 1)
        _print_stage_start("recipes")
        recipes_started = time.monotonic()
        completed = build_recipe_records(
            manifest,
            game_root=self.config.game_root,
            output_dir=self.config.resolved_paths()["output_dir"],
            strict_proofs=self.config.strict_proofs,
            output_format=self.config.output_format,
        )
        _print_elapsed("recipes", recipes_started)
        report("recipes", 1, 1)

        total = len(completed.recipes)
        report("render", 0, total)
        _print_stage_start("render")
        render_started = time.monotonic()
        rendered, diagnostics = self._render_recipes(
            completed,
            progress=lambda done: report("render", done, total),
        )
        _print_elapsed("render", render_started)
        report("render", total, total)
        published_recipes = {
            recipe.recipe_id
            for recipe in rendered
            if recipe.renderer in {"pillow", "renpy"} and recipe.declaration_name
        }
        published_rewrites = tuple(
            rewrite
            for rewrite in completed.rewrites
            if rewrite.recipe_id in published_recipes
        )
        completed = replace(
            completed,
            recipes=rendered,
            rewrites=published_rewrites,
            diagnostics=completed.diagnostics + tuple(diagnostics),
        )

        report("verify", 0, 1)
        verify_started = time.monotonic()
        result = verify_runtime_manifest(completed, self.config)
        if not result.ok:
            raise ComposeError(
                "compose verification failed before publication:\n"
                + "\n".join(result.diagnostics)
            )
        _print_elapsed("verify", verify_started)
        report("verify", 1, 1)

        report("prune", 0, 1)
        _print_stage_start("prune")
        prune_started = time.monotonic()
        pruned, pruned_bytes = prune_stale_proof_artifacts(self.config, completed)
        _print_elapsed("prune", prune_started)
        if pruned:
            completed = replace(
                completed,
                diagnostics=completed.diagnostics
                + (f"pruned_stale_proofs:{pruned}:{pruned_bytes}",),
            )
        report("prune", 1, 1)

        report("publish", 0, 1)
        publish_started = time.monotonic()
        paths = self.config.resolved_paths()
        paths["manifest_path"].parent.mkdir(parents=True, exist_ok=True)
        paths["report_dir"].mkdir(parents=True, exist_ok=True)
        write_runtime_manifest(paths["manifest_path"], completed)
        compose_report = self._build_report(completed, result.to_dict())
        atomic_write_json(
            paths["report_path"], cast(dict[str, Any], thaw_json(compose_report))
        )
        _print_elapsed("publish", publish_started)
        _print_elapsed("compose total", run_started)
        report("publish", 1, 1)
        return completed

    def plan_dry_run(self) -> DryRunReport:
        """Discover candidates and report cached versus unrendered stacks."""

        candidates = generate_candidates(
            self.config.active_script_set,
            self.config.game_root,
            limit=self.config.probe_max_candidates,
            scope=self.config.render_scope,
        )
        paths = self.config.resolved_paths()
        prior: RuntimeManifest | None = None
        if paths["manifest_path"].is_file():
            try:
                prior = load_runtime_manifest(paths["manifest_path"])
            except (OSError, ValueError, TypeError, ComposeError):
                # A stale or incompatible manifest simply has no reusable
                # cache; a probe-free dry run must not abort because of it.
                prior = None
        recipes = tuple(
            recipe
            for recipe in (prior.recipes if prior is not None else ())
            if recipe.renderer in {"pillow", "renpy"}
            and recipe.stack_hash
            and recipe.declaration_name
        )
        cached_by_name = {
            (
                recipe.image_name,
                tuple(sorted(recipe.declaration_name.split()[1:])),
            ): recipe
            for recipe in recipes
        }
        suffix = ".webp" if self.config.output_format == "webp" else ".png"
        cached: list[str] = []
        unrendered: list[str] = []
        diagnostics: list[str] = []
        for candidate in candidates:
            key = (
                candidate.image_name or "",
                tuple(sorted(candidate.attributes)),
            )
            recipe = cached_by_name.get(key)
            if recipe is None:
                unrendered.append(candidate.candidate_id)
                continue
            raw_output = recipe.guards.get("output_image")
            output = (
                self.config.game_root / str(raw_output)
                if isinstance(raw_output, str)
                else None
            )
            cache_file = paths["cache_dir"] / f"{recipe.stack_hash}{suffix}"
            output_exists = output is not None and output.is_file()
            cache_exists = (
                self.config.render_cache_enabled and cache_file.is_file()
            )
            if output_exists or cache_exists:
                cached.append(recipe.stack_hash)
            else:
                unrendered.append(candidate.candidate_id)
        diagnostics.append(
            f"dry run: {len(set(cached))} cached stack(s), "
            f"{len(unrendered)} unrendered stack(s)"
        )
        return DryRunReport(
            candidates=candidates,
            cached_stacks=tuple(sorted(set(cached))),
            unrendered_stacks=tuple(unrendered),
            diagnostics=tuple(diagnostics),
        )

    def _render_recipes(
        self,
        manifest: RuntimeManifest,
        *,
        progress: Callable[[int], None] | None = None,
    ) -> tuple[tuple[RecipeRecord, ...], tuple[str, ...]]:
        """Render unique stacks, then publish each result through CAS."""
        paths = self.config.resolved_paths()
        output_dir = paths["output_dir"]
        report_dir = paths["report_dir"]
        cache_dir = paths["cache_dir"]
        suffix = ".webp" if self.config.output_format == "webp" else ".png"
        diagnostics: list[str] = []
        rendered: list[RecipeRecord] = []
        outcomes: dict[int, tuple[bytes | None, str | None, str | None]] = {}
        host_indices: list[int] = []

        def fail(recipe: RecipeRecord, message: str) -> None:
            diagnostics.append(f"{recipe.recipe_id}: {message}")
            rendered.append(
                replace(
                    recipe,
                    renderer="unresolved",
                    declaration_name="",
                    guards={**recipe.guards, "renderer": "unresolved"},
                )
            )

        advanced: set[int] = set()
        done = 0

        def advance(index: int) -> None:
            nonlocal done
            if index in advanced:
                return
            advanced.add(index)
            done += 1
            if progress is not None:
                progress(done)

        renpy_indices: list[int] = []
        cache_paths: dict[int, Path] = {}
        for index, recipe in enumerate(manifest.recipes, start=1):
            if recipe.renderer not in {"pillow", "renpy"}:
                outcomes[index] = (None, None, None)
                continue
            if self.config.renderer_policy == "unresolved-only":
                outcomes[index] = (
                    None,
                    None,
                    "skipped by unresolved-only render policy",
                )
                continue
            if recipe.renderer == "renpy":
                renpy_indices.append(index)
            else:
                host_indices.append(index)

            cache_path = _recipe_cache_path(recipe, cache_dir, suffix)
            if cache_path is not None:
                cache_paths[index] = cache_path
            if (
                cache_path is None
                or not self.config.render_cache_enabled
                or not cache_path.is_file()
            ):
                continue
            try:
                cached_bytes = cache_path.read_bytes()
                if recipe.renderer == "renpy":
                    cache_hash = _tier2_cache_hit_hash(
                        recipe, self.config, cached_bytes
                    )
                else:
                    cache_hash = _decoded_hash_bytes(cached_bytes)
                outcomes[index] = (cached_bytes, cache_hash, None)
                diagnostics.append(f"render_cache_hit:{cache_path.stem}")
                advance(index)
            except (OSError, ValueError, RenderError) as exc:
                outcomes[index] = (None, None, str(exc))
                advance(index)

        pending_host = [index for index in host_indices if index not in outcomes]
        pending_renpy = [index for index in renpy_indices if index not in outcomes]
        if pending_host or pending_renpy:
            asset_hashes = dict(manifest.game.asset_hashes)

            def record(index: int, result: tuple[bytes, str] | Exception) -> None:
                if isinstance(result, Exception):
                    outcomes[index] = (None, None, str(result))
                else:
                    outcomes[index] = (*result, None)
                advance(index)

            def renpy_task(index: int) -> tuple[bytes, str] | Exception:
                recipe = manifest.recipes[index - 1]
                try:
                    artifact = _renpy_proof_artifact(recipe, self.config)
                except (RenderError, OSError, ValueError) as exc:
                    return exc
                if artifact is None:
                    return RenderError(
                        f"recipe {recipe.recipe_id} has no runtime proof artifact"
                    )
                return _render_renpy_task(
                    recipe, artifact, self.config.output_format
                )

            def host_task(index: int) -> tuple[bytes, str] | Exception:
                return _render_pillow_task(
                    manifest.recipes[index - 1],
                    self.config.game_root,
                    output_dir,
                    asset_hashes,
                    self.config.output_format,
                    self.config.blend_policy,
                )

            if self.config.render_workers == 1:
                for index in pending_renpy:
                    result = renpy_task(index)
                    record(index, result)
                for index in pending_host:
                    result = host_task(index)
                    record(index, result)
            else:
                with ProcessPoolExecutor(
                    max_workers=self.config.render_workers
                ) as pool:
                    futures = {}
                    for index in pending_renpy:
                        recipe = manifest.recipes[index - 1]
                        try:
                            artifact = _renpy_proof_artifact(recipe, self.config)
                        except (RenderError, OSError, ValueError) as exc:
                            record(index, exc)
                            continue
                        if artifact is None:
                            record(
                                index,
                                RenderError(
                                    f"recipe {recipe.recipe_id} has no runtime proof artifact"
                                ),
                            )
                            continue
                        futures[
                            pool.submit(
                                _render_renpy_task,
                                recipe,
                                artifact,
                                self.config.output_format,
                            )
                        ] = index
                    for index in pending_host:
                        futures[
                            pool.submit(
                                _render_pillow_task,
                                manifest.recipes[index - 1],
                                self.config.game_root,
                                output_dir,
                                asset_hashes,
                                self.config.output_format,
                                self.config.blend_policy,
                            )
                        ] = index
                    for future in as_completed(futures):
                        index = futures[future]
                        future_result: tuple[bytes, str] | Exception
                        try:
                            future_result = future.result()
                        except (RenderError, OSError, ValueError) as exc:
                            future_result = exc
                        record(index, future_result)

            for index in pending_host + pending_renpy:
                out_bytes, _, out_error = outcomes[index]
                if out_error is not None or out_bytes is None:
                    continue
                cache_path = cache_paths.get(index)
                if cache_path is None or not self.config.render_cache_enabled:
                    continue
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes_files(
                        {cache_path: out_bytes},
                        journal_path=cache_dir / ".cache_journal.json",
                        allowed_paths=(cache_path,),
                        allowed_root=cache_dir,
                        allowed_name_suffixes=(".png", ".webp"),
                    )
                except (AtomicWriteError, OSError, ValueError):
                    diagnostics.append(
                        f"render_cache_write_failed:{cache_path.name}"
                    )

        for index, recipe in enumerate(manifest.recipes, start=1):
            out_bytes, out_hash, out_error = outcomes[index]
            if out_error is not None:
                fail(recipe, out_error)
            elif out_bytes is None:
                rendered.append(recipe)
            else:
                if recipe.pixel_hash is not None and out_hash != recipe.pixel_hash:
                    fail(
                        recipe,
                        f"rendered pixel proof {out_hash} != manifest proof "
                        f"{recipe.pixel_hash}",
                    )
                else:
                    try:
                        output_dir.mkdir(parents=True, exist_ok=True)
                        report_dir.mkdir(parents=True, exist_ok=True)
                        _publish_rendered_bytes(
                            recipe,
                            out_bytes,
                            output_dir,
                            report_dir,
                            self.config.game_root,
                        )
                    except (RenderError, OSError) as exc:
                        fail(recipe, str(exc))
                    else:
                        rendered.append(replace(recipe, pixel_hash=out_hash))
            advance(index)

        return tuple(rendered), tuple(diagnostics)

    def _build_report(
        self,
        manifest: RuntimeManifest,
        verification: Mapping[str, JsonValue],
    ) -> dict[str, JsonValue]:
        """Build the non-authoritative compose report."""
        declaration = generated_declaration_text(manifest)
        return {
            "schema": "renpy-compose-report-v1",
            "manifest_schema": manifest.schema,
            "runtime": {
                "version": manifest.runtime.version,
                "executable": manifest.runtime.executable,
                "probe_revision": manifest.runtime.probe_revision,
            },
            "counts": {
                "images": len(manifest.images),
                "screens": len(manifest.screens),
                "usages": len(manifest.usages),
                "candidates": len(manifest.candidates),
                "proven_candidates": sum(1 for item in manifest.candidates if item.proven),
                "proofs": len(manifest.proofs),
                "recipes": len(manifest.recipes),
                "rendered": sum(
                    1
                    for recipe in manifest.recipes
                    if recipe.renderer in {"pillow", "renpy"} and recipe.declaration_name
                ),
                "rewrites": len(manifest.rewrites),
            },
            "renderer_counts": {
                name: sum(1 for recipe in manifest.recipes if recipe.renderer == name)
                for name in ("pillow", "renpy", "unresolved")
            },
            "diagnostics": tuple(manifest.diagnostics),
            "verification": dict(verification),
            "declaration_path": str(self.config.resolved_paths()["declaration_path"]),
            "declaration_sha256": _sha256_text(declaration),
            "declaration_count": sum(
                1
                for recipe in manifest.recipes
                if recipe.renderer in {"pillow", "renpy"} and recipe.declaration_name
            ),
        }


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _decoded_hash_bytes(payload: bytes) -> str:
    with Image.open(BytesIO(payload)) as image:
        return decoded_pixel_hash(image)


def _alpha_canonical_hash_bytes(payload: bytes) -> str:
    with Image.open(BytesIO(payload)) as image:
        return decoded_alpha_canonical_hash(image)


def _tier2_cache_hit_hash(
    recipe: RecipeRecord,
    config: GameConfig,
    cached_bytes: bytes,
) -> str:
    """Validate one Tier 2 cache hit against its runtime proof artifact.

    The cache file is named by the runtime proof's byte hash.  Lossless WebP
    can change RGB bytes under fully transparent alpha, so comparing the cache
    with the source PNG by raw decoded pixels would reject valid cache hits.
    Visible pixels must still match exactly; the source hash returned by the
    proof renderer remains the authoritative pixel hash for publication.
    """

    artifact = _renpy_proof_artifact(recipe, config)
    if artifact is None:
        raise RenderError(f"recipe {recipe.recipe_id} has no runtime proof artifact")
    proof_bytes, source_hash = validate_runtime_proof(recipe, artifact)
    if _alpha_canonical_hash_bytes(cached_bytes) != _alpha_canonical_hash_bytes(
        proof_bytes
    ):
        raise RenderError(
            f"cached pixels do not match the runtime proof for {recipe.recipe_id}"
        )
    return source_hash


def _encode_runtime_proof(payload: bytes, output_format: str) -> bytes:
    """Transcode the runtime's PNG proof to the configured raster format.

    Tier 2 renders with Ren'Py, so its proof bytes are always PNG.  Publication
    still uses the configured format; lossless WebP preserves the decoded
    pixels that the manifest hash binds.
    """

    if output_format.casefold() != "webp":
        return payload
    with Image.open(BytesIO(payload)) as opened:
        opened.load()
        image = opened.convert("RGBA")
    buffer = BytesIO()
    image.save(buffer, format="WEBP", lossless=True, method=6)
    return buffer.getvalue()


def _render_pillow_task(
    recipe: RecipeRecord,
    game_root: Path,
    output_dir: Path,
    asset_hashes: dict[str, str],
    output_format: str,
    blend_policy: str,
) -> tuple[bytes, str]:
    """Picklable worker entry point for Tier 1 host rendering."""

    return render_pillow(
        recipe,
        game_root,
        output_dir,
        asset_hashes,
        output_format=output_format,
        blend_policy=blend_policy,
    )


def _render_renpy_task(
    recipe: RecipeRecord,
    artifact: Path,
    output_format: str,
) -> tuple[bytes, str]:
    """Picklable worker entry point for Tier 2 runtime-proof rendering."""

    proof_bytes, pixel_hash = render_renpy(recipe, artifact)
    return _encode_runtime_proof(proof_bytes, output_format), pixel_hash


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _recipe_cache_path(
    recipe: RecipeRecord,
    cache_dir: Path,
    suffix: str,
) -> Path | None:
    """Return the content-addressed cache path for one rendered recipe.

    Tier 1 keys on the resolved stack hash; Tier 2 keys on the byte hash of
    the runtime proof.  Keeping the namespaces separate prevents a Pascal
    stack hash from colliding with a Tier 2 proof hash.
    """

    if recipe.renderer == "renpy":
        digest = recipe.guards.get("proof_sha256")
        if _is_digest(digest):
            return cache_dir / "renpy" / f"{digest}{suffix}"
        return None
    if _is_digest(recipe.stack_hash):
        return cache_dir / f"{recipe.stack_hash}{suffix}"
    return None


def _recipe_output_path(
    recipe: RecipeRecord,
    output_dir: Path,
    game_root: Path,
) -> Path:
    """Resolve one game-relative recipe output inside the publication directory."""

    raw = recipe.guards.get("output_image", f"recipes/{recipe.recipe_id}.png")
    if not isinstance(raw, str) or not raw:
        raise RenderError(f"recipe {recipe.recipe_id} has no output image path")
    try:
        relative = normalize_source_path(raw, field_name="output image")
        output_root = output_dir.resolve()
        destination = next(
            (
                candidate.resolve()
                for candidate in (
                    game_root.resolve() / Path(relative),
                    output_root / Path(relative),
                )
                if candidate.resolve().is_relative_to(output_root)
            ),
            None,
        )
    except ValueError as exc:
        raise RenderError(
            f"recipe {recipe.recipe_id} output path is unsafe: {exc}"
        ) from exc
    if destination is None:
        raise RenderError(f"recipe {recipe.recipe_id} output escapes output_dir")
    if destination.suffix.casefold() not in {".png", ".webp"}:
        raise RenderError(
            f"recipe {recipe.recipe_id} output is not a PNG or WebP raster"
        )
    return destination


def _snapshot_output(path: Path) -> bytes | None:
    if not path.exists():
        return None
    if not path.is_file():
        raise RenderError(f"generated output target is not a regular file: {path}")
    return path.read_bytes()


def _publish_rendered_bytes(
    recipe: RecipeRecord,
    encoded: bytes,
    output_dir: Path,
    report_dir: Path,
    game_root: Path,
) -> None:
    """Publish one encoded raster through a scoped compare-and-swap transaction."""

    destination = _recipe_output_path(recipe, output_dir, game_root)
    expected = _snapshot_output(destination)
    try:
        atomic_write_bytes_files(
            {destination: encoded},
            journal_path=report_dir / ".render_journal.json",
            allowed_paths=(destination,),
            allowed_root=output_dir,
            allowed_name_suffixes=(".png", ".webp"),
            expected_contents={destination: expected},
        )
    except (AtomicWriteError, OSError, ValueError) as exc:
        raise RenderError(
            f"could not publish rendered raster for {recipe.recipe_id}: {exc}"
        ) from exc


def _renpy_proof_artifact(recipe: RecipeRecord, config: GameConfig) -> Path | None:
    """Resolve an explicit runtime proof artifact, never a synthetic PNG."""

    raw = recipe.guards.get("proof_artifact")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise RenderError(f"recipe {recipe.recipe_id} has an invalid proof artifact")
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = config.game_root / candidate
    try:
        candidate = candidate.resolve()
        candidate.relative_to(config.game_root.resolve())
    except (OSError, ValueError) as exc:
        raise RenderError(
            f"recipe {recipe.recipe_id} proof artifact escapes the game folder: {raw}"
        ) from exc
    return candidate


def _proof_directory(config: GameConfig) -> Path:
    """Return the proof directory, always inside the game folder."""

    output_dir = config.resolved_paths()["output_dir"].resolve()
    game_root = config.game_root.resolve()
    candidate = output_dir / "proofs"
    if candidate.is_relative_to(game_root):
        return candidate
    return game_root / "composites" / "proofs"


def prune_stale_proof_artifacts(
    config: GameConfig,
    manifest: RuntimeManifest,
) -> tuple[int, int]:
    """Delete proof files no longer named by ``manifest``.

    Only regular files directly discovered under the proof directory are
    eligible.  Link-like entries are skipped, every path is re-checked against
    the game root, and referenced artifacts are never touched.  The returned
    pair is ``(files removed, bytes removed)``.
    """

    game_root = config.game_root.resolve()
    proof_dir = _proof_directory(config)
    if not proof_dir.exists():
        return 0, 0
    proof_dir = proof_dir.resolve()
    if proof_dir == game_root or not proof_dir.is_relative_to(game_root):
        raise ComposeError(f"refusing to prune proofs outside the game folder: {proof_dir}")

    referenced: set[str] = set()
    for proof in manifest.proofs:
        if not proof.proof_image:
            continue
        try:
            referenced.add(normalize_source_path(proof.proof_image))
        except ValueError:
            continue

    def link_like(path: Path) -> bool:
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()

    removed = 0
    removed_bytes = 0
    for current, dirnames, filenames in os.walk(proof_dir, followlinks=False):
        current_path = Path(current)
        dirnames[:] = [
            name for name in dirnames if not link_like(current_path / name)
        ]
        for name in filenames:
            candidate = current_path / name
            try:
                if not candidate.is_file() or link_like(candidate):
                    continue
                relative = candidate.relative_to(game_root).as_posix()
            except (OSError, ValueError):
                continue
            if relative in referenced:
                continue
            try:
                size = candidate.stat().st_size
                candidate.unlink()
            except OSError:
                continue
            removed += 1
            removed_bytes += size
    return removed, removed_bytes


def clean_generated_output_dir(
    game_root: str | Path, output_dir: str | Path | None = None
) -> None:
    """Remove generated compose output under one game folder.

    ``output_dir`` defaults to ``<game_root>/composites``, the same default used
    by :meth:`GameConfig.resolved_paths`.  This config-free entry point lets the
    CLI clean generated output even after decompile clean removed config.json.
    """

    root = Path(game_root).resolve()
    output = (Path(output_dir) if output_dir is not None else root / "composites")
    output = output.resolve()
    if output == root or not output.is_relative_to(root):
        raise ComposeError(
            f"refusing to clean output outside the game folder: {output}"
        )
    if output.exists():
        shutil.rmtree(output)


def clean_generated_output(config: GameConfig) -> None:
    """Remove previously generated compose output, never live scripts."""
    clean_generated_output_dir(
        config.game_root, config.resolved_paths()["output_dir"]
    )


def write_json_report(path: Path, payload: Mapping[str, JsonValue]) -> None:
    """Write one compose report atomically."""
    atomic_write_json(path, cast(dict[str, Any], thaw_json(payload)))


__all__ = [
    "Composer",
    "clean_generated_output",
    "clean_generated_output_dir",
    "prune_stale_proof_artifacts",
    "verify_runtime_manifest",
    "write_json_report",
]
