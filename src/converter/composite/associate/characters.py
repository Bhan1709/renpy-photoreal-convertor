"""Character/alias registration and conservative speaker resolution."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..storage.db import canonical_json, stable_hash, transaction

_NARRATOR_ID = "narrator"


@dataclass(frozen=True)
class CharacterInput:
    variable: str | None
    display_name: str
    image_tag: str | None = None
    aliases: tuple[str, ...] = ()
    speaker_variables: tuple[str, ...] = ()
    source_file: str | None = None
    source_line: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AssociateDefinitionInput:
    character_id: str
    role: str = "supporting"
    confidence: str = "verified"
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SpeakerResolution:
    character_id: str | None
    status: str
    review_id: str | None = None


def normalize_alias(value: Any) -> str:
    """Conservative alias normalization; never fuzzy-merges names."""
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _character_id(run_id: str, record: CharacterInput) -> str:
    return "character:" + stable_hash(
        {
            "run_id": run_id,
            "variable": record.variable,
            "name": record.display_name,
            "tag": record.image_tag,
        }
    )


def _review(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    subject_type: str,
    subject_id: str,
    reason: str,
    candidates: list[str],
    evidence: dict[str, Any],
) -> str:
    review_id = stable_hash(
        {
            "run_id": run_id,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "reason": reason,
            "candidates": candidates,
        }
    )
    conn.execute(
        """
        INSERT INTO association_reviews(
            review_id, run_id, subject_type, subject_id, reason,
            candidates_json, evidence_json, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open')
        ON CONFLICT(review_id) DO NOTHING
        """,
        (
            review_id,
            run_id,
            subject_type,
            subject_id,
            reason,
            canonical_json(candidates),
            canonical_json(evidence),
        ),
    )
    return review_id


def _register_alias(
    conn: sqlite3.Connection,
    run_id: str,
    character_id: str,
    alias: str,
    *,
    status: str,
    evidence: dict[str, Any],
) -> None:
    normalized = normalize_alias(alias)
    if not normalized:
        return
    alias_id = "alias:" + stable_hash(
        {"run_id": run_id, "alias": normalized, "character_id": character_id}
    )
    conn.execute(
        """
        INSERT INTO character_aliases(
            alias_id, run_id, character_id, alias, normalized_alias, status, evidence_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(alias_id) DO UPDATE SET
            character_id = excluded.character_id,
            status = excluded.status,
            evidence_json = excluded.evidence_json
        """,
        (alias_id, run_id, character_id, str(alias), normalized, status, canonical_json(evidence)),
    )


def register_character(conn: sqlite3.Connection, run_id: str, record: CharacterInput) -> str:
    """Insert a Character and its known aliases without inferred ownership."""
    character_id = _character_id(run_id, record)
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO characters(
                character_id, run_id, variable, display_name, image_tag,
                is_system, source_file, source_line, metadata_json
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            ON CONFLICT(run_id, character_id) DO UPDATE SET
                display_name = excluded.display_name,
                image_tag = excluded.image_tag,
                metadata_json = excluded.metadata_json
            """,
            (
                character_id,
                run_id,
                record.variable,
                record.display_name,
                record.image_tag,
                record.source_file,
                record.source_line,
                canonical_json(record.metadata),
            ),
        )
        aliases = {record.display_name, *record.aliases, *record.speaker_variables}
        if record.variable:
            aliases.add(record.variable)
        if record.image_tag:
            aliases.add(record.image_tag)
        for alias in sorted(aliases):
            _register_alias(
                conn,
                run_id,
                character_id,
                alias,
                status="resolved",
                evidence={"source": "character-definition"},
            )
    return character_id


def resolve_speaker(
    conn: sqlite3.Connection,
    run_id: str,
    speaker: Any,
    *,
    say_tag: str | None = None,
) -> SpeakerResolution:
    """Resolve a raw speaker to a character or an explicit review outcome.

    ``say_tag`` is the speaking Character's image tag as the hook recorded
    it on the say site. When the alias alone is ambiguous (several
    characters share one variable/name) or unknown, a tag that matches
    exactly one character resolves the say without becoming a guess: the
    hook read the tag from the very Character object that spoke.
    """
    if speaker is None or not str(speaker).strip():
        return SpeakerResolution(character_id=_NARRATOR_ID, status="narrator")
    raw = str(speaker).strip()
    normalized = normalize_alias(raw)
    rows = conn.execute(
        "SELECT character_id, status FROM character_aliases WHERE run_id = ? AND normalized_alias = ?",
        (run_id, normalized),
    ).fetchall()
    character_ids = sorted({str(row["character_id"]) for row in rows if row["character_id"]})
    if len(character_ids) == 1 and all(row["status"] == "resolved" for row in rows):
        return SpeakerResolution(character_id=character_ids[0], status="resolved")
    tag = str(say_tag or "").strip()
    if tag:
        tag_by_character = {
            str(row["character_id"]): str(row["image_tag"])
            for row in conn.execute(
                """
                SELECT character_id, image_tag FROM characters
                WHERE run_id = ? AND image_tag IS NOT NULL AND is_system = 0
                """,
                (run_id,),
            )
        }
        if character_ids:
            matches = [
                character_id
                for character_id in character_ids
                if tag_by_character.get(character_id) == tag
            ]
        else:
            matches = [
                character_id
                for character_id, image_tag in tag_by_character.items()
                if image_tag == tag
            ]
        if len(matches) == 1:
            return SpeakerResolution(
                character_id=matches[0], status="resolved-by-say-tag"
            )
    if not rows:
        review_id = _review(
            conn,
            run_id,
            subject_type="alias",
            subject_id=normalized,
            reason="unresolved-alias",
            candidates=[],
            evidence={"speaker": raw},
        )
        return SpeakerResolution(character_id=None, status="unresolved-alias", review_id=review_id)
    review_id = _review(
        conn,
        run_id,
        subject_type="alias",
        subject_id=normalized,
        reason="ambiguous-alias",
        candidates=character_ids,
        evidence={"speaker": raw, "candidate_characters": character_ids},
    )
    return SpeakerResolution(character_id=None, status="ambiguous-alias", review_id=review_id)


def associate_definition_characters(
    conn: sqlite3.Connection,
    run_id: str,
    definition_id: str,
    associations: list[AssociateDefinitionInput],
) -> None:
    """Attach all evidenced character associations to one composite."""
    with transaction(conn):
        conn.execute("DELETE FROM composite_characters WHERE definition_id = ?", (definition_id,))
        for association in associations:
            exists = conn.execute(
                "SELECT 1 FROM characters WHERE run_id = ? AND character_id = ?",
                (run_id, association.character_id),
            ).fetchone()
            if not exists:
                raise ValueError(f"unknown character_id: {association.character_id}")
            conn.execute(
                """
                INSERT INTO composite_characters(
                    run_id, definition_id, character_id, role, confidence, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(definition_id, character_id, role) DO UPDATE SET
                    confidence = excluded.confidence,
                    evidence_json = excluded.evidence_json
                """,
                (
                    run_id,
                    definition_id,
                    association.character_id,
                    association.role,
                    association.confidence,
                    canonical_json(association.evidence),
                ),
            )


def association_coverage(conn: sqlite3.Connection, run_id: str) -> dict[str, int]:
    """Return alias/association coverage without hiding review cases."""
    return {
        "aliases_resolved": conn.execute(
            "SELECT COUNT(*) FROM character_aliases WHERE run_id = ? AND status = 'resolved'",
            (run_id,),
        ).fetchone()[0],
        "aliases_unresolved": conn.execute(
            "SELECT COUNT(*) FROM character_aliases WHERE run_id = ? AND status = 'unresolved-alias'",
            (run_id,),
        ).fetchone()[0],
        "aliases_ambiguous": conn.execute(
            "SELECT COUNT(*) FROM character_aliases WHERE run_id = ? AND status = 'ambiguous-alias'",
            (run_id,),
        ).fetchone()[0],
        "review_open": conn.execute(
            "SELECT COUNT(*) FROM association_reviews WHERE run_id = ? AND status = 'open'",
            (run_id,),
        ).fetchone()[0],
        "composite_character_links": conn.execute(
            "SELECT COUNT(*) FROM composite_characters WHERE run_id = ?", (run_id,)
        ).fetchone()[0],
    }
