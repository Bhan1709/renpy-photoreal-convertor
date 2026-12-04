"""End-to-end parity validation runner (Phase 4 acceptance gate).

Writes the parity probe hook into the staged game, runs the engine headless,
compares the engine renders against the pyvips composites, then removes the
probe. Usage from the CLI: ``--mode validate`` after a render, or:

    uv run python -m converter.composite.validation.validate_parity
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from ..config import load_composite_config
from .parity_check import run_checks

HOOK_NAME = "zzz_parity_probe.rpy"


def run_parity(quality: int = 75) -> int:
    cfg = load_composite_config()
    game_folder = cfg.game_folder
    runtime_base = cfg.runtime_base
    # The engine loads gamedir = runtime_base/game when it exists.
    gamedir = runtime_base / "game"
    if not gamedir.is_dir():
        gamedir = game_folder
    workdir = gamedir / "zzz_parity"

    hook_src = Path(__file__).parent / "parity_probe.rpy"
    hook_text = hook_src.read_text(encoding="utf-8").replace(
        "@@OUTDIR@@", workdir.as_posix()
    )
    hook_dst = gamedir / HOOK_NAME
    hook_dst.write_text(hook_text, encoding="utf-8")

    exe = cfg.runtime_executable
    launcher = runtime_base / cfg.launcher_name
    try:
        cmd = [str(exe), str(launcher), ".", "run"]
        subprocess.run(
            cmd,
            cwd=str(runtime_base),
            capture_output=True,
            timeout=240,
            check=False,
        )
    finally:
        for leftover in (hook_dst, hook_dst.with_suffix(".rpyc")):
            if leftover.exists():
                leftover.unlink()

    rc = run_checks(
        engine_dir=workdir,
        composites_dir=cfg.output_dir,
        quality=quality,
    )
    # Leave no artifacts in the runtime tree.
    shutil.rmtree(workdir, ignore_errors=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(run_parity())
