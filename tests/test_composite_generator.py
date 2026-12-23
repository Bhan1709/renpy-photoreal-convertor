from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

from converter.composite.generator import CompositeGenerator


def _write_png(path: Path, color=(255, 0, 0, 255)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (16, 16), color).save(path)


def test_unused_render_prune_preserves_execution_dependency_closure() -> None:
    from converter.composite.generator import _prune_unused_composites
    from converter.composite.merge import RuntimeComposite, RuntimeState
    from converter.composite.models import ComponentRef

    def rec(
        name: str,
        *,
        usages: list[dict] | None = None,
        metadata: dict | None = None,
        coverage: str = "runtime-resolved",
        component: ComponentRef | None = None,
    ) -> RuntimeComposite:
        return RuntimeComposite(
            name=name,
            tag=name,
            kind="layeredimage",
            character=None,
            states=[
                RuntimeState(
                    "",
                    [component or ComponentRef(source=f"{name}.png", kind="file")],
                    {"coverage": coverage},
                )
            ],
            usages=usages or [],
            components=[],
            metadata={"renderable": True, **(metadata or {})},
        )

    parent = rec(
        "parent",
        usages=[{"statement": "show"}],
        metadata={"nested_images": ["child"]},
        component=ComponentRef(source="child", kind="image"),
    )
    first_child = rec("child")
    duplicate_child = rec("child")
    witnessed = rec("dynamic", coverage="playthrough")
    unused = rec("unused")

    assert _prune_unused_composites(
        [parent, first_child, duplicate_child, witnessed, unused]
    ) == 1
    assert all(
        candidate.metadata["renderable"]
        for candidate in (parent, first_child, duplicate_child, witnessed)
    )
    assert unused.metadata["renderable"] is False
    assert unused.metadata["unused"] is True


def test_static_pipeline_skips_unconsumed_composites_by_default(
    tmp_path: Path,
) -> None:
    """A definition no script can display and no used composite includes
    must not be rendered: the output could never be consumed by a rewrite."""
    from dataclasses import replace

    from converter.composite.config import CompositeConfig

    project = tmp_path
    game = project / "game"
    _write_png(game / "chars/eileen/base.png")
    _write_png(game / "bg/orphan.png")
    _write_png(game / "bg/panel.png", (0, 0, 255, 255))
    (game / "characters.rpy").write_text(
        "define e = Character(\"Eileen\", image=\"eileen\")\n"
        "layeredimage eileen:\n"
        "    always:\n"
        "        \"chars/eileen/base.png\"\n",
        encoding="utf-8",
    )
    (game / "script.rpy").write_text(
        "image orphan = \"bg/orphan.png\"\n"
        "image panel = \"bg/panel.png\"\n"
        "label start:\n"
        "    show eileen\n"
        "screen panelScreen:\n"
        "    add \"panel\"\n",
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

    summary = CompositeGenerator(cfg).run(mode="static", clean=True)
    # eileen (static show) and panel (screen add) are consumption roots;
    # orphan has no consumption path anywhere and is skipped.
    assert summary["composites_rendered"] == 2
    assert summary["composites_skipped"] == 1
    assert (project / "out/shared/panel.webp").exists()
    assert not (project / "out/shared/orphan.webp").exists()
    comps = json.loads(
        (project / "reports/composites.json").read_text(encoding="utf-8")
    )
    orphan = next(r for r in comps["composites"] if r["name"] == "orphan")
    assert orphan["status"] == "skipped"
    assert "no execution usage or inclusion" in (orphan.get("error") or "")

    enabled = CompositeGenerator(replace(cfg, render_unused=True)).run(
        mode="static", clean=True
    )
    assert enabled["composites_rendered"] == 3
    assert (project / "out/shared/orphan.webp").exists()


def test_runtime_pipeline_prunes_unconsumed_composites_by_default(
    tmp_path: Path, monkeypatch
) -> None:
    """The runtime pipeline's execution closure must also be flag-gated:
    default prunes the unconsumed definition, the override renders it."""
    from dataclasses import replace

    from converter.composite.config import CompositeConfig

    game = tmp_path / "game"
    _write_png(game / "images/demo.png")
    _write_png(game / "images/orphan.png", (0, 0, 255, 255))
    _write_png(game / "images/latent.png", (0, 255, 0, 255))
    _write_png(game / "images/panel.png", (255, 255, 0, 255))
    (game / "script.rpy").write_text(
        "label start:\n"
        "    show demo\n"
        "\n"
        "label later:\n"
        "    scene latent with fade\n"
        "\n"
        "screen panelScreen:\n"
        "    add \"panel\"\n",
        encoding="utf-8",
    )
    output_dir = game / "composites"
    report_dir = output_dir / "reports"
    cfg = CompositeConfig(
        config_path=tmp_path / "config.json",
        game_folder=game,
        source_path=game,
        runtime_base=tmp_path,
        runtime_executable=None,
        runtime_version="",
        launcher_name="",
        active_script_set=("script.rpy",),
        output_dir=output_dir,
        report_dir=report_dir,
        raw={},
    )
    source = report_dir / "shards" / "introspect.ndjson"
    source.parent.mkdir(parents=True)
    records = [
        {
            "type": "meta",
            "partial": True,
            "coverage": {"carried_total_cap_exceeded": True},
            "screen_width": 1920,
            "screen_height": 1080,
        },
        {
            "type": "image_def",
            "name": "demo",
            "tag": "demo",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/demo.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "demo",
            "tag": "demo",
            "attributes": [],
            "cumulative_attrs": [],
            "source_file": "game/script.rpy",
            "line": 2,
            "label": "start",
        },
        {
            "type": "image_def",
            "name": "orphan",
            "tag": "orphan",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/orphan.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
        {
            "type": "image_def",
            "name": "latent",
            "tag": "latent",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/latent.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
        {
            "type": "image_def",
            "name": "panel",
            "tag": "panel",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/panel.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
    ]
    source.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )

    def fail_engine(*args, **kwargs):
        raise AssertionError("Ren'Py introspection must not run during explicit reuse")

    monkeypatch.setattr(
        "converter.composite.generator.run_introspection", fail_engine
    )
    summary = CompositeGenerator(cfg).run(
        mode="both",
        clean=True,
        workers=1,
        playthrough=False,
        gui_filter="off",
        introspection_shard=source,
    )
    # demo has a runtime usage; latent and panel are static display /
    # screen-add consumption roots; orphan has no consumption path at all.
    assert summary["composites_rendered"] == 3
    assert (output_dir / "shared/latent.webp").exists()
    assert (output_dir / "shared/panel.webp").exists()
    assert not (output_dir / "shared/orphan.webp").exists()

    enabled = CompositeGenerator(replace(cfg, render_unused=True)).run(
        mode="both",
        clean=True,
        workers=1,
        playthrough=False,
        gui_filter="off",
        introspection_shard=source,
    )
    assert enabled["composites_rendered"] == 4
    assert (output_dir / "shared/orphan.webp").exists()


def test_unused_prune_treats_static_consumption_evidence_as_roots() -> None:
    """Static display evidence must keep a definition render-eligible even
    when the bounded walk never captured a usage for it."""
    from converter.composite.generator import _prune_unused_composites
    from converter.composite.merge import RuntimeComposite, RuntimeState
    from converter.composite.models import ComponentRef

    def rec(name: str) -> RuntimeComposite:
        return RuntimeComposite(
            name=name,
            tag=name,
            kind="layeredimage",
            character=None,
            states=[
                RuntimeState(
                    "",
                    [ComponentRef(source=f"{name}.png", kind="file")],
                    {"coverage": "runtime-resolved"},
                )
            ],
            usages=[],
            components=[],
            metadata={"renderable": True},
        )

    statically_shown = rec("bgSideDorm1")
    dead = rec("monsterTarget11")

    assert (
        _prune_unused_composites([statically_shown, dead], {"bgSideDorm1"}) == 1
    )
    assert statically_shown.metadata["renderable"] is True
    assert "unused" not in statically_shown.metadata
    assert dead.metadata["renderable"] is False
    assert dead.metadata["unused"] is True


def test_runtime_pipeline_derives_character_associations(
    tmp_path: Path, monkeypatch
) -> None:
    """The runtime pipeline populates composite_characters from the shard:
    a say by a resolved speaker over the speaker's own sprite verifies."""
    from converter.composite.config import CompositeConfig

    game = tmp_path / "game"
    _write_png(game / "images/demo.png")
    _write_png(game / "images/ha.png", (0, 255, 0, 255))
    (game / "script.rpy").write_text(
        'label start:\n    show demo\n    show ha\n    h "Hi"\n',
        encoding="utf-8",
    )
    output_dir = game / "composites"
    report_dir = output_dir / "reports"
    cfg = CompositeConfig(
        config_path=tmp_path / "config.json",
        game_folder=game,
        source_path=game,
        runtime_base=tmp_path,
        runtime_executable=None,
        runtime_version="",
        launcher_name="",
        active_script_set=("script.rpy",),
        output_dir=output_dir,
        report_dir=report_dir,
        raw={},
    )
    source = report_dir / "shards" / "introspect.ndjson"
    source.parent.mkdir(parents=True)
    records = [
        {
            "type": "meta",
            "partial": True,
            "coverage": {"carried_total_cap_exceeded": True},
            "screen_width": 1920,
            "screen_height": 1080,
        },
        {
            "type": "character",
            "variable": "h",
            "name": "Hazel",
            "image_tag": "ha",
            "aliases": ["Haz"],
            "speaker_variables": ["h"],
        },
        {
            "type": "image_def",
            "name": "demo",
            "tag": "demo",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/demo.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "demo",
            "tag": "demo",
            "attributes": [],
            "cumulative_attrs": [],
            "source_file": "game/script.rpy",
            "line": 2,
            "label": "start",
        },
        {
            "type": "image_def",
            "name": "ha",
            "tag": "ha",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/ha.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "ha",
            "tag": "ha",
            "attributes": [],
            "cumulative_attrs": [],
            "source_file": "game/script.rpy",
            "line": 3,
            "label": "start",
        },
        {
            "type": "usage",
            "statement": "say",
            "speaker": "h",
            "tag": "ha",
            "attributes": [],
            "source_file": "game/script.rpy",
            "line": 4,
            "label": "start",
        },
    ]
    source.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )

    def fail_engine(*args, **kwargs):
        raise AssertionError("Ren'Py introspection must not run during explicit reuse")

    monkeypatch.setattr(
        "converter.composite.generator.run_introspection", fail_engine
    )
    summary = CompositeGenerator(cfg).run(
        mode="both",
        clean=True,
        workers=1,
        playthrough=False,
        gui_filter="off",
        introspection_shard=source,
    )

    association = summary["association"]
    assert association["ok"] is True
    # ha↔Hazel verified (own-sprite say) + demo↔Hazel grounded (Hazel spoke
    # while demo was displayed).
    assert association["composite_character_links"] == 2
    assert association["derived"]["verified_links"] == 1
    assert association["derived"]["grounded_links"] == 1
    assert association["aliases_resolved"] >= 1
    # The derivation must persist: verify from a fresh readonly connection.
    from converter.composite.storage import connect as storage_connect

    fresh = storage_connect(report_dir / "matrix.sqlite", readonly=True)
    persisted = fresh.execute(
        "SELECT COUNT(*) FROM composite_characters"
    ).fetchone()[0]
    fresh.close()
    assert persisted == 2


def test_runtime_run_forwards_explicit_introspection_shard(
    tmp_path: Path, monkeypatch
) -> None:
    from converter.composite.config import load_composite_config

    generator = CompositeGenerator(load_composite_config())
    captured: dict[str, object] = {}

    def fake_runtime(**kwargs):
        captured.update(kwargs)
        return {"engine": "runtime"}

    monkeypatch.setattr(generator, "_run_runtime", fake_runtime)
    shard = tmp_path / "introspect.ndjson"
    assert generator.run(mode="both", introspection_shard=shard) == {
        "engine": "runtime"
    }
    assert captured["introspection_shard"] == shard


def test_runtime_pipeline_reuses_shard_without_calling_engine(
    tmp_path: Path, monkeypatch
) -> None:
    from dataclasses import replace

    from converter.composite.config import load_composite_config

    game = tmp_path / "game"
    _write_png(game / "images" / "demo.png")
    (game / "script.rpy").write_text(
        "label start:\n    show demo\n",
        encoding="utf-8",
    )
    output_dir = game / "composites"
    report_dir = output_dir / "reports"
    cfg = replace(
        load_composite_config(),
        game_folder=game,
        source_path=game,
        runtime_base=tmp_path,
        runtime_executable=None,
        output_dir=output_dir,
        report_dir=report_dir,
        active_script_set=("script.rpy",),
    )
    source = report_dir / "shards" / "introspect.ndjson"
    source.parent.mkdir(parents=True)
    records = [
        {
            "type": "meta",
            "partial": True,
            "coverage": {"carried_total_cap_exceeded": True},
            "screen_width": 1920,
            "screen_height": 1080,
        },
        {
            "type": "image_def",
            "name": "demo",
            "tag": "demo",
            "kind": "simple",
            "components": [
                {"kind": "file", "source": "images/demo.png", "x": 0, "y": 0}
            ],
            "states": [],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "demo",
            "tag": "demo",
            "attributes": [],
            "cumulative_attrs": [],
            "source_file": "game/script.rpy",
            "line": 2,
            "label": "start",
        },
    ]
    source.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )

    def fail_engine(*args, **kwargs):
        raise AssertionError("Ren'Py introspection must not run during explicit reuse")

    monkeypatch.setattr(
        "converter.composite.generator.run_introspection", fail_engine
    )
    witness_shards = []
    for index in (1, 2):
        witness = tmp_path / f"witness-{index}.ndjson"
        witness.write_text(
            json.dumps({"type": "state", "tag": f"witness{index}", "components": []})
            + "\n",
            encoding="utf-8",
        )
        witness_shards.append(witness)
    merge_calls: list[list[dict]] = []

    def fake_merge(composites, states):
        merge_calls.append(list(states))
        return 0

    monkeypatch.setattr("converter.composite.generator.merge_playthrough_states", fake_merge)
    summary = CompositeGenerator(cfg).run(
        mode="both",
        clean=True,
        workers=1,
        playthrough=False,
        playthrough_shards=tuple(witness_shards),
        gui_filter="off",
        introspection_shard=source,
    )

    assert len(merge_calls) == 1
    assert [state["tag"] for state in merge_calls[0]] == ["witness1", "witness2"]
    assert summary["playthrough"]["states"] == 2
    assert summary["playthrough"]["added"] == 0
    assert summary["composites_errored"] == 0
    assert summary["composites_rendered"] == 1
    assert summary["coverage_partial"] is True
    assert summary["introspection_reused"]["shard"] == str(source)
    assert summary["render_cache"]["misses"] == 1
    reused = report_dir / "shards" / "introspect.ndjson"
    assert reused.is_file()
    assert "preserved" not in reused.read_text(encoding="utf-8")
    assert json.loads(reused.read_text(encoding="utf-8").splitlines()[0])[
        "partial"
    ] is True
    for filename in (
        "characters.json",
        "composites.json",
        "scenes.json",
        "unresolved_review.json",
        "summary.json",
        "usage_index.json",
    ):
        assert not (report_dir / filename).exists()
    assert summary["storage"]["run_id"].startswith("composite-")
    assert summary["storage"]["lifecycle"] == "partial"
    database = report_dir / "matrix.sqlite"
    assert database.is_file()
    assert summary["storage"]["playthrough"] == {
        "shards": 2,
        "records_read": 2,
        "states": 0,
    }
    from converter.composite.storage import connect

    conn = connect(database, readonly=True)
    assert conn.execute("SELECT COUNT(*) FROM ingest_sources").fetchone()[0] == 3
    conn.close()

    exported = CompositeGenerator(cfg).run(
        mode="both",
        clean=False,
        workers=1,
        playthrough=False,
        playthrough_shards=tuple(witness_shards),
        gui_filter="off",
        introspection_shard=source,
        export_json=True,
    )
    assert exported["storage"]["run_id"] == summary["storage"]["run_id"]
    for filename in (
        "characters.json",
        "composites.json",
        "scenes.json",
        "unresolved_review.json",
        "summary.json",
        "usage_index.json",
    ):
        assert (report_dir / filename).is_file()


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


def test_cached_output_falls_back_to_copy_when_hardlink_fails(
    tmp_path: Path, monkeypatch
) -> None:
    from converter.composite.generator import _restore_cached_output

    cached = tmp_path / "cache" / "state.webp"
    cached.parent.mkdir()
    cached.write_bytes(b"cached-image")
    output = tmp_path / "other-volume" / "state.webp"

    def no_link(source, destination):
        raise OSError("cross-volume link")

    monkeypatch.setattr("converter.composite.generator.os.link", no_link)
    assert _restore_cached_output(cached, output) is True
    assert output.read_bytes() == b"cached-image"


def test_dedupe_output_files_aliases_all_duplicate_paths(tmp_path: Path) -> None:
    from converter.composite.generator import _dedupe_output_files

    output = tmp_path / "composites"
    output.mkdir()
    first = output / "first.webp"
    second = output / "second.webp"
    third = output / "third.webp"
    fourth = output / "fourth.png"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    third.write_bytes(b"unique")
    fourth.write_bytes(b"same")
    records = [
        {
            "name": "demo",
            "output_path": str(second),
            "states": [
                {"suffix": "__base", "output_path": str(first)},
                {"suffix": "__pt_site", "output_path": str(second)},
                {"suffix": "__pt_png", "output_path": str(fourth)},
            ],
        }
    ]

    removed = _dedupe_output_files(records, output)

    assert removed == 2
    assert first.exists()
    assert not second.exists()
    assert not fourth.exists()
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


def test_stage_runtime_copy_hardlinks_and_skips_converter_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parallel-playthrough runtime copy: hardlinked content, converter
    dirs excluded, rebuilt fresh on every call."""
    from converter.composite.config import CompositeConfig
    from converter.composite.runtime_export import stage_runtime_copy

    runtime = tmp_path / "runtime"
    (runtime / "game").mkdir(parents=True)
    (runtime / "renpy").mkdir()
    (runtime / "game" / "script.rpy").write_text("label start:\n    return\n", encoding="utf-8")
    (runtime / "game" / "saves").mkdir()
    (runtime / "game" / "saves" / "page_1.save").write_text("save", encoding="utf-8")
    (runtime / "renpy" / "__pycache__").mkdir()
    (runtime / "renpy" / "__pycache__" / "core.pyc").write_text("x", encoding="utf-8")
    (runtime / "game" / "composites").mkdir()
    (runtime / "game" / "composites" / "old.webp").write_text("old", encoding="utf-8")

    config = CompositeConfig(
        config_path=tmp_path / "config.json",
        game_folder=runtime / "game",
        source_path=runtime,
        runtime_base=runtime,
        runtime_executable=None,
        runtime_version="8.3.2",
        launcher_name="game.py",
        active_script_set=("script.rpy",),
        output_dir=tmp_path / "out",
        report_dir=tmp_path / "out" / "reports",
        raw={},
    )
    copy = stage_runtime_copy(config)
    try:
        # Content is hardlinked (same inode on link-capable filesystems).
        assert (copy / "game" / "script.rpy").read_text(encoding="utf-8") == (
            "label start:\n    return\n"
        )
        assert (copy / "game" / "script.rpy").stat().st_ino == (
            runtime / "game" / "script.rpy"
        ).stat().st_ino
        # Converter-owned dirs are excluded; worker data is not.
        assert not (copy / "game" / "composites").exists()
        assert (copy / "game" / "saves" / "page_1.save").exists()
        assert not (copy / "renpy" / "__pycache__").exists()
        # Editing the source never rewinds the copy: the tree is rebuilt
        # from scratch on the next call.
        (runtime / "game" / "script.rpy").write_text(
            "label start:\n    'edited'\n", encoding="utf-8"
        )
        copy2 = stage_runtime_copy(config)
        assert (copy2 / "game" / "script.rpy").read_text(encoding="utf-8") == (
            "label start:\n    'edited'\n"
        )
    finally:
        shutil.rmtree(copy, ignore_errors=True)
