from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from converter.composite.generator import CompositeGenerator


def _write_png(path: Path, color=(255, 0, 0, 255)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (16, 16), color).save(path)


def test_generator_creates_manifests_and_renders(tmp_path: Path) -> None:
    project = tmp_path
    game = project / "game"
    game.mkdir()
    _write_png(game / "chars/eileen/base.png", (255, 0, 0, 255))
    _write_png(game / "chars/eileen/happy.png", (0, 255, 0, 128))
    (game / "characters.rpy").write_text(
        """
define e = Character("Eileen", image="eileen")
layeredimage eileen:
    always:
        "chars/eileen/base.png"
    if happy:
        "chars/eileen/happy.png"
""".lstrip(),
        encoding="utf-8",
    )
    (game / "script.rpy").write_text(
        """
label start:
    scene bg room
    show eileen happy
    e "Hi"
""".lstrip(),
        encoding="utf-8",
    )

    config = project / "config.json"
    config.write_text(
        json.dumps(
            {
                "game_folder": "game",
                "source_path": ".",
                "runtime_base": ".",
                "runtime_executable": "",
                "runtime_version": "",
                "launcher_name": "",
                "active_script_set": ["characters.rpy", "script.rpy"],
                "output_dir": "out",
                "report_dir": "reports",
            }
        ),
        encoding="utf-8",
    )

    # Run from project root context by monkeypatching config loader through direct class use.
    import converter.composite.config as cfg_mod
    from converter.composite.config import load_composite_config

    old_root = cfg_mod.PROJECT_ROOT
    cfg_mod.PROJECT_ROOT = project
    try:
        # reload path resolution by constructing via load after patching module constant is insufficient;
        # instead create config object manually through patched load using temp cwd expectation.
        cfg = load_composite_config(config)
    finally:
        cfg_mod.PROJECT_ROOT = old_root

    # Fix resolved paths: load_composite_config used patched PROJECT_ROOT only for _resolve? It captured module constant at import.
    # Simpler: build generator with manually constructed config.
    from converter.composite.config import CompositeConfig

    cfg = CompositeConfig(
        config_path=config,
        game_folder=game,
        source_path=project,
        runtime_base=project,
        runtime_executable=None,
        runtime_version="",
        launcher_name="",
        active_script_set=("characters.rpy", "script.rpy"),
        output_dir=project / "out",
        report_dir=project / "reports",
        raw={},
    )

    summary = CompositeGenerator(cfg).run()
    assert summary["composites_rendered"] >= 1

    chars = json.loads((project / "reports/characters.json").read_text(encoding="utf-8"))
    comps = json.loads((project / "reports/composites.json").read_text(encoding="utf-8"))
    scenes = json.loads((project / "reports/scenes.json").read_text(encoding="utf-8"))

    assert chars["schema"] == 1
    assert comps["schema"] == 1
    assert scenes["schema"] == 1
    assert any(c["image_tag"] == "eileen" for c in chars["characters"])
    eileen = next(r for r in comps["composites"] if r["name"] == "eileen")
    assert eileen["status"] == "rendered"
    assert eileen["character"] == "Eileen"
    assert any(u["statement"] == "show" for u in eileen["usages"])


def test_dedupe_output_files_aliases_all_duplicate_paths(tmp_path: Path) -> None:
    from converter.composite.generator import _dedupe_output_files

    output = tmp_path / "composites"
    output.mkdir()
    first = output / "first.webp"
    second = output / "second.webp"
    third = output / "third.webp"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    third.write_bytes(b"unique")
    records = [
        {
            "name": "demo",
            "output_path": str(second),
            "states": [
                {"suffix": "__base", "output_path": str(first)},
                {"suffix": "__pt_site", "output_path": str(second)},
            ],
        }
    ]

    removed = _dedupe_output_files(records, output)

    assert removed == 1
    assert first.exists()
    assert not second.exists()
    assert third.exists()
    assert records[0]["output_path"] == str(first.resolve())
    assert records[0]["states"][0]["output_path"] == str(first.resolve())
    assert records[0]["states"][1]["output_path"] == str(first.resolve())
    assert records[0]["states"][1]["duplicate_of"] == "demo__base"


def test_skip_reason_distinguishes_all_five_decisions() -> None:
    """Five different decisions must not collapse into one 'no visible
    layers' message (the part_of mislabel hid 102 parts as 'empty')."""
    from converter.composite.generator import _skip_reason

    gui_emptied = _skip_reason({"gui_emptied": True, "gui": {"mode": "all"}})
    assert "stripped by the components half" in gui_emptied

    eval_failed = _skip_reason(
        {"screen_eval_failed": "NameError: name 'dndCurrentAdventure' is not defined"}
    )
    assert "screen evaluation failed" in eval_failed
    assert "dndCurrentAdventure" in eval_failed

    unresolved = _skip_reason({"all_states_unresolved": True})
    assert "every planned state is unresolved" in unresolved

    part = _skip_reason({"part_of": ["drag_sample", "interactUI"]})
    assert part.startswith("part of drag_sample, interactUI")

    empty = _skip_reason({})
    assert "no visible layers" in empty
