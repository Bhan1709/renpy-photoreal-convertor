"""Engine-backed effective-store grounding tests for runtime_export."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from converter.composite.config import CompositeConfig, load_composite_config


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed runtime grounding; set RUN_ENGINE_SMOKE=1 to run",
)
def test_runtime_states_capture_complete_effective_overrides(tmp_path: Path) -> None:
    from converter.composite.runtime_export import run_introspection

    staged = load_composite_config()
    assert staged.runtime_executable is not None
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    shutil.copytree(staged.runtime_base / "renpy", runtime / "renpy")
    shutil.copy2(
        staged.runtime_base / staged.launcher_name,
        runtime / staged.launcher_name,
    )
    game = runtime / "game"
    game.mkdir()
    for name in ("body.png", "face.png"):
        Image.new("RGBA", (2, 2), (20, 40, 60, 255)).save(game / name)
    (game / "test.rpy").write_text(
        """default outfit = 0
default mood = 0
layeredimage you:
    if outfit == 0:
        "body.png"
    elif outfit == 1:
        "body.png"
    if mood == 0:
        "face.png"
    elif mood == 1:
        "face.png"
label start:
    show you
    call screen _image_attributes
    $ outfit = 1
    $ mood = 1
    show you
    $ renpy.quit()
""",
        encoding="utf-8",
    )
    config = CompositeConfig(
        config_path=tmp_path / "config.json",
        game_folder=game,
        source_path=runtime,
        runtime_base=runtime,
        runtime_executable=staged.runtime_executable,
        runtime_version=staged.runtime_version,
        launcher_name=staged.launcher_name,
        active_script_set=("test.rpy",),
        output_dir=game / "composites",
        report_dir=game / "composites" / "reports",
        raw={},
    )
    result = run_introspection(config, tmp_path / "shard", timeout=60.0)
    assert result.ok, f"errors={result.errors}\nlog={result.worker_log_tail}"
    assert not any(
        error.startswith("screen-eval:_image_attributes") for error in result.errors
    ), result.errors

    records = [
        json.loads(line)
        for line in result.shard_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    definition = next(
        record
        for record in records
        if record.get("type") == "image_def" and record.get("name") == "you"
    )
    overrides = [
        state.get("symbolic_overrides") or {}
        for state in definition.get("states") or []
    ]
    assert overrides
    assert all(set(values) == {"outfit", "mood"} for values in overrides)
    assert {"outfit": "0", "mood": "0"} in overrides
    assert {"outfit": "1", "mood": "1"} in overrides
