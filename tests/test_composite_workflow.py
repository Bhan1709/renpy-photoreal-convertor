from __future__ import annotations

from pathlib import Path

from converter.composite.config import CompositeConfig
from converter.composite.storage import connect, create_run
from converter.composite.workflow import clean_generated, replay_sources, review_run


def _config(tmp_path: Path) -> CompositeConfig:
    output = tmp_path / "composites"
    return CompositeConfig(
        config_path=tmp_path / "config.json",
        game_folder=tmp_path,
        source_path=tmp_path,
        runtime_base=tmp_path,
        runtime_executable=None,
        runtime_version="",
        launcher_name="",
        active_script_set=(),
        output_dir=output,
        report_dir=output / "reports",
        raw={},
    )


def test_replay_sources_stages_report_local_witnesses_before_clean(tmp_path: Path) -> None:
    config = _config(tmp_path)
    shards = config.report_dir / "shards"
    introspection = shards / "introspect.ndjson"
    witness = shards / "targeted" / "example.ndjson"
    introspection.parent.mkdir(parents=True)
    witness.parent.mkdir(parents=True)
    introspection.write_text("{}\n", encoding="utf-8")
    witness.write_text('{"type":"state"}\n', encoding="utf-8")
    conn = connect(config.report_dir / "matrix.sqlite")
    create_run(conn, provider="test", run_id="run")
    for path in (introspection, witness):
        conn.execute(
            "INSERT INTO ingest_sources(run_id,path,sha256,records_read,complete) VALUES ('run',?,'x',1,1)",
            (str(path),),
        )
    old_introspection = tmp_path / "old" / "introspect.ndjson"
    old_introspection.parent.mkdir()
    old_introspection.write_text("{}\n", encoding="utf-8")
    conn.execute(
        "INSERT INTO ingest_sources(run_id,path,sha256,records_read,complete) VALUES ('run',?,'x',1,1)",
        (str(old_introspection),),
    )
    conn.commit()
    conn.close()

    replay = replay_sources(config)
    assert replay.introspection_shard == introspection
    assert len(replay.playthrough_shards) == 1
    staged = replay.playthrough_shards[0]
    assert staged != witness
    assert staged.is_file()
    assert "composite-cache" in staged.parts
    assert staged.read_text(encoding="utf-8") == witness.read_text(encoding="utf-8")

    removed = clean_generated(config)
    assert config.output_dir in removed
    assert not config.output_dir.exists()
    assert staged.is_file()
    clean_generated(config, include_cache=True)
    assert not staged.exists()


def test_review_run_classifies_errors_character_dialogue_and_usage_gaps(tmp_path: Path) -> None:
    config = _config(tmp_path)
    conn = connect(config.report_dir / "matrix.sqlite")
    create_run(conn, provider="test", run_id="run")
    conn.execute(
        "INSERT INTO definitions(definition_id,definition_key,run_id,name,tag,kind,raw_json) VALUES ('def','key','run','ha','ha','simple','{}')"
    )
    conn.execute(
        """
        INSERT INTO states(state_id,definition_id,state_key,visual_key,coverage,integrity,status,error)
        VALUES ('state','def','state-key','visual','registry-default','valid','error','missing components: a/b.png')
        """
    )
    conn.execute(
        "INSERT INTO characters(character_id,run_id,variable,display_name,image_tag) VALUES ('char','run','h','Hazel','ha')"
    )
    conn.execute(
        "INSERT INTO sites(site_id,source_file,source_line,statement) VALUES ('site','game/a.rpy',10,'show')"
    )
    conn.execute(
        "INSERT INTO definition_usages(usage_id,run_id,definition_id,site_id,raw_name,status,reason_json) VALUES ('usage','run',NULL,'site','ha','blocked-output','{\"reason\":\"no output\"}')"
    )
    conn.execute(
        "INSERT INTO sites(site_id,source_file,source_line,statement) VALUES ('say-site','game/a.rpy',20,'say')"
    )
    conn.execute(
        "INSERT INTO definition_usages(usage_id,run_id,definition_id,site_id,raw_name,status) VALUES ('say-usage','run',NULL,'say-site','h','non-visual-noop')"
    )
    conn.commit()
    conn.close()

    review = review_run(config.report_dir / "matrix.sqlite")
    assert review["run"]["run_id"] == "run"
    assert review["errors"] == [
        {"name": "ha", "state_key": "state-key", "error": "missing components: a/b.png"}
    ]
    assert len(review["missing_character_links"]) == 1
    assert review["missing_character_links"][0]["display_name"] == "Hazel"
    assert review["counts"]["say_sites"] == 1
    assert review["counts"]["dialogues"] == 0
    assert len(review["usage_gaps"]) == 1
    assert review["usage_gaps"][0]["status"] == "blocked-output"
