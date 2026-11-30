"""Launch a bundled Ren'Py runtime in a disposable workspace and return a manifest."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import cast

from ...utility.atomic import is_link_like, remove_path_without_following
from ...utility.immutability import JsonValue, thaw_json
from ...utility.safe_paths import (
    UnsafePathError,
    resolve_under_root,
    safe_relative_path,
)
from ..character_manifest import build_character_manifest, write_character_manifest
from ..errors import ManifestError, RuntimeProbeError
from ..render.hashes import clear_file_hash_cache, memoized_sha256_file
from ..runtime_manifest import RuntimeManifest, write_runtime_manifest
from ..runtime_manifest.validate import (
    validate_runtime_manifest,
    validate_runtime_manifest_payload,
)
from .schema import ProbeRequest

_PROBE_RPY_NAME = "zz_compose_runtime_probe.rpy"
_MANIFEST_NAME = "runtime_manifest.json"
_PROGRESS_NAME = "probe-progress.json"
_PROGRESS_POLL_SECONDS = 0.25

PROBE_PROGRESS_TOTAL = 100
"""Denominator used by probe progress callbacks."""

ProbeProgress = Callable[[str, int, int], None]
"""Callback receiving ``(stage, completed, total)`` during one probe run."""


def _thawed_mapping(value: object, label: str) -> dict[str, JsonValue]:
    """Detach one JSON mapping and fail closed if it is not an object."""

    payload = thaw_json(value)
    if not isinstance(payload, dict):
        raise RuntimeProbeError(f"{label} must be an object")
    return cast(dict[str, JsonValue], payload)


def _link_or_copy(source: Path, target: Path) -> None:
    """Prefer a symlink, then a hardlink, then a full copy.

    Windows probes often cannot create symlinks without elevated privileges.
    Hardlinking regular files avoids copying large archives while keeping the
    disposable workspace read-only with respect to the source game.
    """

    try:
        target.symlink_to(source, target_is_directory=source.is_dir())
        return
    except (OSError, NotImplementedError):
        remove_path_without_following(target)
    if source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(source, target)
            return
        except (OSError, NotImplementedError):
            shutil.copy2(source, target)
        return
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)


def _windows_junctions_supported() -> bool:
    """Return whether this host can create directory junctions with ``mklink``."""

    return os.name == "nt"


def _create_windows_junction(source: Path, target: Path) -> bool:
    """Create a Windows directory junction, returning whether it succeeded."""

    if not _windows_junctions_supported():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(
            [
                "cmd",
                "/c",
                "mklink",
                "/J",
                os.fspath(target.resolve()),
                os.fspath(source.resolve()),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode == 0:
        return True
    remove_path_without_following(target)
    return False


def _link_runtime_tree(source: Path, target: Path) -> None:
    """Stage one runtime directory, preferring a Windows junction."""

    if source.is_dir() and _create_windows_junction(source, target):
        return
    _link_or_copy(source, target)


def _remove_probe_tree(root: Path) -> None:
    """Recursively remove a probe workspace without following links or junctions."""

    if is_link_like(root):
        remove_path_without_following(root)
        return
    try:
        entries = list(root.iterdir())
    except FileNotFoundError:
        return
    for entry in entries:
        if is_link_like(entry):
            remove_path_without_following(entry)
        elif entry.is_dir(follow_symlinks=False):
            _remove_probe_tree(entry)
        else:
            entry.unlink(missing_ok=True)
    root.rmdir()


@contextmanager
def _probe_workspace(temp_root: Path) -> Iterator[Path]:
    """Yield a disposable workspace that is torn down without following links."""

    workspace = Path(tempfile.mkdtemp(prefix="renpy-compose-probe-", dir=str(temp_root)))
    try:
        yield workspace
    finally:
        _remove_probe_tree(workspace)


def _copy_active_scripts(request: ProbeRequest, target_game: Path) -> None:
    """Copy only the configured active editable scripts into the workspace."""
    for relative in request.active_script_set:
        source = _script_path(request, relative)
        target = target_game / Path(*Path(relative).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _source_bindings(request: ProbeRequest) -> dict[str, str]:
    """Hash the authoritative editable scripts before launching the runtime."""
    bindings: dict[str, str] = {}
    for relative in request.active_script_set:
        script = _script_path(request, relative)
        bindings[relative] = memoized_sha256_file(script)
    return bindings


def _prepare_workspace(request: ProbeRequest, workspace: Path) -> tuple[Path, Path]:
    """Create a disposable Ren'Py base that loads only active workspace scripts."""
    target_game = workspace / "game"
    target_game.mkdir(parents=True, exist_ok=True)
    _copy_active_scripts(request, target_game)

    launcher = request.launcher_name
    if not launcher:
        candidates = sorted(request.game_base.glob("*.py"))
        if not candidates:
            raise RuntimeProbeError(
                f"no Ren'Py launcher found in {request.game_base}"
            )
        launcher = candidates[0].name
    launcher_source = request.game_base / launcher
    if not launcher_source.is_file():
        raise RuntimeProbeError(f"Ren'Py launcher is missing: {launcher_source}")
    shutil.copy2(launcher_source, workspace / launcher)

    for name in ("renpy", "lib"):
        source = request.game_base / name
        if source.exists():
            _link_runtime_tree(source, workspace / name)

    if request.copy_assets:
        for source in sorted(request.game_dir.iterdir()):
            if source.name in {"saves", "cache", "composites"}:
                continue
            if source.suffix in {".rpy", ".rpyc"} or source.name.endswith("_ren.py"):
                continue
            _link_or_copy(source, target_game / source.name)

    input_path = workspace / "compose_probe_input.json"
    payload = request.payload()
    proof_png_dir = os.environ.get("COMPOSE_PROOF_PNG_DIR", "").strip()
    if proof_png_dir:
        payload["proof_png_dir"] = proof_png_dir
    input_path.write_text(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )

    source_text = Path(__file__).with_name("injected_probe.py").read_text(
        encoding="utf-8"
    )
    probe_rpy = (
        "init 999 python:\n"
        "    _compose_probe_source = " + repr(source_text) + "\n"
        "    exec(compile(_compose_probe_source, '<renpy-compose-probe>', 'exec'), "
        "{'__name__': '__renpy_compose_probe__'})\n"
    )
    (target_game / _PROBE_RPY_NAME).write_text(probe_rpy, encoding="utf-8")
    return input_path, target_game


def _runtime_python(request: ProbeRequest, workspace: Path) -> Path:
    """Resolve the bundled Python interpreter used by the game."""
    if request.python_executable is not None:
        return request.python_executable
    lib = request.game_base / "lib"
    candidates = sorted(lib.glob("py3-*/python.exe")) + sorted(
        lib.glob("py3-*/python")
    )
    if candidates:
        return candidates[0]
    raise RuntimeProbeError(
        "the probe request does not provide a bundled Python interpreter"
    )


def _normalized_relative(value: str, label: str) -> str | None:
    """Normalize a probe path to a game-root-relative POSIX path."""
    raw = value.replace("\\", "/").strip()
    if not raw:
        return None
    for prefix in ("game/", "../game/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    try:
        return safe_relative_path(raw, field_name=label).as_posix()
    except (TypeError, ValueError, UnsafePathError):
        return None


def _script_path(request: ProbeRequest, relative: str) -> Path:
    """Resolve one active script under the game root and fail closed on escape."""
    normalized = _normalized_relative(relative, "active script")
    if normalized is None:
        raise RuntimeProbeError(f"unsafe active script path: {relative!r}")
    try:
        return resolve_under_root(
            request.game_dir, normalized, field_name="active script"
        )
    except UnsafePathError as exc:
        raise RuntimeProbeError(f"unsafe active script path: {relative!r}") from exc


def _resolve_asset(root: Path, relative: str) -> Path | None:
    """Resolve one game-relative asset, including extracted archive copies."""
    resolved_root = root.resolve()
    for candidate in (root / relative, root / "archive" / relative):
        if not candidate.is_file():
            continue
        try:
            resolved = candidate.resolve()
            resolved.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        return candidate
    return None


_ASSET_EXTENSIONS = frozenset(
    {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tga", "avif"}
)


def _is_asset_reference(value: str | None) -> bool:
    """Return whether a descriptor value is an asset path, not a UI string."""

    if not value:
        return False
    raw = value.replace("\\", "/").strip()
    if raw.startswith("_(") or any(character.isspace() for character in raw):
        return False
    tail = raw.rsplit("/", 1)[-1]
    if "." not in tail or tail.startswith("."):
        return False
    return tail.rsplit(".", 1)[-1].casefold() in _ASSET_EXTENSIONS


def _referenced_sources(manifest: RuntimeManifest) -> set[str]:
    """Collect every source path the runtime graph references."""
    referenced: set[str] = set()
    for image in manifest.images:
        referenced.update(image.asset_paths)
        for layer in image.layers:
            if layer.source:
                referenced.add(layer.source)
            for condition in layer.conditions:
                if condition.image.kind == "image" and _is_asset_reference(
                    condition.image.value
                ):
                    referenced.add(str(condition.image.value))
    for screen in manifest.screens:
        referenced.update(
            source
            for source in screen.displayables
            if _is_asset_reference(source)
        )
        for node in screen.nodes:
            if (
                node.displayable is not None
                and node.displayable.kind == "image"
                and _is_asset_reference(node.displayable.value)
            ):
                referenced.add(str(node.displayable.value))
    for proof in manifest.proofs:
        referenced.update(proof.selected_sources)
    return referenced


_FATAL_DIAGNOSTIC_PREFIXES = (
    "probe_failure:",
    "graph_extraction_failed:",
    "invalid_candidate_record",
    "manifest_write_failed:",
)


def _proven_sources(manifest: RuntimeManifest) -> set[str]:
    """Return asset sources selected by at least one proven candidate."""

    proven_candidates = {
        candidate.candidate_id for candidate in manifest.candidates if candidate.proven
    }
    return {
        source
        for proof in manifest.proofs
        if proof.candidate_id in proven_candidates
        for source in proof.selected_sources
    }


def _fatal_diagnostics(manifest: RuntimeManifest) -> tuple[str, ...]:
    """Return diagnostics that make a probe result unusable."""

    return tuple(
        diagnostic
        for diagnostic in manifest.diagnostics
        if diagnostic.startswith(_FATAL_DIAGNOSTIC_PREFIXES)
    )


def _verify_workspace_bindings(
    request: ProbeRequest,
    target_game: Path,
    assets: set[str],
) -> tuple[str, ...]:
    """Fail closed if the disposable copy diverged from the source game."""

    unavailable: list[str] = []
    for relative, expected in request.source_bindings.items():
        normalized = _normalized_relative(relative, "active script")
        if normalized is None:
            raise RuntimeProbeError(f"unsafe active script path: {relative!r}")
        copied = target_game / Path(*Path(normalized).parts)
        if not copied.is_file() or memoized_sha256_file(copied) != expected:
            raise RuntimeProbeError(
                f"workspace script binding changed during probe: {relative}"
            )
    for raw in sorted(assets):
        asset_relative = _normalized_relative(raw, "asset path")
        if asset_relative is None:
            raise RuntimeProbeError(f"probe referenced an unsafe asset path: {raw!r}")
        source_asset = _resolve_asset(request.game_dir, asset_relative)
        copied_asset = _resolve_asset(target_game, asset_relative)
        if source_asset is None:
            # The source game may legitimately reference an asset it never
            # shipped.  _enrich_manifest records that and drops affected
            # candidates; it is not a workspace binding failure.
            unavailable.append(f"asset_unavailable:{asset_relative}")
            continue
        if copied_asset is None or memoized_sha256_file(copied_asset) != memoized_sha256_file(source_asset):
            raise RuntimeProbeError(
                f"workspace asset binding changed during probe: {asset_relative}"
            )
    return tuple(unavailable)


def _verify_character_map(
    request: ProbeRequest,
    manifest: RuntimeManifest,
) -> None:
    """Fail closed if the probe dropped or altered a curated character."""

    payload = thaw_json(request.character_map)
    if not isinstance(payload, dict):
        raise RuntimeProbeError("character map request must be an object")
    entries = payload.get("characters", ())
    if not isinstance(entries, (list, tuple)):
        raise RuntimeProbeError("character map characters must be a list")
    records = {character.character_id: character for character in manifest.characters}
    for index, raw in enumerate(entries):
        label = f"character map characters[{index}]"
        if not isinstance(raw, dict):
            raise RuntimeProbeError(f"{label} must be an object")
        character_id = raw.get("character_id")
        if not isinstance(character_id, str):
            raise RuntimeProbeError(f"{label}.character_id must be a string")
        record = records.get(character_id)
        if record is None:
            raise RuntimeProbeError(
                f"probe dropped curated character: {character_id}"
            )
        for key in ("slug", "display_name", "provenance"):
            expected = raw.get(key)
            actual = getattr(record, key)
            if isinstance(expected, str) and expected != actual:
                raise RuntimeProbeError(
                    f"probe altered curated character {character_id}.{key}"
                )
        if record.status != "curated":
            raise RuntimeProbeError(
                f"probe did not preserve curated character status: {character_id}"
            )
        expected_aliases = raw.get("aliases", ())
        if not isinstance(expected_aliases, (list, tuple)):
            raise RuntimeProbeError(f"{label}.aliases must be a list")
        actual_aliases = {
            alias.alias
            for alias in manifest.character_aliases
            if alias.character_id == character_id and alias.alias_kind == "curated"
        }
        if set(expected_aliases) != actual_aliases:
            raise RuntimeProbeError(
                f"probe altered curated character aliases: {character_id}"
            )


def _enrich_manifest(
    request: ProbeRequest,
    manifest: RuntimeManifest,
    required: set[str] | None = None,
) -> RuntimeManifest:
    """Bind probe output to the source game and record authoritative hashes."""

    required = required if required is not None else _proven_sources(manifest)
    _verify_character_map(request, manifest)

    runtime_hashes = dict(manifest.runtime.runtime_hashes)
    if request.python_executable is not None and request.python_executable.is_file():
        runtime_hashes["executable"] = memoized_sha256_file(request.python_executable)
    if request.launcher_name:
        launcher = request.game_base / request.launcher_name
        if launcher.is_file():
            runtime_hashes["launcher"] = memoized_sha256_file(launcher)

    normalized_active: list[str] = []
    for raw_script in request.active_script_set:
        script_relative = _normalized_relative(raw_script, "active script")
        if script_relative is None or Path(script_relative).suffix not in {".rpy", ".py"}:
            raise RuntimeProbeError(f"unsafe active script path: {raw_script!r}")
        normalized_active.append(script_relative)
    active_scripts = tuple(normalized_active)
    probe_scripts = tuple(
        _normalized_relative(script, "probe active script") or script
        for script in manifest.game.active_script_set
    )
    if probe_scripts != active_scripts:
        raise RuntimeProbeError("probe active script set differs from the request")

    script_hashes = dict(request.source_bindings)
    for relative, expected in script_hashes.items():
        script = _script_path(request, relative)
        if not script.is_file() or memoized_sha256_file(script) != expected:
            raise RuntimeProbeError(
                f"source script hash changed during probe: {relative}"
            )

    referenced = _referenced_sources(manifest)
    asset_hashes: dict[str, str] = {}
    diagnostics = list(manifest.diagnostics)
    unavailable: set[str] = set()
    for raw in sorted(referenced):
        asset_relative = _normalized_relative(raw, "asset path")
        if asset_relative is None:
            raise RuntimeProbeError(f"probe referenced an unsafe asset path: {raw!r}")
        asset = _resolve_asset(request.game_dir, asset_relative)
        if asset is None:
            unavailable.add(asset_relative)
            prefix = "required_asset_unavailable" if asset_relative in required else "asset_unavailable"
            diagnostic = f"{prefix}:{asset_relative}"
            if diagnostic not in diagnostics:
                diagnostics.append(diagnostic)
            continue
        asset_hashes[asset_relative] = memoized_sha256_file(asset)

    # A proof can be runtime-valid yet depend on an asset the shipped game
    # never contained.  Keep the graph and the proof for diagnosis, but drop
    # the candidate from recipe building instead of failing the whole run.
    candidates = manifest.candidates
    if unavailable:
        proofs = {proof.proof_id: proof for proof in manifest.proofs}
        sanitized = []
        for candidate in candidates:
            proof = proofs.get(candidate.proof_id or "")
            missing = (
                sorted(
                    source
                    for source in proof.selected_sources
                    if _normalized_relative(source, "proof source") in unavailable
                )
                if proof is not None
                else []
            )
            if not (candidate.proven and missing):
                sanitized.append(candidate)
                continue
            detail = tuple(f"required_asset_unavailable:{source}" for source in missing)
            sanitized.append(
                replace(
                    candidate,
                    proven=False,
                    diagnostics=tuple(dict.fromkeys(tuple(candidate.diagnostics) + detail)),
                )
            )
        candidates = tuple(sanitized)

    if manifest.game.script_hashes and dict(manifest.game.script_hashes) != script_hashes:
        raise RuntimeProbeError("probe script hash hints do not match the source game")
    if manifest.game.asset_hashes:
        probe_assets = dict(manifest.game.asset_hashes)
        for raw_relative, expected in probe_assets.items():
            normalized = _normalized_relative(raw_relative, "probe asset hash")
            if normalized not in asset_hashes or asset_hashes[normalized] != expected:
                raise RuntimeProbeError(
                    f"probe asset hash mismatch: {normalized}"
                )

    expected_determinism = _thawed_mapping(request.determinism, "request determinism")
    expected_determinism["context_id"] = request.determinism_context
    expected_determinism["strict_proofs"] = request.strict_proofs
    expected_determinism["renderer_policy"] = request.renderer_policy
    expected_determinism["validation_mode"] = request.validation_mode
    if _thawed_mapping(manifest.determinism, "probe determinism") != expected_determinism:
        raise RuntimeProbeError("probe determinism context differs from the request")

    if request.probe_inputs:
        expected_probe_inputs = _thawed_mapping(
            request.probe_inputs, "request probe inputs"
        )
        if (
            _thawed_mapping(manifest.probe_inputs, "probe inputs")
            != expected_probe_inputs
        ):
            raise RuntimeProbeError("probe inputs differ from the request")
        probe_inputs = expected_probe_inputs
    else:
        probe_inputs = _thawed_mapping(manifest.probe_inputs, "probe inputs")

    runtime_guards = _thawed_mapping(manifest.guards, "probe guards")
    request_guards = _thawed_mapping(request.guards, "request guards")
    conflicts = sorted(set(runtime_guards) & set(request_guards))
    if conflicts:
        raise RuntimeProbeError(
            "request guards override runtime guards: " + ", ".join(conflicts)
        )
    guards = dict(runtime_guards)
    for key, value in (
        ("renderer_policy", request.renderer_policy),
        ("strict_proofs", request.strict_proofs),
        ("validation_mode", request.validation_mode),
    ):
        if key in guards and guards[key] != value:
            raise RuntimeProbeError(f"probe {key} differs from the request")
        guards.setdefault(key, value)
    if "profile" in guards:
        raise RuntimeProbeError("probe guards already define a profile")
    guards["profile"] = _thawed_mapping(request.profile, "request profile")

    return replace(
        manifest,
        probe_inputs=probe_inputs,
        runtime=replace(
            manifest.runtime,
            executable=str(request.python_executable or manifest.runtime.executable),
            runtime_hashes=runtime_hashes,
        ),
        game=replace(
            manifest.game,
            root=str(request.game_base.resolve()),
            game_dir=str(request.game_dir.resolve()),
            script_hashes=script_hashes,
            asset_hashes=asset_hashes,
            active_script_set=active_scripts,
        ),
        determinism=expected_determinism,
        guards=guards,
        candidates=candidates,
        diagnostics=tuple(dict.fromkeys(diagnostics)),
    )


def _with_timings(
    manifest: RuntimeManifest,
    timings_ms: dict[str, float],
) -> RuntimeManifest:
    """Merge host and runtime stage timings into one manifest stats key."""

    stats = dict(manifest.stats)
    existing = stats.get("timings_ms")
    merged: dict[str, float] = {}
    if isinstance(existing, dict):
        for key, value in existing.items():
            if isinstance(key, str) and isinstance(value, (int, float)):
                merged[key] = float(value)
    merged.update(timings_ms)
    stats["timings_ms"] = merged
    return replace(manifest, stats=stats)


def _keep_raw_manifest(request: ProbeRequest, output_path: Path) -> None:
    """Keep the raw probe manifest next to the requested manifest.

    A probe run is expensive, so a manifest the host refuses must not be
    lost.  The raw payload is what the host has to be debugged against.
    """

    if request.manifest_path is None:
        return
    try:
        target = request.manifest_path.with_name(
            request.manifest_path.stem + ".raw" + request.manifest_path.suffix
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(output_path, target)
    except OSError:
        pass


def _read_probe_progress(path: Path) -> tuple[int, int] | None:
    """Read one runtime progress checkpoint without failing the probe."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        completed = int(payload["completed"])
        total = int(payload["total"])
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ):
        return None
    if total <= 0:
        return None
    return max(0, min(completed, total)), total


def run_probe(
    request: ProbeRequest,
    progress: ProbeProgress | None = None,
) -> RuntimeManifest:
    """Run one probe and return its validated, source-bound manifest.

    ``request.manifest_path`` is optional so a dry run can validate the runtime
    graph without publishing a configured artifact.  When it is present, only
    the enriched validated manifest is written, atomically.  ``progress``
    receives ``("probe", completed, total)`` checkpoints while renpy runs.
    """
    # A previous stage in the same process may have hashed assets before the
    # workspace was prepared.  Dropping those entries makes every binding hash
    # in this probe authoritative for the files as they exist now.
    clear_file_hash_cache()
    request = replace(request, source_bindings=_source_bindings(request))
    timings_ms: dict[str, float] = {}
    mark = time.monotonic()

    def _lap(name: str) -> None:
        nonlocal mark
        now = time.monotonic()
        timings_ms[name] = round((now - mark) * 1000.0, 2)
        mark = now

    last_reported = (0, PROBE_PROGRESS_TOTAL)

    def report(completed: int, total: int = PROBE_PROGRESS_TOTAL) -> None:
        nonlocal last_reported
        value = (max(0, min(completed, total)), total)
        if value == last_reported:
            return
        last_reported = value
        if progress is not None:
            progress("probe", value[0], value[1])

    _lap("source_bindings")
    report(2)
    temp_root = request.workspace_root or Path(tempfile.gettempdir())
    temp_root.mkdir(parents=True, exist_ok=True)

    with _probe_workspace(temp_root) as workspace:
        input_path, target_game = _prepare_workspace(request, workspace)
        _lap("workspace_prep")
        report(5)
        output_path = workspace / _MANIFEST_NAME
        progress_path = workspace / _PROGRESS_NAME

        env = os.environ.copy()
        env.pop("SDL_VIDEODRIVER", None)
        env.setdefault("RENPY_RENDERER", "sw")
        env["RENPY_COMPOSE_PROBE_INPUT"] = str(input_path)
        env["RENPY_COMPOSE_PROBE_OUTPUT"] = str(output_path)
        env["RENPY_COMPOSE_PROGRESS_PATH"] = str(progress_path)
        env["RENPY_SEARCHPATH"] = str(target_game)
        env["RENPY_PATH_TO_SAVES"] = str(workspace / "saves")

        launcher = request.launcher_name
        if not launcher:
            launchers = sorted(request.game_base.glob("*.py"))
            if not launchers:
                raise RuntimeProbeError(
                    f"no Ren'Py launcher found in {request.game_base}"
                )
            launcher = launchers[0].name
        command = [str(_runtime_python(request, workspace)), launcher]

        def poll_progress() -> None:
            checkpoint = _read_probe_progress(progress_path)
            if checkpoint is not None:
                report(checkpoint[0], checkpoint[1])

        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    subprocess.run,
                    command,
                    cwd=str(workspace),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=request.timeout_seconds,
                    check=False,
                )
                while not future.done():
                    poll_progress()
                    time.sleep(_PROGRESS_POLL_SECONDS)
                completed = future.result()
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeProbeError(f"could not launch Ren'Py: {exc}") from exc
        poll_progress()
        report(90)
        _lap("renpy_launch")

        if completed.returncode != 0:
            raise RuntimeProbeError(
                f"Ren'Py probe exited with status {completed.returncode}\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        if not output_path.is_file():
            raise RuntimeProbeError(
                "Ren'Py probe did not emit a manifest\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        size = output_path.stat().st_size
        if size > request.max_output_bytes:
            raise RuntimeProbeError(
                f"probe output exceeds {request.max_output_bytes} bytes: {size}"
            )

        try:
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            raw_manifest = validate_runtime_manifest_payload(payload)
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            ManifestError,
            TypeError,
            ValueError,
        ) as exc:
            _keep_raw_manifest(request, output_path)
            raise RuntimeProbeError(
                "Ren'Py probe emitted an invalid manifest\n"
                f"error: {exc}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            ) from exc

        _lap("manifest_parse")
        report(92)
        fatal = _fatal_diagnostics(raw_manifest)
        if fatal:
            raise RuntimeProbeError(
                "Ren'Py probe reported fatal diagnostics:\n" + "\n".join(fatal)
            )
        if not raw_manifest.images and not raw_manifest.screens:
            raise RuntimeProbeError("Ren'Py probe emitted no images or screens")
        if (
            request.strict_proofs
            and raw_manifest.candidates
            and not any(candidate.proven for candidate in raw_manifest.candidates)
        ):
            # Preserve the expensive probe output for diagnosis, just like the
            # other host-side rejection paths above.
            _keep_raw_manifest(request, output_path)
            sample = []
            for candidate in raw_manifest.candidates[:5]:
                detail = ", ".join(candidate.diagnostics[:6]) or "no diagnostics"
                sample.append(f"{candidate.candidate_id[:16]}: {detail}")
            raise RuntimeProbeError(
                "Ren'Py probe emitted candidates without any proven state\n"
                f"candidate count: {len(raw_manifest.candidates)}\n"
                "candidate diagnostics:\n" + "\n".join(sample)
            )

        _lap("manifest_validation")
        report(94)
        required = _proven_sources(raw_manifest)
        _verify_workspace_bindings(
            request,
            target_game,
            _referenced_sources(raw_manifest),
        )
        _lap("binding_verification")
        report(96)
        manifest = _enrich_manifest(request, raw_manifest, required)
        _lap("manifest_enrichment")
        report(98)
        try:
            validate_runtime_manifest(manifest)
        except ManifestError as exc:
            _keep_raw_manifest(request, output_path)
            raise RuntimeProbeError(f"enriched runtime manifest is invalid: {exc}") from exc
        _lap("final_validation")
        report(99)

        manifest = _with_timings(manifest, timings_ms)
        if request.manifest_path is not None:
            request.manifest_path.parent.mkdir(parents=True, exist_ok=True)
            write_runtime_manifest(request.manifest_path, manifest)
        if request.character_manifest_path is not None:
            request.character_manifest_path.parent.mkdir(parents=True, exist_ok=True)
            write_character_manifest(
                request.character_manifest_path, build_character_manifest(manifest)
            )
        _lap("manifest_write")
        report(100)
        if request.keep_workspace:
            kept = temp_root / (workspace.name + "-kept")
            if kept.exists() or is_link_like(kept):
                _remove_probe_tree(kept)
            shutil.move(str(workspace), str(kept))
        return _with_timings(manifest, timings_ms)


__all__ = [
    "PROBE_PROGRESS_TOTAL",
    "ProbeProgress",
    "ProbeRequest",
    "run_probe",
]
