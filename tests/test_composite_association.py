"""Character, alias, narrator, and review-queue behavior tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from converter.composite.associate.characters import (
    AssociateDefinitionInput,
    CharacterInput,
    associate_definition_characters,
    association_coverage,
    normalize_alias,
    register_character,
    resolve_speaker,
)
from converter.composite.associate.dialogues import (
    DialogueInput,
    SceneInput,
    add_dialogue,
    create_scene_instance,
    select_scene_dialogues,
)
from converter.composite.associate.scenes import SceneEvent, apply_scene_events
from converter.composite.storage import connect, create_run


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "assoc.sqlite")
    create_run(conn, provider="test", run_id="run")
    return conn


def test_character_aliases_and_narrator_resolution(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    hazel = register_character(
        conn,
        "run",
        CharacterInput(
            variable="h",
            display_name="Hazel",
            image_tag="ha",
            aliases=("Haz",),
            speaker_variables=("h", "hazel"),
        ),
    )
    emma = register_character(
        conn,
        "run",
        CharacterInput(variable="e", display_name="Emma", image_tag="em"),
    )
    assert normalize_alias("  Hazel\n") == "hazel"
    assert resolve_speaker(conn, "run", "h").character_id == hazel
    assert resolve_speaker(conn, "run", "Haz").character_id == hazel
    assert resolve_speaker(conn, "run", None).character_id == "narrator"
    assert resolve_speaker(conn, "run", "  ").status == "narrator"

    unknown = resolve_speaker(conn, "run", "some_dynamic_speaker")
    assert unknown.status == "unresolved-alias"
    assert unknown.character_id is None
    assert unknown.review_id is not None

    # Same alias on two different characters must not be silently merged.
    register_character(
        conn,
        "run",
        CharacterInput(variable="em2", display_name="Haz", image_tag="other"),
    )
    ambiguous = resolve_speaker(conn, "run", "haz")
    assert ambiguous.status == "ambiguous-alias"
    assert ambiguous.character_id is None
    assert ambiguous.review_id is not None

    assert emma != hazel


def test_composite_supports_multiple_characters_and_review_counts(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    first = register_character(conn, "run", CharacterInput("a", "Amber", "am"))
    second = register_character(conn, "run", CharacterInput("e", "Emma", "em"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', 'run', 'scene', 'scene', 'screen', 'full-composite', '{}')
        """
    )
    associate_definition_characters(
        conn,
        "run",
        "def1",
        [
            AssociateDefinitionInput(first, role="primary", confidence="verified", evidence={"source": "image_tag"}),
            AssociateDefinitionInput(second, role="supporting", confidence="execution-grounded", evidence={"source": "dialogue"}),
        ],
    )
    rows = conn.execute(
        "SELECT character_id, role, confidence FROM composite_characters ORDER BY character_id"
    ).fetchall()
    assert [(row["character_id"], row["role"]) for row in rows] == [
        (first, "primary"),
        (second, "supporting"),
    ]
    coverage = association_coverage(conn, "run")
    assert coverage["composite_character_links"] == 2
    assert coverage["aliases_resolved"] >= 2


def test_scene_dialogue_is_capped_and_narrator_and_reviews_are_explicit(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    amber = register_character(conn, "run", CharacterInput("a", "Amber", "am"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def-scene', 'key-scene', 'run', 'scene', 'scene', 'screen', 'full-composite', '{}')
        """
    )
    scene_id, instance_id = create_scene_instance(
        conn,
        "run",
        SceneInput(scene_definition_id="def-scene", state_id=None, witness_id=None, start_order=10),
    )
    assert instance_id
    for order, (speaker, text) in enumerate(
        [
            ("a", "First line"),
            (None, "Narration"),
            ("a", "Second line"),
            ("unknown_alias", "Unknown line"),
            ("a", "Third line"),
            ("a", "Third line"),
        ],
        start=11,
    ):
        add_dialogue(
            conn,
            "run",
            DialogueInput(
                scene_instance_id=instance_id,
                speaker=speaker,
                text=text,
                execution_order=order,
            ),
        )
    rows = select_scene_dialogues(conn, "run", scene_id)
    assert len(rows) == 3
    assert [row["text"] for row in rows] == ["First line", "Narration", "Second line"]
    assert rows[0]["character_id"] == amber
    assert rows[1]["is_narrator"] == 1
    assert conn.execute("SELECT COUNT(*) FROM association_reviews").fetchone()[0] == 1

    # A transparent character sprite is not a scene-dialogue product.
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def-sprite', 'key-sprite', 'run', 'sprite', 'sprite', 'layeredimage', 'full-composite', '{}')
        """
    )
    sprite_id, _ = create_scene_instance(
        conn,
        "run",
        SceneInput(scene_definition_id="def-sprite", role="character-sprite"),
    )
    assert conn.execute(
        "SELECT association_status FROM scenes WHERE scene_id = ?", (sprite_id,)
    ).fetchone()[0] == "not-applicable"


def test_scene_timeline_does_not_carry_dialogue_across_scene_changes(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    amber = register_character(conn, "run", CharacterInput("a", "Amber", "am"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('bg-a', 'bg-a', 'run', 'bgA', 'bgA', 'layeredimage', 'full-composite', '{}'),
                 ('bg-b', 'bg-b', 'run', 'bgB', 'bgB', 'layeredimage', 'full-composite', '{}')
        """
    )
    apply_scene_events(
        conn,
        "run",
        [
            SceneEvent(kind="scene-open", definition_id="bg-a", execution_order=1),
            SceneEvent(kind="say", speaker="a", text="Amber only", execution_order=2),
            SceneEvent(kind="scene-change", definition_id="bg-b", execution_order=3),
            SceneEvent(kind="say", speaker=None, text="Narrator only", execution_order=4),
            SceneEvent(kind="scene-close", execution_order=5),
            SceneEvent(kind="say", speaker="a", text="Orphan line", execution_order=6),
        ],
    )
    scenes = conn.execute("SELECT scene_id FROM scenes ORDER BY scene_id").fetchall()
    assert len(scenes) == 2
    first_dialogue = conn.execute(
        "SELECT scene_instance_id, character_id FROM dialogues WHERE text = 'Amber only'"
    ).fetchone()
    second_dialogue = conn.execute(
        "SELECT scene_instance_id, character_id, is_narrator FROM dialogues WHERE text = 'Narrator only'"
    ).fetchone()
    assert first_dialogue["scene_instance_id"] != second_dialogue["scene_instance_id"]
    assert second_dialogue["is_narrator"] == 1
    assert amber == first_dialogue["character_id"]
    reasons = {
        row["reason"] for row in conn.execute("SELECT reason FROM association_reviews")
    }
    assert "orphaned-dialogue" in reasons


def test_unknown_character_association_is_rejected(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', 'run', 'scene', 'scene', 'screen', 'full-composite', '{}')
        """
    )
    try:
        associate_definition_characters(
            conn,
            "run",
            "def1",
            [AssociateDefinitionInput("missing", evidence={"source": "guess"})],
        )
    except ValueError as exc:
        assert "unknown character_id" in str(exc)
    else:
        raise AssertionError("unknown character must not be silently associated")
