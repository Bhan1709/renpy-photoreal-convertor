"""Host runner for the Phase-2 explorer vertical slice (real game).

Runs TWO isolated engine launches against the staged game:

1. **capture** — natural ``start`` label through the first ``call screen
   interactUI`` decision, one SDL-verified screen action, an exact in-memory
   checkpoint (``freeze`` + ``dump((roots, log))``) at the decision restored
   through ``loads`` + ``unfreeze(..., label="_explorer_after_load")`` with
   ``_greedy_rollback = False``, and the full route witness.
2. **replay** — the same route from a clean isolated start, driven ONLY by the
   witness's canonical SDL event groups (situation-guarded), compared against
   the capture's execution/visual keys.

Isolation per run (same discipline as the Phase-1 spike): unique command-line
``--savedir`` (applied before ``renpy.persistent.init()``), game-local
``game/saves`` moved aside (:func:`spike_runner.isolate_game_saves`), archive
isolation so extracted ``.rpa`` copies cannot collide with loose scripts, a
temporary hook removed again in ``finally``.

No git operations, no deletion of user outputs: everything lands in the
caller-provided output directory plus a ``TemporaryDirectory``.
"""

from __future__ import annotations

import json
import os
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
from . import protocol as slice_protocol
from .models import (
    HOOK_FILENAME,
    PROTOCOL_VERSION,
    ROUTE_SEED,
    compute_model_id,
)
from .route_hook import build_route_hook
from .spike_runner import isolate_game_saves, restore_game_saves

DEFAULT_DEADLINE_S = 420.0
DEFAULT_MAX_INTERACTIONS = 80
LOG_TAIL_CHARS = 6000
SDLAUDIO_ENV = "dummy"

ENV_PAD = 180.0  # host timeout headroom above the engine deadline


@dataclass
class EngineRun:
    """Raw outcome of one engine launch."""

    mode: str
    records: list[dict[str, Any]] = field(default_factory=list)
    problems: slice_protocol.ShardProblems | None = None
    started: dict[str, Any] | None = None
    done: dict[str, Any] | None = None
    shard: Path | None = None
    returncode: int | None = None
    timed_out: bool = False
    elapsed_host_s: float = 0.0
    log_tail: str = ""

    @property
    def done_reason(self) -> str | None:
        return str(self.done.get("reason")) if self.done else None


@dataclass
class VerticalSliceResult:
    """Full outcome of the vertical slice (capture + replay + summary)."""

    ok: bool
    complete: bool
    verdict: str  # "GO" | "NO-GO"
    reasons: list[str] = field(default_factory=list)
    capture: EngineRun | None = None
    replay: EngineRun | None = None
    capture_ok: bool = False
    replay_ok: bool = False
    coverage: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    witness_path: Path | None = None
    summary_path: Path | None = None
    elapsed_host_s: float = 0.0


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vs = sorted(float(v) for v in values)
    if len(vs) == 1:
        return round(vs[0], 6)
    idx = round(p * (len(vs) - 1))
    return round(vs[min(len(vs) - 1, idx)], 6)


def _timing_stats(timing: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, values in timing.items():
        if not isinstance(values, list):
            continue
        out[key] = {
            "n": len(values),
            "p50": _percentile(values, 0.5),
            "p95": _percentile(values, 0.95),
            "total": round(sum(float(v) for v in values), 6),
        }
    return out


def _run_engine(
    config: CompositeConfig,
    out_dir: Path,
    shard_name: str,
    log_name: str,
    *,
    mode: str,
    model_id: str,
    deadline_s: float,
    max_interactions: int,
    timeout: float,
    witness_in: Path | None = None,
) -> EngineRun:
    """One isolated engine launch with the temporary route hook."""
    exe = config.runtime_executable
    launcher = config.runtime_base / config.launcher_name
    run = EngineRun(mode=mode)
    if exe is None or not exe.exists():
        run.log_tail = "runtime executable missing"
        return run
    if not launcher.exists():
        run.log_tail = "launcher missing"
        return run

    out_dir = out_dir.resolve()
    shard = out_dir / shard_name
    log_path = out_dir / log_name
    if shard.exists():
        shard.unlink()

    env = os.environ.copy()
    # NOTE: no SDL_VIDEODRIVER override — pygame_sdl2 cannot create a window
    # under the dummy driver on this setup (same constraint as the existing
    # playthrough/spike), so a real window opens for the run.
    env.update(
        {
            "SDL_AUDIODRIVER": SDLAUDIO_ENV,
            "RENPY_LESS_UPDATES": "1",
            "PYTHONIOENCODING": "utf-8",
            "RENPY_ROUTE_OUT": str(shard),
            "RENPY_ROUTE_MODE": mode,
            "RENPY_ROUTE_MODEL_ID": model_id,
            "RENPY_ROUTE_SEED": str(ROUTE_SEED),
            "RENPY_ROUTE_DEADLINE_S": str(float(deadline_s)),
            "RENPY_ROUTE_MAX_INTERACTIONS": str(int(max_interactions)),
        }
    )
    if witness_in is not None:
        env["RENPY_ROUTE_WITNESS_IN"] = str(witness_in.resolve())

    started = time.monotonic()
    timed_out = False
    returncode: int | None = None
    hook: Path | None = None
    with tempfile.TemporaryDirectory(
        prefix="converter_route_slice_"
    ) as td:
        tmp = Path(td)
        saves = tmp / "saves"
        saves.mkdir(parents=True, exist_ok=True)
        cmd = [str(exe), str(launcher), ".", "run", "--savedir", str(saves)]
        isolated: list[tuple[Path, Path]] = []
        moved_saves: tuple[Path, Path] | None = None
        holding = tmp / "archives"
        holding.mkdir()
        try:
            isolated = isolate_archives(runtime_gamedir(config), holding)
            moved_saves = isolate_game_saves(runtime_gamedir(config), holding)
            hook = runtime_gamedir(config) / HOOK_FILENAME
            # Remove any stale compiled hook so Ren'Py recompiles the fresh
            # .rpy (a leftover .rpyc with a newer mtime would shadow it).
            remove_hook(hook)
            hook.write_text(build_route_hook(), encoding="utf-8", newline="\n")
            (out_dir / "last_route_hook.rpy").write_text(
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

    run.elapsed_host_s = round(time.monotonic() - started, 2)
    run.returncode = returncode
    run.timed_out = timed_out
    records, problems = slice_protocol.read_records(shard)
    run.records = records
    run.problems = problems
    run.shard = shard
    run.started = slice_protocol.meta_event(records, "started")
    run.done = slice_protocol.meta_event(records, "done")
    run.log_tail = _log_tail(log_path)[:LOG_TAIL_CHARS]
    if timed_out:
        run.records = []
        run.done = None
    return run


def _measurements(
    capture: EngineRun,
    replay: EngineRun,
    witness_path: Path | None,
    out_dir: Path,
) -> dict[str, Any]:
    cap_counts = (capture.done or {}).get("counts", {})
    rep_counts = (replay.done or {}).get("counts", {})
    return {
        "seed": ROUTE_SEED,
        "protocol_version": PROTOCOL_VERSION,
        "witness_path": str(witness_path) if witness_path else None,
        "capture": {
            "elapsed_host_s": capture.elapsed_host_s,
            "done_reason": capture.done_reason,
            "counts": cap_counts,
            "timing": _timing_stats((capture.done or {}).get("timing", {})),
            "checkpoint_bytes": (capture.done or {}).get("checkpoint_bytes"),
            "rss": (capture.done or {}).get("rss", {}),
            "shard_bytes": (
                capture.shard.stat().st_size if capture.shard and capture.shard.exists() else None
            ),
        },
        "replay": {
            "elapsed_host_s": replay.elapsed_host_s,
            "done_reason": replay.done_reason,
            "counts": rep_counts,
            "timing": _timing_stats((replay.done or {}).get("timing", {})),
            "rss": (replay.done or {}).get("rss", {}),
            "shard_bytes": (
                replay.shard.stat().st_size if replay.shard and replay.shard.exists() else None
            ),
        },
        "total_elapsed_host_s": round(capture.elapsed_host_s + replay.elapsed_host_s, 2),
    }


def run_vertical_slice(
    config: CompositeConfig,
    out_dir: Path,
    *,
    deadline_s: float = DEFAULT_DEADLINE_S,
    max_interactions: int = DEFAULT_MAX_INTERACTIONS,
    timeout: float | None = None,
) -> VerticalSliceResult:
    """Capture + replay the Phase-2 vertical slice on the staged game."""
    require_python3_runtime(config)
    out_dir.mkdir(parents=True, exist_ok=True)
    if timeout is None:
        timeout = deadline_s + ENV_PAD

    hook_text = build_route_hook()
    model_id = compute_model_id(hook_text)

    capture = _run_engine(
        config,
        out_dir,
        "route_capture.ndjson",
        "route_capture.worker.log",
        mode="capture",
        model_id=model_id,
        deadline_s=deadline_s,
        max_interactions=max_interactions,
        timeout=timeout,
    )

    reasons: list[str] = []
    capture_verdict = slice_protocol.validate_capture(
        capture.records, capture.problems or slice_protocol.ShardProblems()
    )
    reasons.extend(f"capture: {r}" for r in capture_verdict.reasons)
    if capture.timed_out:
        reasons.append(f"capture host timeout after {timeout:.0f}s (worker killed)")
    if capture.done is None:
        reasons.append(f"capture produced no done meta; tail={capture.log_tail[-800:]}")

    replay = EngineRun(mode="replay")
    replay_verdict = slice_protocol.ReplayVerdict(ok=False, reasons=["replay not run"])
    witness_path: Path | None = None

    witness_rec = slice_protocol.first_of_type(capture.records, "witness")
    witness_payload: dict[str, Any] | None = None
    if witness_rec is not None:
        try:
            witness = slice_protocol.normalize_witness(witness_rec)
            witness_payload = witness.to_json()
            witness_path = out_dir / "witness.json"
            witness_path.write_text(
                json.dumps(witness_payload, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        except slice_protocol.ProtocolError as exc:
            reasons.append(f"witness invalid: {exc}")
    else:
        reasons.append("capture emitted no witness record")

    if witness_payload is not None and not capture.timed_out:
        replay = _run_engine(
            config,
            out_dir,
            "route_replay.ndjson",
            "route_replay.worker.log",
            mode="replay",
            model_id=model_id,
            deadline_s=deadline_s,
            max_interactions=max_interactions,
            timeout=timeout,
            witness_in=witness_path,
        )
        replay_verdict = slice_protocol.validate_replay(
            replay.records,
            replay.problems or slice_protocol.ShardProblems(),
            witness=slice_protocol.normalize_witness(witness_payload),
            capture_visuals=slice_protocol.capture_visuals(capture.records),
            capture_execs=slice_protocol.capture_execs(capture.records),
            capture_groups=slice_protocol.normalize_event_groups(
                (witness_payload or {}).get("groups") or []
            ),
        )
        reasons.extend(f"replay: {r}" for r in replay_verdict.reasons)
        if replay.timed_out:
            reasons.append(f"replay host timeout after {timeout:.0f}s (worker killed)")

    decision_actions = len(
        [
            r
            for r in slice_protocol.records_of_type(capture.records, "action")
            if (r.get("hittest") or {}).get("verified")
            and r.get("driver") in ("sdl", "renpy.run+sdl")
        ]
    )
    coverage = slice_protocol.compute_coverage(
        capture_verdict,
        replay_verdict,
        actions_executed=decision_actions,
    )
    reasons.extend(coverage.reasons)

    measurements = _measurements(capture, replay, witness_path, out_dir)
    summary = slice_protocol.build_summary(
        coverage=coverage,
        capture=capture_verdict,
        replay=replay_verdict,
        capture_records=capture.records,
        replay_records=replay.records,
        capture_problems=capture.problems or slice_protocol.ShardProblems(),
        replay_problems=replay.problems or slice_protocol.ShardProblems(),
        witness_payload=witness_payload,
        measurements=measurements,
    )
    summary["reasons"] = reasons
    summary_path = out_dir / "run_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8",
    )
    (out_dir / "coverage.json").write_text(
        json.dumps(coverage.to_json(), ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    ok = coverage.complete
    return VerticalSliceResult(
        ok=ok,
        complete=coverage.complete,
        verdict="GO" if ok else "NO-GO",
        reasons=reasons,
        capture=capture,
        replay=replay,
        capture_ok=capture_verdict.ok,
        replay_ok=replay_verdict.ok,
        coverage=coverage.to_json(),
        summary=summary,
        witness_path=witness_path,
        summary_path=summary_path,
        elapsed_host_s=measurements["total_elapsed_host_s"],
    )
