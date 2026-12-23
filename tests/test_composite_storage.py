"""SQLite run-store lifecycle and resumable NDJSON ingestion tests."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from converter.composite.storage import (
    SCHEMA_VERSION,
    connect,
    create_run,
    database_checks,
    finalize_run,
    ingest_composites_manifest,
    ingest_shard,
    refresh_substitution_matrix,
    substitution_matrix,
    transaction,
    write_run_export,
)
from converter.composite.storage.cli import app as storage_app


def _new_db(tmp_path: Path, name: str = "run.sqlite") -> sqlite3.Connection:
    conn = connect(tmp_path / name)
    create_run(
        conn,
        provider="test",
        run_id="run",
        model_hash="model",
        hook_hash="hook",
    )
    return conn


def _write_shard(path: Path, records: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _sample_records() -> list[dict]:
    return [
        {
            "type": "meta",
            "hook_version": "test",
            "renpy_version": "Ren'Py 8.3.2",
            "partial": False,
            "coverage": {"carried_total_cap_exceeded": False},
        },
        {
            "type": "image_def",
            "name": "ha",
            "tag": "ha",
            "kind": "layeredimage",
            "components": [],
            "states": [
                {
                    "attrs": ["hb1"],
                    "state_tag": "hb1",
                    "coverage": "runtime-resolved",
                    "integrity": "valid",
                    "renderable": True,
                    "status": "rendered",
                    "output_path": "out/ha__hb1.webp",
                    "witness_id": "wit1",
                    "produced_by": [
                        {"file": "game/a.rpyc", "line": 10, "label": "start", "statement": "show"}
                    ],
                    "components": [
                        {"source": "a/body.png", "kind": "file", "zorder": 0},
                        {"source": "a/head1.png", "kind": "file", "zorder": 1},
                    ],
                },
                {
                    "attrs": [],
                    "state_tag": "default",
                    "coverage": "runtime-resolved",
                    "renderable": False,
                    "produced_by": [
                        {"file": "game/a.rpyc", "line": 20, "label": "start", "statement": "show"}
                    ],
                    "components": [{"source": "a/body.png", "kind": "file", "zorder": 0}],
                },
            ],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "ha hb1",
            "tag": "ha",
            "source_file": "game/a.rpy",
            "line": 10,
            "label": "start",
            "attributes": ["hb1"],
            "cumulative_attrs": ["hb1", "he1"],
        },
        {
            "type": "character",
            "variable": "h",
            "name": "Hazel",
            "image_tag": "ha",
        },
        {"type": "error", "where": "screen:test", "error": "benign"},
    ]


def test_schema_initializes_and_seeds_narrator(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION
    checks = database_checks(conn)
    assert checks.integrity == "ok"
    assert checks.foreign_key_violations == ()
    narrator = conn.execute(
        "SELECT display_name, is_system FROM characters WHERE character_id = 'narrator'"
    ).fetchone()
    assert narrator["display_name"] == "Narrator"
    assert narrator["is_system"] == 1


def test_canonical_json_fast_paths_match_extended_reference() -> None:
    from collections import UserDict
    from collections.abc import Mapping

    from converter.composite.storage.db import canonical_json

    class DictSubclass(dict):
        pass

    class ListSubclass(list):
        pass

    def reference(value: object) -> object:
        if isinstance(value, Mapping):
            return {str(key): reference(item) for key, item in value.items()}
        if isinstance(value, (set, frozenset)):
            return sorted((reference(item) for item in value), key=repr)
        if isinstance(value, (list, tuple)):
            return [reference(item) for item in value]
        if isinstance(value, Path):
            return str(value)
        return value

    payload = {
        "scalars": [None, True, False, 0, -2, 1.5, "text"],
        "exact_containers": ([1, {"nested"}], {"set", "values"}),
        "subclasses": [
            DictSubclass({3: [Path("game/a.rpy")]}),
            ListSubclass([1, 2, 3]),
        ],
        "mapping": UserDict({"path": Path("game/b.rpy")}),
        "non_string_keys": {10: "ten", 2: "two", None: "none", True: "bool"},
    }
    expected = json.dumps(
        reference(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    assert canonical_json(payload) == expected


def test_ingest_preserves_stable_ordered_visual_keys(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    stats = ingest_shard(conn, "run", shard, batch_size=2)

    assert stats.complete
    assert stats.records_read == len(_sample_records())
    assert stats.definitions == 1
    assert stats.states == 2
    assert stats.usages == 1
    assert stats.errors == 1

    states = conn.execute(
        """
        SELECT s.* FROM states s JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.name = 'ha' ORDER BY s.attrs_json
        """
    ).fetchall()
    assert len(states) == 2
    by_attrs = {row["attrs_json"]: row for row in states}
    assert by_attrs["[]"]["integrity"] == "unresolved"
    assert by_attrs["[]"]["status"] == "pending"
    assert json.loads(by_attrs['["hb1"]']["components_json"]) == [
        {"source": "a/body.png", "kind": "file", "zorder": 0},
        {"source": "a/head1.png", "kind": "file", "zorder": 1},
    ]
    assert by_attrs['["hb1"]']["visual_key"] != by_attrs["[]"]["visual_key"]

    usage = conn.execute("SELECT * FROM definition_usages").fetchone()
    assert usage["definition_id"] is not None
    assert usage["status"] == "pending"
    assert json.loads(usage["cumulative_attrs_json"]) == ["hb1", "he1"]

    source_sites = conn.execute(
        """
        SELECT ss.site_id, st.source_file, st.source_line
        FROM state_sites ss JOIN sites st ON st.site_id = ss.site_id
        ORDER BY st.source_line
        """
    ).fetchall()
    assert [(row["source_file"], row["source_line"]) for row in source_sites] == [
        ("game/a.rpyc", 10),
        ("game/a.rpyc", 20),
    ]


def test_visual_keys_ignore_zorder_numbers_and_semantic_fields(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "attrs": ["hb1"],
            "coverage": "runtime-resolved",
            "components": [
                {
                    "source": "a/body.png",
                    "kind": "file",
                    "x": 0,
                    "y": 0,
                    "zorder": 0,
                    "group": "body",
                    "attribute": "body",
                },
                {
                    "source": "a/head1.png",
                    "kind": "file",
                    "x": 0,
                    "y": 0,
                    "zorder": 1,
                    "group": "Head",
                    "attribute": "hb1",
                },
                {
                    "source": "a/head1.png",
                    "kind": "file",
                    "x": 0,
                    "y": 0,
                    "zorder": 2,
                    "group": "Head",
                    "attribute": "hb1",
                },
            ],
            "produced_by": [{"file": "game/a.rpyc", "line": 10, "label": "start"}],
        },
        {
            "attrs": ["hb2"],
            "coverage": "playthrough",
            "components": [
                {"source": "a/body.png", "kind": "file"},
                {"source": "a/head1.png", "kind": "file", "zorder": 1},
            ],
            "produced_by": [{"file": "game/a.rpyc", "line": 20, "label": "start"}],
        },
    ]
    shard = _write_shard(tmp_path / "visual_semantics.ndjson", records)
    ingest_shard(conn, "run", shard)

    visual_keys = {
        row["attrs_json"]: row["visual_key"]
        for row in conn.execute(
            """
            SELECT s.attrs_json, s.visual_key FROM states s
            JOIN definitions d ON d.definition_id = s.definition_id
            WHERE d.name = 'ha'
            """
        )
    }
    assert len(visual_keys) == 2
    assert len(set(visual_keys.values())) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows path identity is case-insensitive")
def test_visual_keys_use_windows_path_identity() -> None:
    from converter.composite.storage.ingest import visual_components

    upper = visual_components(
        [{"source": "chars/penelope/ArmL/ArmL4.png", "kind": "file"}]
    )
    lower = visual_components(
        [{"source": "chars/penelope/armL/armL4.png", "kind": "file"}]
    )
    assert upper == lower


def test_visual_keys_normalize_repeated_source_separators() -> None:
    from converter.composite.storage.ingest import visual_components

    doubled = visual_components(
        [{"source": "bgs/pool/broken//bgPoolMorning.jpg", "kind": "file"}]
    )
    single = visual_components(
        [{"source": "bgs/pool/broken/bgPoolMorning.jpg", "kind": "file"}]
    )
    assert doubled == single


def test_ingest_is_resumable_without_duplicate_rows(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    first = ingest_shard(conn, "run", shard, batch_size=1)
    assert first.complete
    before = conn.execute("SELECT COUNT(*) FROM states").fetchone()[0]

    second = ingest_shard(conn, "run", shard, batch_size=1)
    after = conn.execute("SELECT COUNT(*) FROM states").fetchone()[0]

    assert second.already_complete
    assert second.records_read == 0
    assert before == after == 2


def test_changed_shard_cannot_resume_the_same_run(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    assert ingest_shard(conn, "run", shard).complete
    changed = _write_shard(tmp_path / "shard.ndjson", _sample_records()[:-1])
    with pytest.raises(ValueError, match="Shard changed"):
        ingest_shard(conn, "run", changed)


def test_runtime_storage_checkpoint_skips_unchanged_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from converter.composite.storage import pipeline

    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    witness = _write_shard(tmp_path / "witness.ndjson", _sample_records())
    kwargs = {
        "database": tmp_path / "runtime.sqlite",
        "run_id": "runtime-run",
        "shard_path": shard,
        "composite_payload": [],
        "game_folder": tmp_path / "game",
        "options": {},
        "run_summary": {},
        "playthrough_shards": (witness,),
    }
    first = pipeline.persist_runtime_run(**kwargs)
    assert first["no_op"] is False

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("an exact checkpoint replay performed derived work")

    for name in (
        "ingest_shard",
        "ingest_composites_payload",
        "refresh_substitution_matrix",
        "finalize_run",
        "database_checks",
    ):
        monkeypatch.setattr(pipeline, name, forbidden)

    second = pipeline.persist_runtime_run(**kwargs)
    assert second["no_op"] is True
    for key in (
        "lifecycle",
        "apply_ready",
        "blockers",
        "ingest",
        "playthrough",
        "manifest",
        "matrix",
        "integrity",
        "foreign_key_violations",
        "timings",
    ):
        assert second[key] == first[key]


def test_runtime_storage_checkpoint_rebuilds_for_changed_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from converter.composite.storage import pipeline

    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    kwargs = {
        "database": tmp_path / "runtime.sqlite",
        "run_id": "runtime-run",
        "shard_path": shard,
        "composite_payload": [],
        "game_folder": tmp_path / "game",
        "options": {},
        "run_summary": {},
    }
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is False

    refreshes = 0
    original_refresh = pipeline.refresh_substitution_matrix

    def counted_refresh(*args: object, **kwargs: object) -> object:
        nonlocal refreshes
        refreshes += 1
        return original_refresh(*args, **kwargs)

    monkeypatch.setattr(pipeline, "refresh_substitution_matrix", counted_refresh)
    kwargs["composite_payload"] = {"composites": []}
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is False
    assert refreshes == 1
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is True
    assert refreshes == 1


def test_runtime_storage_checkpoint_includes_witness_evidence(tmp_path: Path) -> None:
    from converter.composite.storage import pipeline

    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    first_witness = _write_shard(tmp_path / "witness-a.ndjson", _sample_records())
    changed_records = _sample_records()[:-1]
    second_witness = _write_shard(tmp_path / "witness-b.ndjson", changed_records)
    kwargs = {
        "database": tmp_path / "runtime.sqlite",
        "run_id": "runtime-run",
        "shard_path": shard,
        "composite_payload": [],
        "game_folder": tmp_path / "game",
        "options": {},
        "run_summary": {},
        "playthrough_shards": (first_witness,),
    }
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is False

    kwargs["playthrough_shards"] = (second_witness,)
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is False
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is True


def test_runtime_storage_checkpoint_recovers_from_incomplete_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from converter.composite.storage import pipeline

    database = tmp_path / "runtime.sqlite"
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    kwargs = {
        "database": database,
        "run_id": "runtime-run",
        "shard_path": shard,
        "composite_payload": [],
        "game_folder": tmp_path / "game",
        "options": {},
        "run_summary": {},
    }
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is False
    conn = connect(database)
    metrics = json.loads(
        conn.execute(
            "SELECT metrics_json FROM runs WHERE run_id = 'runtime-run'"
        ).fetchone()[0]
    )
    metrics["derived_checkpoint"]["complete"] = False
    conn.execute(
        "UPDATE runs SET metrics_json = ? WHERE run_id = 'runtime-run'",
        (json.dumps(metrics),),
    )
    conn.commit()
    conn.close()

    refreshes = 0
    original_refresh = pipeline.refresh_substitution_matrix

    def counted_refresh(*args: object, **kwargs: object) -> object:
        nonlocal refreshes
        refreshes += 1
        return original_refresh(*args, **kwargs)

    monkeypatch.setattr(pipeline, "refresh_substitution_matrix", counted_refresh)
    assert pipeline.persist_runtime_run(**kwargs)["no_op"] is False
    assert refreshes == 1


def test_invalid_states_cannot_be_marked_rendered(tmp_path: Path) -> None:
    conn = connect(tmp_path / "bad.sqlite")
    info = create_run(conn, provider="test")
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', ?, 'ha', 'ha', 'layeredimage', 'full-composite', '{}')
        """,
        (info.run_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, visual_key, components_json,
                coverage, integrity, standalone_eligibility, status, metadata_json
            ) VALUES (
                'bad', 'def1', 'key', 'visual', '[]', 'runtime-resolved',
                'invalid-incomplete', 'full-composite', 'rendered', '{}'
            )
            """
        )


def test_part_only_states_cannot_become_rendered(tmp_path: Path) -> None:
    conn = connect(tmp_path / "part.sqlite")
    info = create_run(conn, provider="test")
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', ?, 'makeup', 'makeup', 'layeredimage', 'part-only', '{}')
        """,
        (info.run_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, visual_key, components_json,
                coverage, integrity, standalone_eligibility, status, metadata_json
            ) VALUES (
                'bad', 'def1', 'key', 'visual', '[]', 'runtime-resolved',
                'valid', 'part-only', 'rendered', '{}'
            )
            """
        )


def test_finalize_requires_no_frontier_or_unresolved_state(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    with transaction(conn):
        conn.execute(
            "INSERT INTO frontiers VALUES (?, 'checkpoint', 'open', 'cap', NULL, '{}')", ("run",)
        )
    result = finalize_run(conn, "run")
    assert result.lifecycle == "partial"
    assert result.apply_ready is False
    assert any("frontier" in blocker for blocker in result.blockers)

    with conn:
        conn.execute("DELETE FROM frontiers")
    result = finalize_run(conn, "run")
    assert result.lifecycle == "complete"
    assert result.apply_ready is False  # usage coverage is separate from exploration


def test_finalization_is_atomic_and_preserves_prior_state(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    with transaction(conn):
        conn.execute(
            "INSERT INTO frontiers VALUES (?, 'checkpoint', 'open', 'cap', NULL, '{}')", ("run",)
        )
    finalize_run(conn, "run")
    row = conn.execute("SELECT lifecycle FROM runs WHERE run_id = 'run'").fetchone()
    assert row["lifecycle"] == "partial"
    checks = database_checks(conn)
    assert checks.integrity == "ok"


def test_batched_resume_preserves_definition_and_usage_ordinals(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records: list[dict] = [{"type": "meta", "partial": False}]
    for index in range(3):
        tag = f"def{index}"
        records.append(
            {
                "type": "image_def",
                "name": tag,
                "tag": tag,
                "kind": "screen",
                "components": [],
                "states": [],
            }
        )
        records.append(
            {
                "type": "usage",
                "statement": "show",
                "name": tag,
                "tag": tag,
                "source_file": f"game/{index}.rpy",
                "line": index + 1,
                "label": "start",
            }
        )
    shard = _write_shard(tmp_path / "multi.ndjson", records)
    stats = ingest_shard(conn, "run", shard, batch_size=1)

    assert stats.definitions == 3
    assert stats.usages == 3
    definition_ids = {
        row["definition_id"] for row in conn.execute("SELECT definition_id FROM definitions")
    }
    assert len(definition_ids) == 3
    usage_ids = {
        row["usage_id"] for row in conn.execute("SELECT usage_id FROM definition_usages")
    }
    assert len(usage_ids) == 3
    assert conn.execute(
        "SELECT COUNT(*) FROM definition_usages WHERE definition_id IS NULL"
    ).fetchone()[0] == 0


def test_parent_batching_initializes_ordinals_once_per_batch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records: list[dict] = [{"type": "meta", "partial": False}]
    for index in range(3):
        tag = f"def{index}"
        records.extend(
            [
                {
                    "type": "image_def",
                    "name": tag,
                    "tag": tag,
                    "kind": "screen",
                    "components": [],
                    "states": [],
                },
                {
                    "type": "usage",
                    "statement": "show",
                    "name": tag,
                    "tag": tag,
                    "source_file": f"game/{index}.rpy",
                    "line": index + 1,
                    "label": "start",
                },
            ]
        )
    shard = _write_shard(tmp_path / "parent-batch.ndjson", records)
    statements: list[str] = []
    conn.set_trace_callback(statements.append)

    stats = ingest_shard(conn, "run", shard, batch_size=100)

    assert stats.definitions == 3
    assert stats.usages == 3
    assert sum(
        statement.startswith("SELECT COUNT(*) FROM definitions WHERE run_id")
        for statement in statements
    ) == 1
    assert sum(
        statement.startswith("SELECT COUNT(*) FROM definition_usages WHERE run_id")
        for statement in statements
    ) == 1
    assert conn.execute("SELECT COUNT(*) FROM definitions").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM definition_usages").fetchone()[0] == 3


def test_debug_export_is_atomic_and_marks_itself_non_authoritative(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    assert ingest_shard(conn, "run", shard).complete
    export_path = tmp_path / "exports" / "run.json"
    payload = write_run_export(conn, "run", export_path)

    assert payload["authoritative"] is False
    assert payload["counts"]["definitions"] == 1
    assert payload["counts"]["states"] == 2
    assert payload["definitions"][0]["name"] == "ha"
    assert payload["definitions"][0]["usages"][0]["cumulative_attrs_json"] == [
        "hb1",
        "he1",
    ]
    assert export_path.read_text(encoding="utf-8").startswith("{\n  \"authoritative\"")
    assert not (tmp_path / "exports" / "run.json.tmp").exists()


def _manifest_for_valid_sample() -> dict:
    return {
        "schema": 2,
        "composites": [
            {
                "name": "ha",
                "tag": "ha",
                "kind": "layeredimage",
                "metadata": {"renderable": True},
                "states": [
                    {
                        "suffix": "__hb1",
                        "state": {
                            "coverage": "runtime-resolved",
                            "attrs": ["hb1"],
                            "state_tag": "hb1",
                            "produced_by": [
                                {"file": "game/a.rpyc", "line": 10, "label": "start"}
                            ],
                        },
                        "status": "rendered",
                        "output_path": "out/ha__hb1.webp",
                    }
                ],
            }
        ],
    }


def test_manifest_ingest_and_same_site_substitution(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    # Only the valid state and no worker errors/frontier are needed here.
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "valid.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(_manifest_for_valid_sample()), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_matched == 1
    assert stats.outputs_updated == 1
    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 0
    assert result.apply_ready is False  # run lifecycle is still running

    finalized = finalize_run(conn, "run", require_apply_ready=True)
    assert finalized.lifecycle == "complete"
    assert finalized.apply_ready is True
    rows = substitution_matrix(conn, "run")
    assert len(rows) == 1
    assert rows[0]["status"] == "covered"
    assert rows[0]["output_path"] == "out/ha__hb1.webp"
    assert rows[0]["apply_ready"] is True
    assert rows[0]["cumulative_attrs"] == ["hb1", "he1"]


def test_rendered_playthrough_components_normalize_to_game_sources(tmp_path: Path) -> None:
    from converter.composite.storage.manifest import _normalized_rendered_component

    game = tmp_path / "game"
    archive = game / "archive" / "chars" / "veronica"
    archive.mkdir(parents=True)
    rendered = archive / "body.png"
    rendered.write_bytes(b"fake")
    plain = game / "bgs" / "bg.png"
    plain.parent.mkdir(parents=True)
    plain.write_bytes(b"fake")

    assert _normalized_rendered_component(str(rendered), game) == {
        "source": "chars/veronica/body.png",
        "kind": "file",
    }
    assert _normalized_rendered_component(str(plain), game) == {
        "source": "bgs/bg.png",
        "kind": "file",
    }


def test_grounded_search_expansion_does_not_veto_witnessed_dispatch(
    tmp_path: Path,
) -> None:
    from converter.composite.apply.dispatch import load_definition_states

    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"].append(
        {
            "state_tag": "speculative-action",
            "coverage": "runtime-resolved",
            "integrity": "unsupported",
            "renderable": False,
            "grounded_by": {"kind": "widget-action"},
            "components": [{"source": "a/speculative.png", "kind": "file"}],
        }
    )
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "grounded-search.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 0
    finalized = finalize_run(conn, "run")
    assert finalized.lifecycle == "complete"
    assert finalized.apply_ready is True
    definition_id = conn.execute(
        "SELECT definition_id FROM definitions"
    ).fetchone()[0]
    assert len(load_definition_states(conn, definition_id)) == 1

    with transaction(conn):
        conn.execute(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, visual_key, attrs_json,
                components_json, coverage, integrity, standalone_eligibility,
                status, metadata_json
            ) VALUES (
                'other-unsupported', ?, 'other-unsupported', 'other-visual', '[]',
                '[{"source":"a/other.png","kind":"file"}]', 'unresolved', 'unsupported',
                'full-composite', 'pending', '{"unsupported_reason":"still unknown"}'
            )
            """,
            (definition_id,),
        )
    finalized = finalize_run(conn, "run")
    assert finalized.lifecycle == "partial"
    assert finalized.blockers == ("1 unresolved/unsupported state(s)",)


def test_cap_frontier_closes_only_with_exhausted_target_witnesses(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    with transaction(conn):
        conn.execute(
            "UPDATE runs SET metrics_json = ? WHERE run_id = 'run'",
            (
                json.dumps(
                    {
                        "coverage": {
                            "carried_total_cap_exceeded": True,
                            "carried_cap_targets": [
                                {"screen": "photoAlbum", "target": "journalPhotoView"}
                            ],
                        }
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO frontiers(run_id, checkpoint_id, status, reason, metadata_json) "
            "VALUES ('run', 'meta:carried_total_cap_exceeded', 'open', 'carried_total_cap_exceeded', '{}')"
        )
    assert "1 open/unsupported frontier(s)" in finalize_run(conn, "run").blockers

    shard = _write_shard(
        tmp_path / "witness.ndjson",
        [
            {"type": "meta", "target_label": "journalPhotoView"},
            {"type": "state", "tag": "photoAlbum", "fingerprint": "abc"},
        ],
    )
    ingest_shard(conn, "run", shard)
    assert finalize_run(conn, "run").blockers == ()


def test_same_site_execution_witness_aliases_unresolved_state(tmp_path: Path) -> None:
    from converter.composite.storage.evidence import execution_witness_aliases

    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "attrs": ["hb1"],
            "coverage": "runtime-resolved",
            "renderable": False,
            "assumed_dims": ["haXS2Cum"],
            "produced_by": [
                {"file": "game/a.rpyc", "line": 100, "label": "start"}
            ],
            "components": [{"source": "a/body.png", "kind": "file"}],
        },
        {
            "attrs": ["hb1"],
            "coverage": "playthrough",
            "integrity": "valid",
            "status": "rendered",
            "output_path": "out/ha__pt_witness.webp",
            "file": "game/a.rpyc",
            "line": 103,
            "symbolic_overrides": {"haXS2Cum": "0"},
            "components": [{"source": "a/body.png", "kind": "file"}],
        },
    ]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "witness.ndjson", records)
    ingest_shard(conn, "run", shard)
    definition_id = conn.execute(
        "SELECT definition_id FROM definitions WHERE name = 'ha'"
    ).fetchone()[0]

    aliases = execution_witness_aliases(conn, definition_id)
    raw = conn.execute(
        "SELECT state_id FROM states WHERE coverage = 'runtime-resolved'"
    ).fetchone()[0]
    assert aliases[raw] == (
        "out/ha__pt_witness.webp",
        conn.execute(
            "SELECT state_id FROM states WHERE coverage = 'playthrough'"
        ).fetchone()[0],
    )

    result = refresh_substitution_matrix(conn, "run")
    usage = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert usage["output_path"] == "out/ha__pt_witness.webp"
    assert usage["reason"]["output_aliases"][raw]
    assert conn.execute(
        "SELECT integrity FROM states WHERE state_id = ?", (raw,)
    ).fetchone()[0] == "unresolved"
    assert finalize_run(conn, "run", require_apply_ready=True).apply_ready

    from converter.composite.apply.dispatch import load_definition_states

    states = load_definition_states(conn, definition_id)
    assert len(states) == 1
    assert states[0].overrides == {"haXS2Cum": "0"}


def test_same_site_runtime_resolved_state_aliases_unresolved_state(
    tmp_path: Path,
) -> None:
    from converter.composite.storage.evidence import execution_witness_aliases

    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "attrs": ["hb1"],
            "coverage": "unresolved",
            "integrity": "unresolved",
            "renderable": False,
            "assumed_dims": ["introModel1Head"],
            "symbolic_overrides": {"introModel1Head": "1", "known": "keep"},
            "produced_by": [
                {"file": "game/a.rpyc", "line": 100, "label": "start"}
            ],
            "components": [{"source": "a/body.png", "kind": "file"}],
        },
        {
            "attrs": ["hb1"],
            "coverage": "runtime-resolved",
            "integrity": "valid",
            "status": "rendered",
            "output_path": "out/ha__runtime_witness.webp",
            "produced_by": [
                {"file": "game/a.rpyc", "line": 102, "label": "start"}
            ],
            "symbolic_overrides": {"introModel1Head": "2", "known": "keep"},
            "components": [{"source": "a/body.png", "kind": "file"}],
        },
    ]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "runtime-witness.ndjson", records)
    ingest_shard(conn, "run", shard)
    definition_id = conn.execute(
        "SELECT definition_id FROM definitions WHERE name = 'ha'"
    ).fetchone()[0]
    unresolved_id = conn.execute(
        "SELECT state_id FROM states WHERE coverage = 'unresolved'"
    ).fetchone()[0]
    target_id = conn.execute(
        "SELECT state_id FROM states WHERE coverage = 'runtime-resolved'"
    ).fetchone()[0]

    assert execution_witness_aliases(conn, definition_id)[unresolved_id] == (
        "out/ha__runtime_witness.webp",
        target_id,
    )
    from converter.composite.storage.evidence import merge_output_alias_metadata

    raw_metadata = json.loads(
        conn.execute(
            "SELECT metadata_json FROM states WHERE state_id = ?", (unresolved_id,)
        ).fetchone()[0]
    )
    target_metadata = json.loads(
        conn.execute(
            "SELECT metadata_json FROM states WHERE state_id = ?", (target_id,)
        ).fetchone()[0]
    )
    merged = merge_output_alias_metadata(
        raw_metadata, target_metadata, target_id=target_id
    )
    # Assumed defaults may be grounded by the witness; known values may not.
    assert merged["symbolic_overrides"] == {
        "introModel1Head": "2",
        "known": "keep",
    }


def test_execution_witness_rejects_known_dimension_mismatch(tmp_path: Path) -> None:
    from converter.composite.storage.evidence import execution_witness_aliases

    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "attrs": ["hb1"],
            "coverage": "unresolved",
            "integrity": "unresolved",
            "renderable": False,
            "assumed_dims": ["kateyTop"],
            "symbolic_overrides": {"kateyBot": "0"},
            "produced_by": [
                {"file": "game/a.rpyc", "line": 100, "label": "start"}
            ],
            "components": [{"source": "a/body.png", "kind": "file"}],
        },
        {
            "attrs": ["hb1"],
            "coverage": "playthrough",
            "integrity": "valid",
            "status": "rendered",
            "output_path": "out/ha__katey_witness.webp",
            "file": "game/a.rpyc",
            "line": 103,
            "symbolic_overrides": {"kateyBot": "1", "kateyTop": "2"},
            "components": [{"source": "a/other.png", "kind": "file"}],
        },
    ]
    records = [record for record in records if record["type"] != "error"]
    ingest_shard(conn, "run", _write_shard(tmp_path / "mismatch.ndjson", records))
    definition_id = conn.execute(
        "SELECT definition_id FROM definitions WHERE name = 'ha'"
    ).fetchone()[0]
    raw_id = conn.execute(
        "SELECT state_id FROM states WHERE coverage = 'unresolved'"
    ).fetchone()[0]
    target_id = conn.execute(
        "SELECT state_id FROM states WHERE coverage = 'playthrough'"
    ).fetchone()[0]

    # A nearby site cannot override a value that the raw state already knows.
    assert execution_witness_aliases(conn, definition_id) == {}

    conn.execute(
        """
        UPDATE states SET metadata_json = json_set(
            metadata_json, '$.symbolic_overrides.kateyBot', '0'
        ) WHERE state_id = ?
        """,
        (target_id,),
    )
    assert execution_witness_aliases(conn, definition_id)[raw_id] == (
        "out/ha__katey_witness.webp",
        target_id,
    )

    # The extra kateyTop dimension is grounded only by the explicit unresolved
    # marker; removing that marker must not invent a replacement alias.
    conn.execute(
        "UPDATE states SET metadata_json = json_remove(metadata_json, '$.assumed_dims') "
        "WHERE state_id = ?",
        (raw_id,),
    )
    assert execution_witness_aliases(conn, definition_id) == {}


def test_unlinked_duplicate_name_uses_statement_compatible_definition() -> None:
    from converter.composite.storage.matrix import _resolve_usage_definition_id

    ids = {"q1cg3": ["image", "screen"]}
    definitions = {
        "image": {"row": {"kind": "layeredimage"}},
        "screen": {"row": {"kind": "screen"}},
    }
    for statement, expected in (("scene", "image"), ("show_screen", "screen")):
        usage = {
            "definition_id": None,
            "raw_name": "q1cg3",
            "tag": "q1cg3",
            "statement": statement,
        }
        assert _resolve_usage_definition_id(usage, ids, definitions) == expected


def test_dispatch_allows_distinct_sites_but_not_same_site_conflict() -> None:
    from converter.composite.storage.matrix import _dispatch_ineligibility

    def state(state_id: str, line: int, visual: str) -> dict:
        return {
            "row": {
                "state_id": state_id,
                "status": "rendered",
                "integrity": "valid",
                "output_path": f"out/{state_id}.webp",
                "components_json": '[{"source":"body.png","kind":"file"}]',
                "attrs_json": "[]",
                "visual_key": visual,
            },
            "metadata": {
                "symbolic_overrides": {"day": "1"},
                "produced_by": [{"file": "game/a.rpyc", "line": line}],
            },
        }

    assert _dispatch_ineligibility([state("left", 10, "v1"), state("right", 20, "v2")]) is None
    conflict = _dispatch_ineligibility([state("left", 10, "v1"), state("right", 10, "v2")])
    assert conflict is not None and "duplicates another dispatch condition" in conflict
    identical_output = state("right", 10, "v2")
    identical_output["row"]["output_path"] = "out/left.webp"
    assert _dispatch_ineligibility([state("left", 10, "v1"), identical_output]) is None


def test_shared_site_attribute_variants_use_definition_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first, _default = records[1]["states"]
    second = json.loads(json.dumps(first))
    second["attrs"] = ["hb2"]
    second["state_tag"] = "hb2"
    second["output_path"] = "out/ha__hb2.webp"
    records[1]["states"] = [first, second]
    variant_usage = json.loads(json.dumps(records[2]))
    variant_usage["name"] = "ha hb2"
    variant_usage["attributes"] = ["hb2"]
    variant_usage["cumulative_attrs"] = ["hb2"]
    records.insert(3, variant_usage)
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "shared-site-variants.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    rows = substitution_matrix(conn, "run")
    assert len(rows) == 2
    assert result.blocked_usages == 0
    assert {row["status"] for row in rows} == {"definition-dispatch"}
    assert {row["cumulative_attrs"][0] for row in rows} == {"hb1", "hb2"}


def test_static_playthrough_conflict_uses_base_or_native_screen(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    base = records[1]["states"][0]
    base["attrs"] = []
    base["suffix"] = "__base"
    base["symbolic_overrides"] = {}
    base["produced_by"] = [{"file": "game/a.rpyc", "line": 20, "label": "start"}]
    play = dict(base)
    play["coverage"] = "playthrough"
    play["suffix"] = "__pt_site"
    play["produced_by"] = []
    play["file"] = "game/other.rpyc"
    play["line"] = 100
    play["output_path"] = "out/site.webp"
    play["components"] = [{"source": "a/other.png", "kind": "file"}]
    records[1]["states"] = [base, play]
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "static_conflict.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "covered"
    assert row["output_path"] == "out/ha__hb1.webp"

    conn.execute("UPDATE definitions SET kind = 'screen'")
    conn.execute("UPDATE sites SET statement = 'show_screen'")
    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "native-retained"
    assert row["strategy"] == "scene-group"


def test_valid_empty_state_does_not_veto_playthrough_dispatch() -> None:
    from converter.composite.storage.matrix import _dispatch_ineligibility

    rows = [
        {
            "row": {
                "state_id": "empty",
                "status": "skipped",
                "integrity": "valid",
                "output_path": None,
                "components_json": "[]",
                "attrs_json": "[]",
                "visual_key": "empty",
            },
            "metadata": {"symbolic_overrides": {}},
        },
        {
            "row": {
                "state_id": "witness",
                "status": "rendered",
                "integrity": "valid",
                "output_path": "out/screen.webp",
                "components_json": '[{"source":"gui/icon.png","kind":"file"}]',
                "attrs_json": "[]",
                "visual_key": "visual",
            },
            "metadata": {"symbolic_overrides": {}},
        },
    ]

    assert _dispatch_ineligibility(rows) is None


def test_playthrough_only_dynamic_definition_binds_to_usage(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    usage = records[2]
    usage["name"] = usage["tag"] = "H"
    usage["dynamic_expression"] = "H"
    usage["attributes"] = []
    records = [records[0], usage]
    shard = _write_shard(tmp_path / "dynamic_usage.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = _manifest_for_valid_sample()
    record = manifest["composites"][0]
    record["name"] = record["tag"] = "H"
    record["kind"] = "playthrough"
    record["metadata"] = {"renderable": True, "dynamic_name": True}
    state = record["states"][0]
    state["state"] = {
        "coverage": "playthrough",
        "attrs": [],
        "file": "game/intro.rpyc",
        "line": 399,
    }
    state["components"] = [{"source": "gui/hunted/H.png", "kind": "file"}]
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path, game_folder=tmp_path)
    assert stats.states_created == 1
    assert conn.execute("SELECT kind FROM definitions WHERE name = 'H'").fetchone()[0] == "playthrough"
    result = refresh_substitution_matrix(conn, "run", game_folder=tmp_path)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["definition_id"] is not None
    assert row["status"] == "gui-filtered"


def test_manifest_ingests_host_planned_state_when_candidates_exist(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "raw.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = _manifest_for_valid_sample()
    playthrough = json.loads(json.dumps(manifest["composites"][0]["states"][0]))
    playthrough["suffix"] = "__pt_witness"
    playthrough["state"] = {
        "coverage": "playthrough",
        "attrs": ["hb2"],
        "state_tag": "pt_witness",
    }
    playthrough["status"] = "rendered"
    playthrough["output_path"] = "out/ha__pt_witness.webp"
    manifest["composites"][0]["states"].append(playthrough)
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_matched == 1
    assert stats.states_created == 1
    rows = conn.execute(
        """
        SELECT s.attrs_json, s.coverage, s.status, s.output_path FROM states s
        JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.name = 'ha' ORDER BY s.coverage
        """
    ).fetchall()
    assert [(row["coverage"], row["status"]) for row in rows] == [
        ("playthrough", "rendered"),
        ("runtime-resolved", "rendered"),
    ]
    assert rows[0]["output_path"] == "out/ha__pt_witness.webp"


def test_duplicate_definition_playthrough_uses_nearest_site(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first_state = records[1]["states"][0]
    first_state["produced_by"] = [{"file": "game/a.rpyc", "line": 10, "label": "start"}]
    second = json.loads(json.dumps(records[1]))
    second["kind"] = "screen"
    second["states"] = [
        {
            "attrs": [],
            "coverage": "runtime-resolved",
            "integrity": "valid",
            "status": "rendered",
            "output_path": "out/second.webp",
            "produced_by": [{"file": "game/a.rpyc", "line": 200, "label": "other"}],
            "components": [{"source": "a/body.png", "kind": "file"}],
        }
    ]
    records.insert(2, second)
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "duplicates.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = _manifest_for_valid_sample()
    state = manifest["composites"][0]["states"][0]
    state["state"] = {
        "coverage": "playthrough",
        "attrs": ["hb1"],
        "file": "game/a.rpyc",
        "line": 200,
    }
    state["status"] = "rendered"
    state["output_path"] = "out/playthrough.webp"
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 1
    created = conn.execute(
        "SELECT d.kind, s.output_path FROM states s JOIN definitions d ON d.definition_id = s.definition_id "
        "WHERE s.coverage = 'playthrough'"
    ).fetchone()
    assert created["kind"] == "screen"
    assert created["output_path"] == "out/playthrough.webp"


def test_manifest_identity_routes_same_name_outputs_to_one_definition(
    tmp_path: Path,
) -> None:
    from converter.composite.fingerprint import composite_identity

    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]
    second = json.loads(json.dumps(first))
    second["kind"] = "screen"
    records.insert(2, second)
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "identified-duplicates.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = {"schema": 2, "composites": []}
    for ordinal, (kind, output) in enumerate(
        (("layeredimage", "out/first.webp"), ("screen", "out/second.webp"))
    ):
        record = _manifest_for_valid_sample()["composites"][0]
        record["composite_id"] = composite_identity("ha", kind, None, ordinal)
        record["kind"] = kind
        record["states"][0]["output_path"] = output
        manifest["composites"].append(record)
    manifest_path = tmp_path / "identified-composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_matched == 2
    assert stats.findings == 0
    rows = conn.execute(
        """
        SELECT d.kind, s.output_path FROM states s
        JOIN definitions d ON d.definition_id = s.definition_id
        WHERE s.attrs_json = '["hb1"]'
        """
    ).fetchall()
    assert {row["kind"]: row["output_path"] for row in rows} == {
        "layeredimage": "out/first.webp",
        "screen": "out/second.webp",
    }


def test_manifest_creates_nonvisual_empty_state_with_changed_coverage(
    tmp_path: Path,
) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "state_tag": "default",
            "coverage": "runtime-resolved",
            "components": [],
        }
    ]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "raw-empty.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    entry = manifest["composites"][0]["states"][0]
    entry["state"] = {
        "state_tag": "default",
        "coverage": "empty",
        "renderable": False,
    }
    entry["status"] = "skipped"
    entry["output_path"] = None
    manifest_path = tmp_path / "empty-composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 1
    assert stats.findings == 0
    state = conn.execute(
        "SELECT coverage, status, output_path FROM states WHERE coverage = 'empty'"
    ).fetchone()
    assert dict(state) == {
        "coverage": "empty",
        "status": "skipped",
        "output_path": None,
    }


def test_output_path_dedupe_requires_same_dispatch_identity(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["symbolic_overrides"] = {"pubic": "1"}
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "raw_output.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = _manifest_for_valid_sample()
    state = manifest["composites"][0]["states"][0]
    state["state"]["symbolic_overrides"] = {"pubic": "1"}
    playthrough = json.loads(json.dumps(state))
    playthrough["suffix"] = "__pt_other_store"
    playthrough["state"] = {
        "coverage": "playthrough",
        "attrs": ["hb1"],
        "symbolic_overrides": {"pubic": "0"},
    }
    manifest["composites"][0]["states"].append(playthrough)
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM states WHERE coverage = 'playthrough'"
    ).fetchone()[0] == 1


def test_rendered_invalid_manifest_state_is_suppressed(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "state_tag": "bad",
            "coverage": "runtime-resolved",
            "symbolic_overrides": {"ghXS1Body": "1", "ghXS1Head": "0"},
            "components": [{"source": "xxx/glory/sam/body.png", "kind": "file"}],
        }
    ]
    records[1]["name"] = records[1]["tag"] = "ghXS1"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "invalid.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    record = manifest["composites"][0]
    record["name"] = record["tag"] = "ghXS1"
    record["states"][0]["state"]["state_tag"] = "bad"
    record["states"][0]["state"]["renderable"] = False
    record["states"][0]["state"]["attrs"] = []
    record["states"][0]["state"]["symbolic_overrides"] = {
        "ghXS1Body": "1",
        "ghXS1Head": "0",
    }
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    ingest_composites_manifest(conn, "run", manifest_path)
    state = conn.execute("SELECT * FROM states").fetchone()
    assert state["status"] == "suppressed-incomplete"
    assert state["output_path"] is None


def test_explicitly_unreachable_branch_is_nonvisual_not_a_substitution(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["name"] = records[1]["tag"] = "giXS1"
    records[1]["states"] = [
        {
            "attrs": [],
            "state_tag": "third-meeting-values",
            "coverage": "runtime-resolved",
            "integrity": "invalid-unreachable",
            "status": "suppressed-unreachable",
            "components": [{"source": "xxx/gibbly/scene1/bg.jpg", "kind": "file"}],
            "produced_by": [
                {"file": "game/eventReplays.rpyc", "line": 1440, "label": "emGibblySex"}
            ],
        }
    ]
    records[2]["name"] = records[2]["tag"] = "giXS1"
    records[2]["source_file"] = "game/eventReplays.rpy"
    records[2]["line"] = 1440
    records[2]["label"] = "emGibblySex"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "unreachable.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "non-visual-noop"
    assert "unreachable branch" in row["reason"]["reason"]


def test_incomplete_scene_is_retained_natively_without_borrowing(tmp_path: Path) -> None:
    game = tmp_path / "game"
    (game / "xxx/glory").mkdir(parents=True)
    (game / "xxx/glory/bg.jpg").write_bytes(b"fake")
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["name"] = records[1]["tag"] = "ghXS2"
    records[1]["states"] = [
        {
            "attrs": [],
            "state_tag": "head-without-body",
            "coverage": "runtime-resolved",
            "integrity": "invalid-incomplete",
            "status": "suppressed-incomplete",
            "components": [
                {"source": "xxx/glory/bg.jpg", "kind": "file"},
                {"source": "xxx/glory/slave/head1.png", "kind": "file"},
            ],
            "produced_by": [{"file": "game/a.rpyc", "line": 10, "label": "start"}],
        }
    ]
    records[2]["name"] = records[2]["tag"] = "ghXS2"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "native_incomplete.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "direct-file"
    assert row["strategy"] == "scene-group"
    assert row["output_path"].endswith("bg.jpg")
    assert "standalone composite is incomplete" in row["reason"]["reason"]


def test_missing_direct_scene_is_retained_without_output(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    conn = _new_db(tmp_path)
    records = _sample_records()
    state = records[1]["states"][0]
    state["attrs"] = []
    state["status"] = "skipped"
    state["error"] = "no renderable placements; missing: bgs/museum/bgMuseum.jpg"
    state.pop("output_path")
    state["components"] = [{"source": "bgs/museum/bgMuseum.jpg", "kind": "file"}]
    records[1]["name"] = records[1]["tag"] = "bgMuseum"
    records[1]["states"] = [state]
    records[2]["statement"] = "scene"
    records[2]["name"] = records[2]["tag"] = "bgMuseum"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "missing_native.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "native-retained"
    assert row["strategy"] == "scene-group"
    assert row["output_path"] is None
    assert finalize_run(conn, "run", require_apply_ready=True).apply_ready


def test_gui_stripped_nested_only_scene_is_retained_natively(tmp_path: Path) -> None:
    game = tmp_path / "game"
    (game / "gui/dnd").mkdir(parents=True)
    (game / "gui/dnd/player.png").write_bytes(b"fake")
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"party": "0"}
    first["produced_by"] = [{"file": "game/a.rpyc", "line": 20, "label": "start"}]
    first["components"] = [{"source": "gui/dnd/player.png", "kind": "file"}]
    nested = dict(first)
    nested["state_tag"] = "nested"
    nested["symbolic_overrides"] = {"party": "1"}
    nested["status"] = "skipped"
    nested["error"] = "no renderable placements"
    nested["skipped_components"] = ["image:dndPartyIdle_amber_unroped"]
    nested.pop("output_path")
    nested["components"] = [
        {"source": "gui/dnd/player.png", "kind": "file"},
        {"source": "dndPartyIdle_amber_unroped", "kind": "image"},
    ]
    records[1]["name"] = records[1]["tag"] = "dndPartyIdle"
    records[1]["states"] = [first, nested]
    records[2]["name"] = records[2]["tag"] = "dndPartyIdle"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "native_nested.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "direct-file"
    assert row["strategy"] == "scene-group"
    assert row["output_path"].endswith("player.png")
    assert "nested-only" in row["reason"]["reason"]


def test_invalid_site_cannot_borrow_another_sites_output(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = [
        {
            "state_tag": "bad",
            "coverage": "runtime-resolved",
            "symbolic_overrides": {"ghXS1Body": "1", "ghXS1Head": "0"},
            "components": [{"source": "xxx/glory/sam/body.png", "kind": "file"}],
            "produced_by": [{"file": "game/script.rpyc", "line": 11961, "label": "journalPhotoView"}],
        },
        {
            "state_tag": "good",
            "coverage": "runtime-resolved",
            "symbolic_overrides": {"ghXS1Body": "1", "ghXS1Head": "1"},
            "components": [
                {"source": "xxx/glory/sam/body.png", "kind": "file"},
                {"source": "xxx/glory/sam/head1.png", "kind": "file"},
            ],
            "produced_by": [{"file": "game/replay.rpyc", "line": 6255, "label": "ghSamReplay"}],
        },
    ]
    records[1]["name"] = records[1]["tag"] = "ghXS1"
    records[2]["tag"] = "ghXS1"
    records[2]["name"] = "ghXS1"
    records[2]["source_file"] = "game/script.rpy"
    records[2]["line"] = 11961
    records[2]["label"] = "journalPhotoView"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "matrix.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = _manifest_for_valid_sample()
    record = manifest["composites"][0]
    record["name"] = record["tag"] = "ghXS1"
    record["states"][0]["state"]["state_tag"] = "good"
    record["states"][0]["state"]["attrs"] = []
    record["states"][0]["state"]["produced_by"] = [
        {"file": "game/replay.rpyc", "line": 6255, "label": "ghSamReplay"}
    ]
    record["states"][0]["state"]["symbolic_overrides"] = {
        "ghXS1Body": "1",
        "ghXS1Head": "1",
    }
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 1
    row = substitution_matrix(conn, "run")[0]
    assert row["status"] == "blocked-state"
    assert row["output_path"] is None

    # A valid state from the SAME site now covers it, but only that state may be used.
    # state_tag is part of metadata_json, not a SQL column.
    rows = conn.execute("SELECT state_id, metadata_json FROM states").fetchall()
    good_id = next(
        row["state_id"]
        for row in rows
        if json.loads(row["metadata_json"])["state_tag"] == "good"
    )
    conn.execute(
        "UPDATE states SET metadata_json = json_replace(metadata_json, '$.produced_by', json(?)) WHERE state_id = ?",
        (json.dumps([{"file": "game/script.rpyc", "line": 11961, "label": "journalPhotoView"}]), good_id),
    )
    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "covered"
    assert row["state_id"] == good_id


def test_manifest_creates_host_planned_base_state(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "base.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    record = manifest["composites"][0]
    record["states"][0]["state"]["coverage"] = "registry-default"
    record["states"][0]["state"]["state_tag"] = None
    record["states"][0]["state"]["attrs"] = []
    record["states"][0]["state"]["produced_by"] = []
    record["components"] = [
        {"source": "a/body.png", "kind": "file", "zorder": 0},
        {"source": "a/head1.png", "kind": "file", "zorder": 1},
    ]
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 1
    assert stats.outputs_updated == 1
    state = conn.execute("SELECT * FROM states").fetchone()
    assert state["status"] == "rendered"
    assert json.loads(state["components_json"])[0]["source"] == "a/body.png"
    assert conn.execute("SELECT COUNT(*) FROM state_sources").fetchone()[0] == 2


def test_valid_definition_without_same_site_output_uses_definition_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["attrs"] = []
    records[1]["states"][0]["symbolic_overrides"] = {"outfit": "1"}
    records = [record for record in records if record["type"] != "error"]
    # Move the usage away from the state's exact show site.
    records[2]["line"] = 999
    records[2]["source_file"] = "game/other.rpy"
    records[2]["label"] = "other"
    records[2]["name"] = "ha"
    records[2]["attributes"] = []
    records[2]["cumulative_attrs"] = []
    shard = _write_shard(tmp_path / "dispatch.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    manifest_state = manifest["composites"][0]["states"][0]["state"]
    manifest_state["attrs"] = []
    manifest_state["symbolic_overrides"] = {"outfit": "1"}
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["strategy"] == "definition-dispatch"
    assert row["output_path"] == "out/ha__hb1.webp"
    assert row["reason"]["dispatch_state_ids"]

    finalized = finalize_run(conn, "run", require_apply_ready=True)
    assert finalized.lifecycle == "complete"
    assert finalized.apply_ready is True


def test_normalized_dispatch_evidence_is_shared_and_publicly_compatible(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["attrs"] = []
    records[1]["states"][0]["symbolic_overrides"] = {"outfit": "1"}
    records = [record for record in records if record["type"] != "error"]
    for index, line in enumerate((999, 1000)):
        usage = dict(records[2])
        usage["line"] = line
        usage["source_file"] = f"game/other{index}.rpy"
        usage["label"] = "other"
        usage["name"] = "ha"
        usage["attributes"] = []
        usage["cumulative_attrs"] = []
        if index == 0:
            records[2] = usage
        else:
            records.insert(3, usage)
    shard = _write_shard(tmp_path / "shared-dispatch.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    manifest_state = manifest["composites"][0]["states"][0]["state"]
    manifest_state["attrs"] = []
    manifest_state["symbolic_overrides"] = {"outfit": "1"}
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    refresh_substitution_matrix(conn, "run")
    assert conn.execute("SELECT COUNT(*) FROM definition_usages").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM definition_dispatch_states").fetchone()[0] == 1
    for row in conn.execute("SELECT reason_json FROM definition_usages"):
        assert "dispatch_state_ids" not in row["reason_json"]
        assert "output_aliases" not in row["reason_json"]
        assert "same_site_state_ids" not in row["reason_json"]

    public = substitution_matrix(conn, "run")
    assert len(public) == 2
    dispatch_ids = public[0]["reason"]["dispatch_state_ids"]
    assert dispatch_ids
    assert public[1]["reason"]["dispatch_state_ids"] == dispatch_ids
    compact = substitution_matrix(conn, "run", include_evidence=False)
    assert all("dispatch_state_ids" not in row["reason"] for row in compact)
    assert all(row["reason"]["reason"] for row in compact)

    exported = write_run_export(conn, "run", tmp_path / "export.json")
    exported_reason = exported["definitions"][0]["usages"][0]["reason_json"]
    assert exported_reason["dispatch_state_ids"] == dispatch_ids

    conn.execute("UPDATE definition_dispatch_states SET ordinal = 99")
    refresh_substitution_matrix(conn, "run")
    assert conn.execute("SELECT COUNT(*) FROM definition_dispatch_states").fetchone()[0] == 1
    assert conn.execute("SELECT ordinal FROM definition_dispatch_states").fetchone()[0] == 0
    assert substitution_matrix(conn, "run")[0]["reason"]["dispatch_state_ids"] == dispatch_ids


def test_v5_reason_payload_remains_readable_until_normalized_refresh(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["attrs"] = []
    records[1]["states"][0]["symbolic_overrides"] = {"outfit": "1"}
    records = [record for record in records if record["type"] != "error"]
    records[2]["line"] = 999
    records[2]["source_file"] = "game/other.rpy"
    records[2]["label"] = "other"
    records[2]["name"] = "ha"
    records[2]["attributes"] = []
    records[2]["cumulative_attrs"] = []
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "legacy.ndjson", records)).complete
    manifest = _manifest_for_valid_sample()
    manifest_state = manifest["composites"][0]["states"][0]["state"]
    manifest_state["attrs"] = []
    manifest_state["symbolic_overrides"] = {"outfit": "1"}
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)
    refresh_substitution_matrix(conn, "run")
    expected_reason = substitution_matrix(conn, "run")[0]["reason"]

    conn.execute(
        "UPDATE definition_usages SET reason_json = ?",
        (json.dumps(expected_reason, sort_keys=True, separators=(",", ":")),),
    )
    conn.execute("DROP TABLE usage_state_evidence")
    conn.execute("DROP TABLE definition_dispatch_states")
    conn.execute("DROP TABLE state_output_aliases")
    conn.execute("PRAGMA user_version = 5")
    from converter.composite.storage import initialize_schema

    initialize_schema(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
    assert substitution_matrix(conn, "run")[0]["reason"] == expected_reason

    refresh_substitution_matrix(conn, "run")
    stored_reason = conn.execute("SELECT reason_json FROM definition_usages").fetchone()[0]
    assert "dispatch_state_ids" not in stored_reason
    assert substitution_matrix(conn, "run")[0]["reason"] == expected_reason


def test_screen_allows_exact_nonuniform_partial_dimensions(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"shopTab": "1"}
    second = dict(first)
    second["state_tag"] = "sub1"
    second["symbolic_overrides"] = {"shopTab": "2", "shopSubTab": "1"}
    second["output_path"] = "out/sub1.webp"
    base = dict(first)
    base["state_tag"] = "base"
    base["suffix"] = "__base"
    base["symbolic_overrides"] = {}
    base["output_path"] = "out/base.webp"
    records[1]["states"] = [base, first, second]
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "lakeShop"
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "lakeShop"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "partial_screen.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["strategy"] == "screen-wrapper"


def test_gui_emptied_state_does_not_veto_screen_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"shopTab": "1"}
    emptied = dict(first)
    emptied["state_tag"] = "v_shopTab_2"
    emptied["suffix"] = "__v_shopTab_2"
    emptied["symbolic_overrides"] = {"shopTab": "2"}
    emptied["status"] = "pending"
    emptied.pop("output_path")
    emptied["components"] = [{"source": "gui/icon.png", "kind": "file"}]
    records[1]["states"] = [first, emptied]
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "inventory"
    records[1]["gui_states_emptied"] = [
        {"suffix": "__v_shopTab_2", "state_tag": "v_shopTab_2", "components": 1}
    ]
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "inventory"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "gui_empty_screen.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 0
    assert finalize_run(conn, "run", require_apply_ready=True).apply_ready

    from converter.composite.apply.dispatch import load_definition_states

    definition_id = conn.execute(
        "SELECT definition_id FROM definitions WHERE name = 'inventory'"
    ).fetchone()[0]
    states = load_definition_states(conn, definition_id)
    assert len(states) == 1
    assert states[0].overrides == {"shopTab": "1"}


def test_valid_pending_state_uses_exact_visual_output_alias(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"outfit": "0"}
    second = dict(first)
    second["state_tag"] = "outfit1"
    second["symbolic_overrides"] = {"outfit": "1"}
    second["status"] = "pending"
    second["integrity"] = "unresolved"
    second.pop("output_path")
    records[1]["states"] = [first, second]
    records[2]["attributes"] = []
    records[2]["name"] = "ha"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "alias.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    manifest_state = manifest["composites"][0]["states"][0]["state"]
    manifest_state["attrs"] = []
    manifest_state["symbolic_overrides"] = {"outfit": "0"}
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["output_path"] == "out/ha__hb1.webp"
    assert row["reason"]["output_aliases"]
    assert conn.execute("SELECT COUNT(*) FROM state_output_aliases").fetchone()[0] == 1
    stored_reason = conn.execute("SELECT reason_json FROM definition_usages").fetchone()[0]
    assert "output_aliases" not in stored_reason
    exported = write_run_export(conn, "run", tmp_path / "alias-export.json")
    assert exported["definitions"][0]["usages"][0]["reason_json"]["output_aliases"] == row["reason"]["output_aliases"]
    finalized = finalize_run(conn, "run", require_apply_ready=True)
    assert finalized.apply_ready

    from converter.composite.apply.dispatch import load_definition_states

    states = load_definition_states(conn, row["definition_id"])
    assert len(states) == 2
    assert states[0].output_path == states[1].output_path
    assert states[0].overrides != states[1].overrides


def test_same_visual_different_overrides_remain_dispatch_states(tmp_path: Path) -> None:
    """Identical pixels may alias, but their exact conditions must survive."""
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"outfit": "0"}
    records[1]["states"] = [first]
    records[2]["attributes"] = []
    records[2]["name"] = "ha"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "same_visual_dispatch.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    manifest = _manifest_for_valid_sample()
    rendered = manifest["composites"][0]["states"][0]
    rendered["state"].update(
        {
            "coverage": "playthrough",
            "attrs": [],
            "symbolic_overrides": {"outfit": "0"},
        }
    )
    rendered["components"] = first["components"]
    aliased = json.loads(json.dumps(rendered))
    aliased["suffix"] = "__pt_outfit1"
    aliased["state"]["symbolic_overrides"] = {"outfit": "1"}
    manifest["composites"][0]["states"].append(aliased)
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 1
    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 0
    assert finalize_run(conn, "run", require_apply_ready=True).apply_ready

    from converter.composite.apply.dispatch import load_definition_states

    definition_id = conn.execute(
        "SELECT definition_id FROM definitions WHERE name = 'ha'"
    ).fetchone()[0]
    states = load_definition_states(conn, definition_id)
    assert {state.overrides.get("outfit") for state in states} == {"0", "1"}
    assert states[0].output_path == states[1].output_path


def test_playthrough_identity_preserves_distinct_visuals_without_overrides(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first.update({"attrs": [], "coverage": "playthrough", "symbolic_overrides": {}})
    records[1]["states"] = [first]
    records[2]["attributes"] = []
    records[2]["name"] = "ha"
    records = [record for record in records if record["type"] != "error"]
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "visuals.ndjson", records)).complete

    manifest = _manifest_for_valid_sample()
    rendered = manifest["composites"][0]["states"][0]
    rendered["state"].update(
        {"coverage": "playthrough", "attrs": [], "symbolic_overrides": {}}
    )
    rendered["components"] = first["components"]
    other = json.loads(json.dumps(rendered))
    other["suffix"] = "__pt_other"
    other["output_path"] = "out/other.webp"
    other["components"] = [{"source": "a/head2.png", "kind": "file", "zorder": 1}]
    manifest["composites"][0]["states"].append(other)
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 1
    rows = conn.execute(
        """
        SELECT output_path FROM states
        WHERE coverage = 'playthrough' ORDER BY output_path
        """
    ).fetchall()
    assert [row["output_path"] for row in rows] == ["out/ha__hb1.webp", "out/other.webp"]


def test_manifest_match_canonicalizes_stripped_playthrough_components(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first.update({"attrs": [], "coverage": "playthrough", "symbolic_overrides": {}})
    records[1]["states"] = [first]
    records[1]["kind"] = "screen"
    records[1]["control_assets"] = ["a/head1.png"]
    records[2]["statement"] = "show_screen"
    records[2]["attributes"] = []
    records[2]["name"] = "ha"
    records = [record for record in records if record["type"] != "error"]
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "stripped.ndjson", records)).complete

    manifest = _manifest_for_valid_sample()
    record = manifest["composites"][0]
    record["kind"] = "screen"
    record["metadata"]["interaction_control_sources"] = ["a/head1.png"]
    rendered = record["states"][0]
    rendered["state"].update(
        {"coverage": "playthrough", "attrs": [], "symbolic_overrides": {}}
    )
    rendered["components"] = [first["components"][0]]
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_created == 0
    assert stats.states_matched == 1
    row = conn.execute(
        "SELECT components_json, visual_key FROM states WHERE coverage = 'playthrough'"
    ).fetchone()
    assert json.loads(row["components_json"]) == [first["components"][0]]

    from converter.composite.storage.db import stable_hash
    from converter.composite.storage.ingest import visual_components

    assert row["visual_key"] == stable_hash(
        visual_components([first["components"][0]])
    )


def test_static_screen_uses_interaction_preserving_wrapper(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["attrs"] = []
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "inventory"
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "inventory"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "static_screen.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "covered"
    assert row["strategy"] == "screen-wrapper"


def test_multi_state_screen_requires_complete_background_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"frame": "0"}
    second = dict(first)
    second["state_tag"] = "frame1"
    second["symbolic_overrides"] = {"frame": "1"}
    second["output_path"] = "out/frame1.webp"
    records[1]["states"] = [first, second]
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "ghXS1"
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "ghXS1"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "dynamic_screen.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["strategy"] == "screen-wrapper"
    assert len(row["reason"]["dispatch_state_ids"]) == 2


def test_conflicting_screen_visuals_are_retained_natively(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first["attrs"] = []
    first["symbolic_overrides"] = {"frame": "0"}
    second = dict(first)
    second["output_path"] = "out/conflict.webp"
    second["components"] = [{"source": "a/other.png", "kind": "file", "zorder": 0}]
    records[1]["states"] = [first, second]
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "ghXS1"
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "ghXS1"
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "conflict.ndjson", records)).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "native-retained"
    assert row["strategy"] == "scene-group"
    assert "conflicting visuals" in row["reason"]["reason"]


def test_manifest_empty_playthrough_components_are_authoritative(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "empty.ndjson", records)).complete

    manifest = _manifest_for_valid_sample()
    record = manifest["composites"][0]
    record["components"] = [{"source": "a/stale-definition.png", "kind": "file"}]
    state = record["states"][0]
    state["state"].update({"coverage": "playthrough", "interaction_only": True})
    state["components"] = []
    state["status"] = "skipped"
    state["output_path"] = None
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    row = conn.execute(
        "SELECT components_json FROM states WHERE coverage = 'playthrough'"
    ).fetchone()
    assert json.loads(row["components_json"]) == []


def test_complete_dispatch_is_preferred_over_same_site_subset(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first.update(
        {
            "attrs": [],
            "output_path": "out/desk-night.webp",
            "symbolic_overrides": {"q1Stage": "18", "tod": "4"},
            "components": [{"source": "a/desk-night.png", "kind": "file"}],
        }
    )
    second = dict(first)
    second.update(
        {
            "output_path": "out/desk-day.webp",
            "symbolic_overrides": {"q1Stage": "18", "tod": "1"},
            "components": [{"source": "a/desk-day.png", "kind": "file"}],
            "produced_by": [
                {"file": "game/a.rpyc", "line": 20, "label": "start"}
            ],
        }
    )
    records[1].update({"name": "bgDesk", "tag": "bgDesk"})
    records[1]["states"] = [first, second]
    records[2].update({"name": "bgDesk", "tag": "bgDesk", "attributes": []})
    records = [record for record in records if record["type"] != "error"]
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "desk.ndjson", records)).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["strategy"] == "definition-dispatch"
    assert "complete exact dispatch preferred" in row["reason"]["reason"]


def test_conflicting_static_base_keeps_same_site_fallback(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    first = records[1]["states"][0]
    first.update(
        {
            "attrs": [],
            "output_path": "out/river-a.webp",
            "symbolic_overrides": {},
            "components": [{"source": "a/river-a.png", "kind": "file"}],
        }
    )
    second = dict(first)
    second.update(
        {
            "output_path": "out/river-b.webp",
            "components": [{"source": "a/river-b.png", "kind": "file"}],
        }
    )
    records[1]["states"] = [first, second]
    records[2]["attributes"] = []
    records = [record for record in records if record["type"] != "error"]
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "river.ndjson", records)).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "covered"
    assert row["strategy"] == "site-image"
    assert row["output_path"] == "out/river-a.webp"


def test_static_attribute_states_use_attribute_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    records[2]["line"] = 999
    records[2]["source_file"] = "game/other.rpy"
    records[2]["label"] = "other"
    shard = _write_shard(tmp_path / "attribute_dispatch.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(_manifest_for_valid_sample()), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["strategy"] == "definition-dispatch"
    assert row["output_path"] == "out/ha__hb1.webp"

    conn.execute("UPDATE definition_usages SET layer = 'overlay' WHERE usage_id = ?", (row["usage_id"],))
    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 1
    assert "explicit non-master layer" in row["reason"]["reason"]


def test_combined_attribute_and_variable_states_use_exact_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["symbolic_overrides"] = {"outfit": "1"}
    records = [record for record in records if record["type"] != "error"]
    records[2]["line"] = 999
    records[2]["source_file"] = "game/other.rpy"
    records[2]["label"] = "other"
    shard = _write_shard(tmp_path / "combined_dispatch.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    manifest["composites"][0]["states"][0]["state"]["symbolic_overrides"] = {
        "outfit": "1"
    }
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["output_path"] == "out/ha__hb1.webp"


def test_direct_file_usage_resolves_without_registry_definition(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    records[2]["name"] = '"a.png"'
    records[2]["tag"] = ""
    shard = _write_shard(tmp_path / "direct.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    game = tmp_path / "game"
    game.mkdir()
    (game / "a.png").write_bytes(b"fake")

    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "direct-file"
    assert row["output_path"].endswith("a.png")


def test_gui_stripped_screen_is_filtered_not_missing_output(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "interactUI"
    records[1]["renderable"] = False
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["attrs"] = []
    records[1]["states"][0]["status"] = "skipped"
    records[1]["states"][0]["error"] = "every component is a gui/ asset: stripped by policy"
    records[1]["states"][0]["components"] = [{"source": "gui/top.png", "kind": "file"}]
    records[1]["states"][0].pop("output_path")
    future = dict(records[1]["states"][0])
    future["state_tag"] = "future"
    future["status"] = "pending"
    future["error"] = None
    future["components"] = [{"source": "gui/future.png", "kind": "file"}]
    records[1]["states"].append(future)
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "interactUI"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "gui_stripped.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    manifest_record = manifest["composites"][0]
    manifest_record["name"] = manifest_record["tag"] = "interactUI"
    manifest_state = manifest_record["states"][0]
    manifest_state["state"]["attrs"] = []
    manifest_state["status"] = "skipped"
    manifest_state["error"] = "every component is a gui/ asset: stripped by policy"
    manifest_state["output_path"] = None
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    stats = ingest_composites_manifest(conn, "run", manifest_path)
    assert stats.states_matched == 1

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert result.gui_filtered_usages == 1
    assert row["status"] == "gui-filtered"
    assert "native interactions" in row["reason"]["reason"]

    metadata = json.loads(conn.execute(
        "SELECT metadata_json FROM definitions WHERE name = 'interactUI'"
    ).fetchone()[0])
    metadata["art_guards"] = [{"file": "story/background.png"}]
    conn.execute(
        "UPDATE definitions SET metadata_json = ? WHERE name = 'interactUI'",
        (json.dumps(metadata),),
    )
    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 1

    metadata["art_guards"] = []
    metadata["gui"] = {"reason": "all resolved components are GUI art, but widget actions advance the story"}
    conn.execute(
        "UPDATE definitions SET metadata_json = ? WHERE name = 'interactUI'",
        (json.dumps(metadata),),
    )
    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 0
    assert result.gui_filtered_usages == 1


def test_nested_gui_filtered_part_does_not_block_parent(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["kind"] = "layeredimage"
    records[1]["name"] = records[1]["tag"] = "dndPartyIdle"
    records[1]["gui_components_stripped"] = 7
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["status"] = "skipped"
    records[1]["states"][0]["error"] = "no renderable placements"
    records[1]["states"][0]["components"] = [
        {"source": "dndPartyIdle_amber_unroped", "kind": "image"}
    ]
    records[1]["states"][0].pop("output_path")
    records[2]["name"] = records[2]["tag"] = "dndPartyIdle"
    records.append(
        {
            "type": "image_def",
            "name": "dndPartyIdle_amber_unroped",
            "tag": "dndPartyIdle_amber_unroped",
            "kind": "displayable",
            "components": [],
            "states": [],
            "gui_filtered": True,
        }
    )
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "nested_gui.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert result.gui_filtered_usages == 1
    assert row["status"] == "gui-filtered"


def test_direct_component_and_art_guard_outputs(tmp_path: Path) -> None:
    game = tmp_path / "game"
    (game / "bgs/museum").mkdir(parents=True)
    (game / "bgs/museum/bgMuseum.jpg").write_bytes(b"fake")
    (game / "bgs/forest").mkdir(parents=True)
    (game / "bgs/forest/bg.png").write_bytes(b"fake")

    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["components"] = [
        {"source": "bgs/museum/bgMuseum.jpg", "kind": "file"}
    ]
    records[1]["states"][0].pop("output_path")
    records[2]["name"] = records[2]["tag"] = "bgMuseum"
    records[1]["name"] = records[1]["tag"] = "bgMuseum"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "direct_component.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "direct-file"
    assert row["output_path"].endswith("bgMuseum.jpg")

    conn.execute("UPDATE definitions SET kind = 'screen'")
    guard = [{"file": "bgs/forest/bg.png"}]
    conn.execute("UPDATE definitions SET metadata_json = json_set(metadata_json, '$.art_guards', json(?))", (json.dumps(guard),))
    conn.execute("UPDATE definitions SET metadata_json = json_set(metadata_json, '$.gui.reason', 'all resolved components are GUI art')")
    conn.execute("UPDATE sites SET statement = 'show_screen'")
    conn.execute("UPDATE states SET components_json = '[{\"source\": \"gui/top.png\"}]', error = 'every component is a gui/ asset'")
    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "direct-file"
    assert row["strategy"] == "screen-wrapper"
    assert row["output_path"].endswith("bg.png")


def test_zero_state_gui_navigation_is_filtered(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "interactUIDND"
    records[1]["renderable"] = False
    records[1]["states"] = []
    records[1]["uses_images"] = ["dndCabins1", "dndCenter"]
    records[1]["control_assets"] = ["gui/nav/right.png", "gui/nav/right-hover.png"]
    records[1]["gui"] = {"reason": "all resolved components are GUI art, but widget actions advance the story"}
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "interactUIDND"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "gui_navigation.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert result.gui_filtered_usages == 1
    assert row["status"] == "gui-filtered"


def test_native_animated_overlay_is_retained_as_scene_group(tmp_path: Path) -> None:
    game = tmp_path / "game"
    (game / "bgs/river").mkdir(parents=True)
    (game / "bgs/river/river1.png").write_bytes(b"fake")
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["name"] = records[1]["tag"] = "riverFX"
    records[1]["animation"] = {
        "full_animation_exported": False,
        "full_static_scene": False,
        "role": "scene-overlay",
        "frames": ["bgs/river/river1.png"],
        "representative_frame": "bgs/river/river1.png",
        "repeat": True,
    }
    records[1]["standalone"] = {"standalone": True, "role": "scene-overlay"}
    records[1]["states"] = records[1]["states"][:1]
    records[2]["name"] = records[2]["tag"] = "riverFX"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "animation.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "direct-file"
    assert row["strategy"] == "scene-group"
    assert row["output_path"].endswith("river1.png")
    assert "provenance only" in row["reason"]["reason"]

    conn.execute(
        "UPDATE definitions SET metadata_json = json_set(metadata_json, '$.animation.frames', json('[\"missing.png\"]'))"
    )
    result = refresh_substitution_matrix(conn, "run", game_folder=game)
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 1
    assert row["status"] == "blocked-asset"


def test_missing_required_components_retain_native_definition(tmp_path: Path) -> None:
    from converter.composite.storage.matrix import _native_incomplete_scene_result

    result = _native_incomplete_scene_result(
        {
            "states": [
                {
                    "row": {
                        "output_path": None,
                        "error": "missing components: bgs/museum/bgMuseum.jpg",
                        "integrity": "valid",
                        "components_json": "[]",
                    },
                    "metadata": {},
                }
            ]
        },
        tmp_path,
    )
    assert result is not None
    assert result[:3] == (
        "native-retained",
        "scene-group",
        None,
    )


def test_native_generic_animation_is_retained_as_scene_group(tmp_path: Path) -> None:
    from converter.composite.storage.matrix import _native_animation_result

    game = tmp_path / "game"
    (game / "fx").mkdir(parents=True)
    (game / "fx/a.png").write_bytes(b"fake")
    (game / "fx/b.png").write_bytes(b"fake")
    result = _native_animation_result(
        {
            "metadata": {
                "animation": {
                    "role": "animation",
                    "frames": ["fx/a.png", "fx/b.png"],
                    "representative_frame": "fx/a.png",
                    "full_animation_exported": False,
                    "full_static_scene": False,
                },
                "standalone": {"standalone": True, "role": "animation"},
            }
        },
        game,
    )
    assert result is not None
    assert result[:2] == ("direct-file", "scene-group")
    assert result[2].replace("\\", "/").endswith("fx/a.png")


def test_native_screen_without_visual_dependencies_is_nonvisual(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["kind"] = "screen"
    records[1]["name"] = records[1]["tag"] = "nativeScreen"
    records[1]["renderable"] = False
    records[1]["gui"] = {"total_assets": 0}
    records[1]["uses_images"] = []
    records[1]["uses_images_static"] = []
    records[1]["art_guards"] = []
    records[1]["control_assets"] = ["xxx/photos/photoUIReplay.png"]
    records[1]["states"] = records[1]["states"][:1]
    records[1]["states"][0]["status"] = "skipped"
    records[1]["states"][0]["components"] = []
    records[1]["states"][0].pop("output_path")
    records[2]["statement"] = "show_screen"
    records[2]["name"] = records[2]["tag"] = "nativeScreen"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "native_screen.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "non-visual-noop"

    conn.execute(
        "UPDATE definitions SET metadata_json = json_set(metadata_json, '$.gui.total_assets', 1)"
    )
    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 1

    conn.execute(
        "UPDATE definitions SET metadata_json = json_set(metadata_json, '$.gui.total_assets', 0)"
    )
    conn.execute(
        "UPDATE states SET components_json = '[{\"source\": \"story.png\"}]'"
    )
    result = refresh_substitution_matrix(conn, "run")
    assert result.blocked_usages == 1

    conn.execute("UPDATE definitions SET kind = 'layeredimage'")
    conn.execute("UPDATE sites SET statement = 'show'")
    conn.execute("UPDATE states SET components_json = '[]'")
    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "non-visual-noop"


def test_say_with_attributes_uses_definition_dispatch(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records[2]["statement"] = "say"
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "say_attributes.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(_manifest_for_valid_sample()), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert row["status"] == "definition-dispatch"
    assert row["strategy"] == "definition-dispatch"
    assert "say-with-attributes" in row["reason"]["reason"]


def test_attribute_free_say_is_nonvisual_not_a_missing_output(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "say.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(json.dumps(_manifest_for_valid_sample()), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)
    conn.execute("UPDATE sites SET statement = 'say'")
    conn.execute("UPDATE definition_usages SET attributes_json = '[]'")

    result = refresh_substitution_matrix(conn, "run")
    row = substitution_matrix(conn, "run")[0]
    assert result.blocked_usages == 0
    assert result.non_visual_usages == 1
    assert row["status"] == "non-visual-noop"


def test_ingest_records_decompiled_source_hashes(tmp_path: Path) -> None:
    import hashlib

    conn = _new_db(tmp_path)
    game = tmp_path / "game"
    game.mkdir()
    source = game / "a.rpy"
    source.write_text("label start:\n    show ha hb1\n", encoding="utf-8")
    shard = _write_shard(tmp_path / "hashed.ndjson", _sample_records())
    stats = ingest_shard(conn, "run", shard, source_root=game)
    assert stats.complete
    recorded = conn.execute(
        "SELECT source_hash FROM sites WHERE source_file = 'game/a.rpy'"
    ).fetchone()[0]
    assert recorded == hashlib.sha256(source.read_bytes()).hexdigest()


def test_ingest_context_hashes_each_usage_source_once_across_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from converter.composite.storage import ingest as ingest_module

    conn = _new_db(tmp_path)
    game = tmp_path / "game"
    game.mkdir()
    source = game / "a.rpy"
    source.write_text("label start:\n    show ha hb1\n", encoding="utf-8")
    records = _sample_records()
    usages = []
    for line in (10, 11, 12):
        usage = dict(records[2])
        usage["line"] = line
        usages.append(usage)
    first_shard = _write_shard(tmp_path / "first.ndjson", records[:2] + usages)
    supplied = dict(records[2])
    supplied["line"] = 13
    supplied["source_hash"] = "supplied-hash"
    computed = dict(records[2])
    computed["line"] = 14
    second_shard = _write_shard(
        tmp_path / "second.ndjson", [supplied, computed]
    )

    original_hash = ingest_module._sha256_file
    hashed_paths: list[Path] = []

    def counted_hash(path: Path) -> str:
        hashed_paths.append(path)
        return original_hash(path)

    monkeypatch.setattr(ingest_module, "_sha256_file", counted_hash)
    context = ingest_module.IngestContext(conn, "run", game)
    assert ingest_module.ingest_shard(
        conn,
        "run",
        first_shard,
        source_root=game,
        context=context,
    ).complete
    assert ingest_module.ingest_shard(
        conn,
        "run",
        second_shard,
        source_root=game,
        context=context,
    ).complete

    assert hashed_paths.count(source.resolve()) == 1
    supplied_site = conn.execute(
        "SELECT source_hash FROM sites WHERE source_file = 'game/a.rpy' AND source_line = 13"
    ).fetchone()
    assert supplied_site[0] == "supplied-hash"


def test_ingest_context_invalidates_negative_definition_lookup(tmp_path: Path) -> None:
    records = _sample_records()
    before = dict(records[2])
    after = dict(records[2])
    after["line"] = 11
    shard = _write_shard(
        tmp_path / "late-definition.ndjson",
        [records[0], before, records[1], after],
    )
    conn = _new_db(tmp_path)

    assert ingest_shard(conn, "run", shard).complete
    statuses = conn.execute(
        """
        SELECT st.source_line, du.status FROM definition_usages du
        JOIN sites st ON st.site_id = du.site_id
        ORDER BY st.source_line
        """
    ).fetchall()
    assert [tuple(row) for row in statuses] == [
        (10, "unmapped-definition"),
        (11, "pending"),
    ]


def test_ingest_context_preserves_site_hash_rules(tmp_path: Path) -> None:
    from converter.composite.storage import ingest as ingest_module

    records = _sample_records()
    usages = []
    for line, source_hash in (
        (10, "first-hash"),
        (10, None),
        (11, None),
        (11, "filled-hash"),
    ):
        usage = dict(records[2])
        usage["line"] = line
        usage["source_hash"] = source_hash
        usages.append(usage)
    shard = _write_shard(tmp_path / "site-hashes.ndjson", records[:2] + usages)
    conn = _new_db(tmp_path)
    context = ingest_module.IngestContext(conn, "run", None)
    assert ingest_module.ingest_shard(
        conn, "run", shard, context=context
    ).complete
    hashes = conn.execute(
        """
        SELECT source_line, source_hash FROM sites
        WHERE source_file = 'game/a.rpy' ORDER BY source_line
        """
    ).fetchall()
    assert [tuple(row) for row in hashes] == [
        (10, "first-hash"),
        (11, "filled-hash"),
    ]

    conflicting = dict(records[2])
    conflicting["source_hash"] = "changed-hash"
    conflict_shard = _write_shard(tmp_path / "conflict.ndjson", [conflicting])
    with pytest.raises(ValueError, match="source hash changed"):
        ingest_module.ingest_shard(
            conn, "run", conflict_shard, context=context
        )
    with pytest.raises(RuntimeError, match="invalid after a failed ingestion"):
        ingest_module.ingest_shard(
            conn, "run", conflict_shard, context=context
        )


@pytest.mark.parametrize(
    ("batch_size", "committed_records"),
    [(1, 2), (3, 0)],
)
def test_ingest_context_rollback_resume_matches_uninterrupted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batch_size: int,
    committed_records: int,
) -> None:
    from converter.composite.storage import ingest as ingest_module

    game = tmp_path / "game"
    game.mkdir()
    (game / "a.rpy").write_text("label start:\n", encoding="utf-8")
    shard = _write_shard(tmp_path / "resume.ndjson", _sample_records())
    resumed_conn = _new_db(tmp_path, "resumed.sqlite")
    context = ingest_module.IngestContext(resumed_conn, "run", game)
    original_usage = ingest_module._upsert_usage

    def fail_usage(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected batch failure")

    monkeypatch.setattr(ingest_module, "_upsert_usage", fail_usage)
    with pytest.raises(RuntimeError, match="injected batch failure"):
        ingest_module.ingest_shard(
            resumed_conn,
            "run",
            shard,
            batch_size=batch_size,
            source_root=game,
            context=context,
        )
    source = resumed_conn.execute(
        "SELECT byte_offset, records_read, complete FROM ingest_sources"
    ).fetchone()
    assert source["records_read"] == committed_records
    assert (source["byte_offset"] > 0) is (committed_records > 0)
    assert source["complete"] == 0
    assert context.state_rows == []
    assert context.usage_rows == []
    assert context.state_site_rows == []
    assert context.state_source_rows == []
    assert resumed_conn.execute(
        "SELECT COUNT(*) FROM sites WHERE source_file = 'game/a.rpy'"
    ).fetchone()[0] == 0
    with pytest.raises(RuntimeError, match="invalid after a failed ingestion"):
        ingest_module.ingest_shard(
            resumed_conn,
            "run",
            shard,
            source_root=game,
            context=context,
        )

    monkeypatch.setattr(ingest_module, "_upsert_usage", original_usage)
    resumed = ingest_module.ingest_shard(
        resumed_conn,
        "run",
        shard,
        source_root=game,
        context=ingest_module.IngestContext(resumed_conn, "run", game),
    )
    assert resumed.complete
    assert resumed.records_read == len(_sample_records())

    control_conn = _new_db(tmp_path, "control.sqlite")
    assert ingest_module.ingest_shard(
        control_conn, "run", shard, source_root=game
    ).complete
    for table, order_column in (
        ("definitions", "definition_id"),
        ("states", "state_id"),
        ("sites", "site_id"),
        ("state_sites", "state_id, site_id, role"),
        ("state_sources", "state_id, ordinal, source"),
        ("definition_usages", "usage_id"),
        ("errors", "error_id"),
        ("ingest_sources", "path"),
    ):
        resumed_rows = resumed_conn.execute(
            f"SELECT * FROM {table} ORDER BY {order_column}"
        ).fetchall()
        control_rows = control_conn.execute(
            f"SELECT * FROM {table} ORDER BY {order_column}"
        ).fetchall()
        assert [dict(row) for row in resumed_rows] == [
            dict(row) for row in control_rows
        ]


def test_batched_state_links_preserve_duplicate_rules(tmp_path: Path) -> None:
    records = _sample_records()
    state = records[1]["states"][0]
    records[1]["states"] = [state]
    provenance = state["produced_by"][0]
    state["produced_by"] = [provenance, provenance]
    component = state["components"][0]
    state["components"] = [component, component]
    shard = _write_shard(tmp_path / "duplicate-links.ndjson", records)
    conn = _new_db(tmp_path)

    assert ingest_shard(conn, "run", shard, batch_size=100).complete
    assert conn.execute("SELECT COUNT(*) FROM state_sites").fetchone()[0] == 1
    # Repeated source artwork at distinct ordinals remains distinct.
    assert conn.execute("SELECT COUNT(*) FROM state_sources").fetchone()[0] == 2
    checks = database_checks(conn)
    assert checks.integrity == "ok"
    assert checks.foreign_key_violations == ()


def test_v1_database_is_migrated_with_usage_output_links(tmp_path: Path) -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE definition_usages (
            usage_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            definition_id TEXT,
            site_id TEXT NOT NULL,
            raw_name TEXT,
            attributes_json TEXT NOT NULL DEFAULT '[]',
            cumulative_attrs_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL,
            strategy TEXT,
            reason_json TEXT NOT NULL DEFAULT '{}'
        );
        PRAGMA user_version = 1;
        """
    )
    from converter.composite.storage import initialize_schema

    initialize_schema(conn)
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(definition_usages)").fetchall()
    }
    assert "state_id" in columns
    assert "output_path" in columns
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6


def test_storage_cli_ingests_exports_and_finalizes(tmp_path: Path) -> None:
    shard = _write_shard(tmp_path / "cli.ndjson", _sample_records())
    database = tmp_path / "cli.sqlite"
    export_path = tmp_path / "cli-export.json"
    result = CliRunner().invoke(
        storage_app,
        [
            "--shard",
            str(shard),
            "--database",
            str(database),
            "--run-id",
            "cli-run",
            "--provider",
            "test",
            "--finalize",
            "--require-apply-ready",
            "--export",
            str(export_path),
        ],
    )

    assert result.exit_code == 1  # pending usage coverage blocks apply-ready
    payload = json.loads(result.output)
    assert payload["run_id"] == "cli-run"
    assert payload["ingest"]["definitions"] == 1
    assert payload["database"]["integrity"] == "ok"
    assert payload["finalize"]["lifecycle"] == "partial"
    assert payload["finalize"]["apply_ready"] is False
    assert export_path.exists()
    assert not export_path.with_name(export_path.name + ".tmp").exists()

    conn = connect(database, readonly=True)
    assert conn.execute("SELECT COUNT(*) FROM states").fetchone()[0] == 2
