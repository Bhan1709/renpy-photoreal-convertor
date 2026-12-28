"""Character, alias, narrator, and review-queue behavior tests."""

from __future__ import annotations

import json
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
from converter.composite.associate.ingest import ingest_association_shard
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


def test_actual_event_shard_ingests_scene_dialogues_idempotently(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    amber = register_character(conn, "run", CharacterInput("a", "Amber", "am"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('bg1', 'bg1', 'run', 'bgHome', 'bgHome', 'layeredimage', 'full-composite', '{}')
        """
    )
    conn.execute(
        """
        INSERT INTO states(
            state_id, definition_id, state_key, visual_key, components_json,
            coverage, integrity, standalone_eligibility, status, output_path
        ) VALUES ('s1', 'bg1', 's1', 'visual', '[]', 'runtime-resolved',
                  'valid', 'full-composite', 'rendered', 'out/bg.webp')
        """
    )
    records = [
        {
            "type": "scene_event",
            "kind": "scene-open",
            "order": 1,
            "components": [{"tag": "bgHome", "name": "bgHome", "source": "bg.jpg"}],
            "site": {"file": "game/a.rpyc", "line": 1, "label": "start"},
        },
        {
            "type": "say_event",
            "order": 2,
            "speaker": "a",
            "speaker_resolved": "Amber",
            "text": "Actual line",
            "site": {"file": "game/a.rpyc", "line": 2, "label": "start"},
        },
        {
            "type": "say_event",
            "order": 3,
            "speaker": None,
            "speaker_resolved": None,
            "text": "Actual narration",
            "site": {"file": "game/a.rpyc", "line": 3, "label": "start"},
        },
        {"type": "scene_event", "kind": "scene-close", "order": 4, "components": []},
        {
            "type": "say_event",
            "order": 5,
            "speaker": "a",
            "text": "Orphan",
            "site": {"file": "game/a.rpyc", "line": 4, "label": "start"},
        },
    ]
    shard = tmp_path / "association.ndjson"
    shard.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")

    stats = ingest_association_shard(conn, "run", shard)
    assert (stats.scene_events, stats.say_events, stats.scenes, stats.dialogues) == (2, 3, 1, 2)
    assert stats.open_reviews == 1
    scene = conn.execute("SELECT definition_id, state_id FROM scenes").fetchone()
    assert tuple(scene) == ("bg1", "s1")
    resolved = conn.execute(
        "SELECT character_id FROM dialogues WHERE text = 'Actual line'"
    ).fetchone()
    assert resolved[0] == amber
    assert conn.execute(
        "SELECT is_narrator FROM dialogues WHERE text = 'Actual narration'"
    ).fetchone()[0] == 1

    repeated = ingest_association_shard(conn, "run", shard)
    assert repeated.dialogues == 2
    assert repeated.open_reviews == 1
    assert conn.execute("SELECT COUNT(*) FROM scene_instances").fetchone()[0] == 1


def test_multi_definition_actual_scene_becomes_deterministic_group(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('bg1', 'bg1', 'run', 'bgA', 'bg', 'layeredimage', 'full-composite', '{}'),
                 ('bg2', 'bg2', 'run', 'bgB', 'bg', 'layeredimage', 'full-composite', '{}')
        """
    )
    shard = tmp_path / "ambiguous.ndjson"
    records = [
        {
            "type": "scene_event",
            "kind": "scene-open",
            "order": 1,
            "components": [{"tag": "bg", "name": "bg"}],
        },
        {
            "type": "say_event",
            "order": 2,
            "speaker": None,
            "text": "Unassociated",
            "site": {"file": "game/a.rpyc", "line": 2, "label": "start"},
        },
    ]
    shard.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")
    stats = ingest_association_shard(conn, "run", shard)
    assert stats.scenes == 1
    assert stats.dialogues == 1
    assert stats.open_reviews == 0
    scene = conn.execute("SELECT scene_id, definition_id, state_id FROM scenes").fetchone()
    assert scene["definition_id"] is None
    assert scene["state_id"] is None
    members = conn.execute(
        "SELECT definition_id FROM scene_members WHERE scene_id = ? ORDER BY ordinal",
        (scene["scene_id"],),
    ).fetchall()
    assert [row[0] for row in members] == ["bg1", "bg2"]
    assert conn.execute("SELECT is_narrator FROM dialogues").fetchone()[0] == 1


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


def test_derivation_cascade(tmp_path: Path) -> None:
    """verified own-sprite speech > grounded co-occurrence > inferred
    convention > explicit reviews; narrator and unresolved speakers never
    associate."""
    from converter.composite.associate import derive_character_associations

    conn = _db(tmp_path)
    register_character(conn, "run", CharacterInput("a", "Amber", "am"))
    register_character(conn, "run", CharacterInput("e", "Emma", "em"))
    captain = register_character(
        conn, "run", CharacterInput("capt", "Captain", "sc")
    )
    scarlet = register_character(
        conn, "run", CharacterInput("scar", "Scarlet", "sc")
    )

    def definition(definition_id: str, name: str) -> None:
        conn.execute(
            """
            INSERT INTO definitions(
                definition_id, definition_key, run_id, name, tag, kind,
                standalone_role, raw_json
            ) VALUES (?, ?, 'run', ?, ?, 'layeredimage', 'full-composite', '{}')
            """,
            (definition_id, f"key-{definition_id}", name, name),
        )

    for name in ("am", "amXS4", "em", "bgCafe", "scB"):
        definition(f"def-{name}", name)

    def show(name: str, line: int) -> dict:
        # Real shard show records always carry their site position; the
        # derivation consumes usages in per-file script order, so the shows
        # need theirs to express the intended interleaving.
        return {
            "statement": "show",
            "name": name,
            "tag": name,
            "source_file": "game/script.rpy",
            "line": line,
        }

    def say(speaker: str | None, tag: str | None, line: int) -> dict:
        return {
            "statement": "say",
            "speaker": speaker,
            "tag": tag,
            "source_file": "game/script.rpy",
            "line": line,
        }

    usages = [
        show("bgCafe", 5),
        show("am", 8),
        say("a", "am", 10),  # verified: Amber's own sprite
        say("a", "am", 12),  # second site, same verified link
        show("amXS4", 14),
        say("e", "em", 15),  # Emma speaks: grounded co-occurrence links
        say(None, None, 16),  # narrator: never associates
        # Unknown alias, but the hook recorded the speaking Character's
        # image tag 'em': resolved by say tag, never a review.
        say("ghost_speaker", "em", 17),
        show("scB", 19),
        say("capt", "sc", 20),  # Captain speaks while scB displayed
        show("em", 24),
        say("e", "em", 25),  # verified: Emma's own sprite
        # No alias and no say tag: stays an explicit review.
        say("???_voice", None, 26),
    ]

    stats = derive_character_associations(conn, "run", usages)

    assert stats.say_sites == 7
    assert stats.speakers_unresolved == 1
    assert stats.speakers_resolved_by_tag == 1
    rows = conn.execute(
        """
        SELECT d.name, c.display_name, cc.role, cc.confidence, cc.evidence_json
        FROM composite_characters cc
        JOIN definitions d ON d.definition_id = cc.definition_id
        JOIN characters c ON c.character_id = cc.character_id
        ORDER BY d.name, c.display_name
        """
    ).fetchall()
    found = {(r["name"], r["display_name"]): (r["role"], r["confidence"]) for r in rows}
    assert found[("am", "Amber")] == ("lead", "verified")
    assert found[("bgCafe", "Amber")] == ("supporting", "execution-grounded")
    assert found[("amXS4", "Emma")] == ("supporting", "execution-grounded")
    assert found[("bgCafe", "Emma")] == ("supporting", "execution-grounded")
    assert found[("em", "Emma")] == ("lead", "verified")
    # Captain spoke while am/amXS4/bgCafe/scB were displayed: grounded.
    assert found[("scB", "Captain")] == ("supporting", "execution-grounded")
    assert found[("am", "Captain")] == ("supporting", "execution-grounded")
    # amXS4 has no verified link: the boundary-safe convention adds Amber
    # alongside the grounded co-occurrence links.
    assert found[("amXS4", "Amber")] == ("lead", "inferred")

    verified_evidence = next(
        r["evidence_json"]
        for r in rows
        if r["name"] == "am" and r["display_name"] == "Amber"
    )
    assert "script.rpy:10" in verified_evidence

    # scB extends BOTH Captain's and Scarlet's tag: explicit review, no guess.
    reviews = conn.execute(
        """
        SELECT subject_id, reason, candidates_json FROM association_reviews
        WHERE reason = 'ambiguous-character-convention'
        """
    ).fetchall()
    assert len(reviews) == 1
    assert reviews[0]["subject_id"] == "def-scB"
    candidates = json.loads(reviews[0]["candidates_json"])
    assert set(candidates) == {captain, scarlet}
    assert captain != scarlet
    # ghost_speaker was resolved by its say tag, so only ???_voice remains.
    unresolved = conn.execute(
        "SELECT subject_id FROM association_reviews WHERE reason='unresolved-alias'"
    ).fetchall()
    assert [r["subject_id"] for r in unresolved] == ["???_voice"]

    coverage = association_coverage(conn, "run")
    assert coverage["composite_character_links"] == len(rows)
    assert stats.verified_links == 2
    assert stats.grounded_links == 9
    assert stats.inferred_links == 1
    assert stats.convention_reviews == 1
    assert stats.definitions_associated == 5


def test_derivation_is_idempotent(tmp_path: Path) -> None:
    from converter.composite.associate import derive_character_associations

    database = tmp_path / "assoc.sqlite"
    conn = connect(database)
    create_run(conn, provider="test", run_id="run")
    register_character(conn, "run", CharacterInput("a", "Amber", "am"))
    # An unresolved speaker forces a review write mid-derivation: the bare
    # INSERT must not poison the derivation's own transaction.
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            standalone_role, raw_json
        ) VALUES ('def-am', 'key-am', 'run', 'am', 'am', 'layeredimage',
                  'full-composite', '{}')
        """
    )
    conn.commit()
    usages = [
        {"statement": "say", "speaker": "a", "tag": "am",
         "source_file": "game/script.rpy", "line": 5},
        # No alias and no matching character tag: stays a review.
        {"statement": "say", "speaker": "ghost", "tag": "nomatch",
         "source_file": "game/script.rpy", "line": 6},
    ]

    first = derive_character_associations(conn, "run", usages)
    second = derive_character_associations(conn, "run", usages)
    conn.close()

    assert first.verified_links == second.verified_links == 1
    # Fresh connection: the derivation must have COMMITTED, not rolled back.
    fresh = connect(database, readonly=True)
    rows = fresh.execute("SELECT COUNT(*) FROM composite_characters").fetchone()[0]
    reviews = fresh.execute(
        "SELECT COUNT(*) FROM association_reviews WHERE reason='unresolved-alias'"
    ).fetchone()[0]
    fresh.close()
    assert rows == 1
    assert reviews == 1


def test_say_tag_resolves_ambiguous_and_unknown_speakers(tmp_path: Path) -> None:
    """The say site's image tag breaks alias ties with evidence: Captain's
    variable collides with Carmen, but a 'sc' say can only be Captain; a
    tag shared by two characters (Captain/Scarlet on 'sc') stays a review."""
    from converter.composite.associate import derive_character_associations

    conn = _db(tmp_path)
    register_character(conn, "run", CharacterInput("car", "Carmen", "ca"))
    captain = register_character(
        conn, "run", CharacterInput("ca", "Captain", "sc")
    )
    scarlet = register_character(
        conn, "run", CharacterInput("sc", "Scarlet", "sc")
    )
    # Captain redefines the 'ca' variable, so the alias 'ca' is ambiguous
    # between Captain and Carmen; 'sc' is ambiguous with Scarlet.
    for name in ("ca", "sc"):
        conn.execute(
            """
            INSERT INTO definitions(
                definition_id, definition_key, run_id, name, tag, kind,
                standalone_role, raw_json
            ) VALUES (?, ?, 'run', ?, ?, 'layeredimage', 'full-composite', '{}')
            """,
            (f"def-{name}", f"key-{name}", name, name),
        )

    def say(speaker: str, tag: str, line: int) -> dict:
        return {
            "statement": "say",
            "speaker": speaker,
            "tag": tag,
            "source_file": "game/script.rpy",
            "line": line,
        }

    usages = [
        say("ca", "sc", 10),  # ambiguous alias 'ca' + tag 'sc' -> Captain
        say("ca", "ca", 12),  # ambiguous alias 'ca' + tag 'ca' -> Carmen
        say("sc", "sc", 14),  # tag 'sc' shared by both candidates: review
    ]

    stats = derive_character_associations(conn, "run", usages)

    assert stats.speakers_resolved_by_tag == 2
    assert stats.speakers_unresolved == 1
    rows = conn.execute(
        """
        SELECT d.name, ch.display_name, cc.confidence FROM composite_characters cc
        JOIN definitions d ON d.definition_id = cc.definition_id
        JOIN characters ch ON ch.character_id = cc.character_id AND ch.run_id = cc.run_id
        ORDER BY d.name
        """
    ).fetchall()
    assert [(r["name"], r["display_name"], r["confidence"]) for r in rows] == [
        ("ca", "Carmen", "verified"),
        ("sc", "Captain", "verified"),
    ]
    reviews = conn.execute(
        "SELECT subject_id, reason, candidates_json FROM association_reviews"
    ).fetchall()
    assert [(r["subject_id"], r["reason"]) for r in reviews] == [
        ("sc", "ambiguous-alias")
    ]
    candidates = json.loads(reviews[0]["candidates_json"])
    assert set(candidates) == {captain, scarlet}


def test_name_tier_infers_unique_display_name(tmp_path: Path) -> None:
    """Sprite names composed from a character's display name
    (deniseIdle -> Nurse Denise) infer even when the tag convention
    cannot reach them."""
    from converter.composite.associate import derive_character_associations

    conn = _db(tmp_path)
    register_character(
        conn, "run", CharacterInput("den", "Nurse Denise", "nurse")
    )
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            standalone_role, raw_json
        ) VALUES ('def-deniseIdle', 'key-1', 'run', 'deniseIdle', 'deniseIdle', 'layeredimage', 'full-composite', '{}')
        """
    )
    stats = derive_character_associations(conn, "run", [])
    assert stats.name_inferred_links == 1
    rows = conn.execute(
        """
        SELECT c.display_name, cc.role, cc.confidence FROM composite_characters cc
        JOIN characters c ON c.character_id = cc.character_id
        WHERE cc.definition_id = 'def-deniseIdle'
        """
    ).fetchall()
    assert [(r["display_name"], r["role"], r["confidence"]) for r in rows] == [
        ("Nurse Denise", "lead", "inferred")
    ]
    evidence = conn.execute(
        "SELECT evidence_json FROM composite_characters WHERE definition_id = 'def-deniseIdle'"
    ).fetchone()["evidence_json"]
    assert "deniseIdle" in evidence


def test_name_tier_ambiguous_two_names_is_a_review(tmp_path: Path) -> None:
    """janePaigeIdle1 contains TWO characters' names: an honest review,
    never a guess."""
    from converter.composite.associate import derive_character_associations

    conn = _db(tmp_path)
    register_character(conn, "run", CharacterInput("ja", "Jane", "ja"))
    register_character(conn, "run", CharacterInput("pa", "Paige", "pa"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            standalone_role, raw_json
        ) VALUES ('def-janePaige', 'key-2', 'run', 'janePaigeIdle1', 'janePaigeIdle1', 'layeredimage', 'full-composite', '{}')
        """
    )
    stats = derive_character_associations(conn, "run", [])
    assert stats.name_inferred_links == 0
    assert stats.name_reviews == 1
    links = conn.execute(
        "SELECT COUNT(*) c FROM composite_characters WHERE definition_id = 'def-janePaige'"
    ).fetchone()["c"]
    assert links == 0
    review = conn.execute(
        """
        SELECT reason, candidates_json FROM association_reviews
        WHERE subject_id = 'def-janePaige'
        """
    ).fetchone()
    assert review["reason"] == "ambiguous-character-name"


def test_manual_override_resolves_the_sc_decision(tmp_path: Path) -> None:
    """Captain and Scarlet share the sc say tag: without a decision the
    definitions stay reviewed; with the user's decision (Scarlet) they link
    as manual leads and the reviews close."""
    from converter.composite.associate import derive_character_associations

    conn = _db(tmp_path)
    captain = register_character(conn, "run", CharacterInput("ca", "Captain", "sc"))
    scarlet = register_character(conn, "run", CharacterInput("sc", "Scarlet", "sc"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            standalone_role, raw_json
        ) VALUES ('def-scB', 'key-3', 'run', 'scB', 'scB', 'layeredimage', 'full-composite', '{}')
        """
    )

    # No decision yet: honest review.
    derive_character_associations(conn, "run", [])
    review = conn.execute(
        "SELECT status, reason FROM association_reviews WHERE subject_id = 'def-scB'"
    ).fetchone()
    assert review["reason"] == "ambiguous-character-convention"
    assert review["status"] == "open"

    # The user's decision: the shared tag belongs to Scarlet.
    stats = derive_character_associations(
        conn, "run", [], manual_overrides={"sc": ["Scarlet"]}
    )
    assert stats.manual_links == 1
    rows = conn.execute(
        """
        SELECT c.display_name, cc.role, cc.confidence, cc.evidence_json
        FROM composite_characters cc
        JOIN characters c ON c.character_id = cc.character_id
        WHERE cc.definition_id = 'def-scB'
        """
    ).fetchall()
    assert [(r["display_name"], r["role"], r["confidence"]) for r in rows] == [
        ("Scarlet", "lead", "manual")
    ]
    assert "association_manual.json" in rows[0]["evidence_json"]
    resolved = conn.execute(
        "SELECT status, resolution_json FROM association_reviews WHERE subject_id = 'def-scB'"
    ).fetchone()
    assert resolved["status"] == "resolved"
    assert "Scarlet" in resolved["resolution_json"]
    assert captain != scarlet


def test_manual_override_with_unknown_name_keeps_review_open(
    tmp_path: Path,
) -> None:
    """An override naming no registered character must not silently link
    nobody: the review stays open with the failed override in evidence."""
    from converter.composite.associate import derive_character_associations

    conn = _db(tmp_path)
    register_character(conn, "run", CharacterInput("ca", "Captain", "sc"))
    register_character(conn, "run", CharacterInput("sc", "Scarlet", "sc"))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            standalone_role, raw_json
        ) VALUES ('def-scB', 'key-4', 'run', 'scB', 'scB', 'layeredimage', 'full-composite', '{}')
        """
    )
    stats = derive_character_associations(
        conn, "run", [], manual_overrides={"sc": ["Scarlette"]}
    )
    assert stats.manual_links == 0
    links = conn.execute(
        "SELECT COUNT(*) c FROM composite_characters WHERE definition_id = 'def-scB'"
    ).fetchone()["c"]
    assert links == 0
    review = conn.execute(
        "SELECT status, evidence_json FROM association_reviews WHERE subject_id = 'def-scB'"
    ).fetchone()
    assert review["status"] == "open"
    assert "Scarlette" in review["evidence_json"]
