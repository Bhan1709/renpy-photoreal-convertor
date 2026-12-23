"""Host runner for the Phase-1 Ren'Py checkpoint feasibility spike.

Launches the staged Ren'Py runtime against the temporary spike hook
(:mod:`converter.composite.explorer.spike_hook`) with:

- a unique command-line ``--savedir`` (``renpy/main.py:490`` applies it before
  ``renpy.persistent.init()``), so persistent/save data never touch the
  staged game or the user's real saves;
- a temporary hook written into the staged game folder and removed again in
  ``finally`` (same try/finally discipline as the existing playthrough);
- archive isolation so extracted ``.rpa`` copies cannot collide with the
  original loose scripts while the worker boots.

The spike is disposable: everything lands in a ``TemporaryDirectory`` except
the temporary hook, which is removed after the run.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import CompositeConfig
from ..runtime_export import (
    _log_tail,
    isolate_archives,
    remove_hook,
    require_python3_runtime,
    restore_archives,
    runtime_gamedir,
)
from .spike_hook import (
    REPAIR_HOOK_FILENAME,
    SPIKE_HOOK_FILENAME,
    build_repair_hook,
    build_spike_hook,
)

DEFAULT_SPIKE_CYCLES = 100
DEFAULT_RUN_COMPARE_CYCLES = 3
DEFAULT_SPIKE_DEADLINE_S = 600.0
LOG_TAIL_CHARS = 6000

SDLAUDIO_ENV = "dummy"


@dataclass
class SpikeResult:
    """Outcome of one spike run, with the raw evidence attached."""

    ok: bool
    verdict: str  # "GO" | "optional-only" | "NO-GO"
    reasons: list[str] = field(default_factory=list)
    done_reason: str | None = None
    cycles: int = 0
    actions: int = 0
    captures: int = 0
    restores: int = 0
    errors: int = 0
    mismatches: list[str] = field(default_factory=list)
    checkpoint_bytes: int | None = None
    timing: dict[str, Any] = field(default_factory=dict)
    rss: dict[str, Any] = field(default_factory=dict)
    hit_tests: int = 0
    hit_verified: int = 0
    captures_detail: list[dict[str, Any]] = field(default_factory=list)
    started: bool = False
    elapsed_host_s: float = 0.0
    returncode: int | None = None
    timed_out: bool = False
    shard_path: Path | None = None
    worker_log_tail: str = ""


def isolate_game_saves(
    gamedir: Path,
    holding_dir: Path,
) -> tuple[Path, Path] | None:
    """Move the game-local ``saves`` directory out of the staged game.

    Engine evidence (staged Ren'Py 8.3.2): ``renpy/savelocation.py:683``
    ``init()`` adds the game-local ``<gamedir>/saves`` as a location
    unconditionally, and ``MultiLocation.save_persistent``
    (``renpy/savelocation.py:619``) writes persistent data to EVERY location.
    A command-line ``--savedir`` therefore does NOT keep the worker from
    reading and writing the game-local ``saves`` directory — it must be moved
    aside for the run (same pattern as ``isolate_archives``).

    Returns ``(original, holding)`` or None when there is no saves dir.
    """
    saves = gamedir / "saves"
    if not saves.exists():
        return None
    dest = holding_dir / "game_saves"
    shutil.move(str(saves), str(dest))
    return (saves, dest)


def restore_game_saves(moved: tuple[Path, Path] | None) -> bool:
    """Put the original saves directory back.

    While it was moved aside the worker may have re-created the directory and
    written its own (fixture-only) persistent data there. That re-created
    directory contains only files this run produced, so it is removed before
    the original is restored. Returns True when a re-created directory was
    removed.
    """
    if moved is None:
        return False
    original, holding = moved
    removed_recreated = False
    if original.exists():
        # Any directory here was created by the worker during this run.
        shutil.rmtree(original, ignore_errors=True)
        removed_recreated = True
    if holding.exists():
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(holding), str(original))
    return removed_recreated


def read_spike_shard(shard: Path) -> list[dict[str, Any]]:
    """Read all JSON records from the engine's NDJSON shard."""
    records: list[dict[str, Any]] = []
    if not shard.exists():
        return records
    with shard.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                records.append(rec)
    return records


def summarize_records(
    records: list[dict[str, Any]],
    *,
    expected_cycles: int,
) -> SpikeResult:
    """Turn engine NDJSON records into a verdict with measurements."""
    result = SpikeResult(ok=False, verdict="NO-GO")
    meta_done: dict[str, Any] | None = None
    sdl_clicks = 0
    run_clicks = 0
    verified_hittests = 0
    disabled_focus_entries = 0
    guard_focus_entries = 0
    render_hashes: set[str] = set()
    render_unavailable = 0
    gate_visual_records = 0
    known_divergence_only = True

    for rec in records:
        rtype = rec.get("type")
        if rtype == "meta":
            if rec.get("event") == "started":
                result.started = True
            elif rec.get("event") == "done":
                meta_done = rec
        elif rtype == "capture":
            result.captures_detail.append(rec)
        elif rtype == "click":
            if rec.get("driver") == "sdl":
                sdl_clicks += 1
            elif rec.get("driver") == "run":
                run_clicks += 1
        elif rtype == "hittest":
            if rec.get("verified"):
                verified_hittests += 1
        elif rtype == "focus":
            for entry in rec.get("entries", []) or []:
                if entry.get("sensitive") is False:
                    disabled_focus_entries += 1
                if str(entry.get("action", "")).startswith("If("):
                    guard_focus_entries += 1
        elif rtype == "gate_visual":
            gate_visual_records += 1
            if not rec.get("equal"):
                known = all(
                    str(d).startswith(".forward_len")
                    for d in (rec.get("diffs") or [])
                )
                if not known:
                    known_divergence_only = False
        if rtype in ("gate_visual", "focus", "child_visual"):
            render = rec.get("render")
            if render == "unavailable" or render is None:
                render_unavailable += 1
            elif isinstance(render, str):
                render_hashes.add(render)

    if meta_done is not None:
        result.done_reason = str(meta_done.get("reason"))
        result.cycles = int(meta_done.get("cycles", 0) or 0)
        result.actions = int(meta_done.get("actions", 0) or 0)
        result.captures = int(meta_done.get("captures", 0) or 0)
        result.restores = int(meta_done.get("restores", 0) or 0)
        result.errors = int(meta_done.get("errors", 0) or 0)
        result.mismatches = list(meta_done.get("mismatches", []) or [])
        result.checkpoint_bytes = meta_done.get("checkpoint_bytes")
        result.timing = dict(meta_done.get("timing", {}) or {})
        result.rss = dict(meta_done.get("rss", {}) or {})
        result.hit_tests = int(meta_done.get("hit_tests", 0) or 0)
        result.hit_verified = int(meta_done.get("hit_verified", 0) or 0)

    reasons: list[str] = []
    if not result.started:
        reasons.append("engine never reached the fixture (no started meta)")
    if meta_done is None:
        reasons.append("engine never reported a done meta (crash/timeout)")
        result.verdict = "NO-GO"
        result.reasons = reasons
        return result

    complete = result.done_reason == "cycles-complete"
    if not complete:
        reasons.append(f"spike ended early: done={result.done_reason}")
    if result.cycles < expected_cycles:
        reasons.append(
            f"cycles {result.cycles} < requested {expected_cycles}"
        )
    if result.errors:
        reasons.append(f"{result.errors} engine-side errors recorded")
    # The engine only records mismatches it could not explain as the
    # documented roll-forward-cache clearing, so every entry here is real.
    unexpected_mismatches = list(result.mismatches)
    if unexpected_mismatches:
        reasons.append(
            f"{len(unexpected_mismatches)} unexplained checkpoint mismatches"
        )
    if verified_hittests < 1:
        reasons.append("no verified focus_at_point hit test")

    exact = (
        complete
        and result.cycles >= expected_cycles
        and not result.errors
        and not unexpected_mismatches
    )
    sdl_evidence = sdl_clicks >= 1 and verified_hittests >= 1
    render_evidence = bool(render_hashes) and render_unavailable == 0

    if exact and sdl_evidence and render_evidence:
        result.verdict = "GO"
    elif exact and not render_evidence:
        result.verdict = "optional-only"
        reasons.append(
            "checkpoints exact but rendered-frame evidence incomplete "
            f"(hashes={len(render_hashes)}, unavailable={render_unavailable})"
        )
    elif exact:
        result.verdict = "optional-only"
        reasons.append(
            "checkpoints exact but real-input evidence incomplete "
            f"(sdl_clicks={sdl_clicks}, verified_hittests={verified_hittests})"
        )
    else:
        result.verdict = "NO-GO"

    if known_divergence_only and gate_visual_records:
        reasons.append(
            "only documented divergence: restore clears the roll-forward "
            "cache (rollback.py force=True)"
        )
    result.reasons = reasons
    result.ok = result.verdict in ("GO", "optional-only")
    return result


def repair_persistent(config: CompositeConfig) -> dict[str, Any]:
    """Remove fixture-named keys from the game's real persistent data.

    Background: spike runs without game-saves isolation read the game-local
    ``saves`` location (``renpy/savelocation.py:695``) and quit-save added
    fixture ``_seen_ever`` entries to the user's persistent. This runs the
    engine's own machinery (headless command, no display, no game start) to
    delete every persistent-dict key containing "spike" and save the cleaned
    persistent back. Returns the removal report.
    """
    require_python3_runtime(config)
    exe = config.runtime_executable
    launcher = config.runtime_base / config.launcher_name
    if exe is None or not exe.exists() or not launcher.exists():
        return {"ok": False, "error": "runtime/launcher missing", "removed": []}

    gamedir = runtime_gamedir(config)
    # The report must outlive the TemporaryDirectory cleanup below.
    report_fd, report_name = tempfile.mkstemp(prefix="spike_repair_", suffix=".json")
    os.close(report_fd)
    report = Path(report_name)
    with tempfile.TemporaryDirectory(prefix="converter_spike_repair_") as td:
        tmp = Path(td)
        saves = tmp / "saves"
        saves.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["RENPY_SPIKE_REPAIR_OUT"] = str(report)
        env["SDL_AUDIODRIVER"] = SDLAUDIO_ENV
        env["RENPY_LESS_UPDATES"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # Full "run" launch (see the repair hook note): the callback fires at
        # the main menu, cleans the persistent, saves it back through
        # MultiLocation (which includes the REAL game-local saves dir), and
        # quits. --savedir gives the engine a clean primary save dir; the
        # game-local location still reads/writes the real persistent, which is
        # exactly what the repair needs.
        cmd = [str(exe), str(launcher), ".", "run", "--savedir", str(saves)]
        hook: Path | None = None
        try:
            hook = gamedir / REPAIR_HOOK_FILENAME
            remove_hook(hook)
            hook.write_text(build_repair_hook(), encoding="utf-8", newline="\n")
            proc = subprocess.run(
                cmd,
                cwd=str(config.runtime_base),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=300.0,
            )
            returncode = proc.returncode
            stderr_tail = (
                proc.stderr.decode("utf-8", "replace")[-800:]
                if proc.stderr
                else ""
            )
        except subprocess.TimeoutExpired:
            returncode = None
            stderr_tail = ""
        finally:
            if hook is not None:
                remove_hook(hook)

    payload: dict[str, Any] = {"ok": False, "removed": [], "returncode": returncode}
    if stderr_tail:
        payload["stderr_tail"] = stderr_tail
    try:
        loaded = json.loads(report.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            payload.update(loaded)
            payload["ok"] = True
    except (OSError, ValueError):
        pass
    finally:
        try:
            report.unlink()
        except OSError:
            pass
    return payload


def run_spike(
    config: CompositeConfig,
    out_dir: Path,
    *,
    cycles: int = DEFAULT_SPIKE_CYCLES,
    run_compare_cycles: int = DEFAULT_RUN_COMPARE_CYCLES,
    deadline_s: float = DEFAULT_SPIKE_DEADLINE_S,
    timeout: float | None = None,
) -> SpikeResult:
    """Run the disposable checkpoint spike in a staged Ren'Py worker."""
    require_python3_runtime(config)
    exe = config.runtime_executable
    launcher = config.runtime_base / config.launcher_name
    if exe is None or not exe.exists():
        return SpikeResult(
            ok=False,
            verdict="NO-GO",
            reasons=["runtime executable missing"],
        )
    if not launcher.exists():
        return SpikeResult(
            ok=False,
            verdict="NO-GO",
            reasons=["launcher missing"],
        )

    if timeout is None:
        timeout = deadline_s + 300.0

    out_dir.mkdir(parents=True, exist_ok=True)
    # The engine's cwd is the runtime base, so the shard path MUST be
    # absolute or the worker cannot open it.
    out_dir = out_dir.resolve()
    shard = out_dir / "explorer_spike.ndjson"
    log_path = out_dir / "spike.worker.log"
    if shard.exists():
        shard.unlink()

    env = os.environ.copy()
    # NOTE: no SDL_VIDEODRIVER override — pygame_sdl2 cannot create a window
    # under the dummy driver on this setup (same constraint as the existing
    # playthrough smoke test), so a real window opens for the run.
    env.update(
        {
            "SDL_AUDIODRIVER": SDLAUDIO_ENV,
            "RENPY_LESS_UPDATES": "1",
            "PYTHONIOENCODING": "utf-8",
            "RENPY_SPIKE_OUT": str(shard),
            "RENPY_SPIKE_CYCLES": str(int(cycles)),
            "RENPY_SPIKE_RUN_COMPARE": str(int(run_compare_cycles)),
            "RENPY_SPIKE_DEADLINE_S": str(float(deadline_s)),
        }
    )

    started = time.monotonic()
    timed_out = False
    returncode: int | None = None
    hook: Path | None = None
    result: SpikeResult | None = None
    with tempfile.TemporaryDirectory(
        prefix="converter_explorer_spike_"
    ) as td:
        tmp = Path(td)
        saves = tmp / "saves"
        scratch = tmp / "scratch"
        saves.mkdir(parents=True, exist_ok=True)
        scratch.mkdir(parents=True, exist_ok=True)
        env["RENPY_SPIKE_TMP"] = str(scratch)
        # Command-line --savedir: applied in renpy/main.py:490 BEFORE
        # renpy.persistent.init(), so the worker's persistent data is fully
        # isolated from the staged game and any real user saves.
        cmd = [
            str(exe),
            str(launcher),
            ".",
            "run",
            "--savedir",
            str(saves),
        ]
        isolated: list[tuple[Path, Path]] = []
        moved_saves: tuple[Path, Path] | None = None
        holding = tmp / "archives"
        holding.mkdir()
        try:
            isolated = isolate_archives(runtime_gamedir(config), holding)
            moved_saves = isolate_game_saves(runtime_gamedir(config), holding)
            hook = runtime_gamedir(config) / SPIKE_HOOK_FILENAME
            # Remove any stale compiled hook so Ren'Py recompiles the fresh
            # .rpy (a leftover .rpyc with a newer mtime would shadow it).
            remove_hook(hook)
            hook.write_text(build_spike_hook(), encoding="utf-8", newline="\n")
            (out_dir / "last_spike_hook.rpy").write_text(
                hook.read_text(encoding="utf-8"), encoding="utf-8"
            )
            with open(log_path, "wb") as log_fh:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(config.runtime_base),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                )
                try:
                    returncode = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    proc.kill()
                    returncode = proc.wait()
        finally:
            if hook is not None:
                remove_hook(hook)
            restore_archives(isolated)
            restore_game_saves(moved_saves)

        elapsed = time.monotonic() - started
        records = read_spike_shard(shard)
        result = summarize_records(records, expected_cycles=int(cycles))
        result.shard_path = shard if records else None
        result.elapsed_host_s = round(elapsed, 2)
        result.returncode = returncode
        result.timed_out = timed_out
        result.worker_log_tail = _log_tail(log_path)[:LOG_TAIL_CHARS]
        if timed_out:
            result.reasons.append(
                f"host timeout after {timeout:.0f}s (worker killed)"
            )
            result.verdict = "NO-GO"
            result.ok = False

    assert result is not None
    return result
