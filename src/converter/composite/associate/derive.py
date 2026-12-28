"""Derive composite↔character associations from execution evidence.

The introspection shard proves SITES (the walk executed them), not a full
interleaved execution stream: usage records are site-deduplicated, so the
linear ``scene_instances``/``dialogues`` timeline (which demands true
engine-ordered events, see ``associate.scenes``) is deliberately NOT
populated here. This module derives ``composite_characters`` from the
site evidence with an honest confidence cascade:

- ``verified`` (role ``lead``): a say site executed whose resolved speaker
  is character C and whose say tag equals the definition's tag. Ren'Py
  semantics make that C's own sprite: the say displayed (attributes) or
  addressed (no attributes) C's sprite at an executed site.
- ``execution-grounded`` (role ``supporting``): the say played while the
  definition was displayed. The co-display context is approximated from
  executed ``show``/``scene``/``hide`` sites in per-file script order —
  the same approximation ``build_scene_records`` publishes — and the
  caveat is recorded in ``evidence_json``. Co-occurrence is context, never
  ownership: two-hander scenes and CG screens associate every displayed
  composite with every speaker as ``supporting``.
- ``inferred`` (role ``lead``): definitions that received no execution
  evidence fall back to a unique, boundary-safe tag convention
  (``peXS6`` → ``pe``, ``katB`` → ``kat``; a lowercase continuation such
  as ``katB`` under ``ka`` never matches).
- ``manual``: ambiguous conventions (two characters share one tag, e.g.
  Captain and Scarlet both own ``sc``) and speakers that remain
  unresolvable after say-tag disambiguation go to
  ``association_reviews`` instead of guesses. Narrator lines never
  associate.

Say-tag disambiguation: the hook records the speaking Character's image
tag on every say site. When the speaker's alias alone is ambiguous
(several characters share one variable) or unknown, a tag matching
exactly one character resolves that say — evidence from the very
Character object that spoke, not a heuristic. When several candidates
share the tag (``sc``), the say stays an explicit review.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..storage.db import transaction
from .characters import (
    AssociateDefinitionInput,
    _review,
    associate_definition_characters,
    normalize_alias,
    resolve_speaker,
)

_NARRATOR_ID = "narrator"
_EXAMPLE_LIMIT = 5


@dataclass(frozen=True)
class DerivationStats:
    say_sites: int
    speakers_unresolved: int
    speakers_resolved_by_tag: int
    definitions_associated: int
    verified_links: int
    grounded_links: int
    inferred_links: int
    convention_reviews: int
    name_inferred_links: int = 0
    name_reviews: int = 0
    manual_links: int = 0


@dataclass
class _Link:
    character_id: str
    role: str
    confidence: str
    say_sites: list[str] = field(default_factory=list)
    display_sites: list[str] = field(default_factory=list)

    def evidence(self) -> dict[str, Any]:
        evidence: dict[str, Any] = {
            "say_sites": self.say_sites[:_EXAMPLE_LIMIT],
            "say_site_count": len(self.say_sites),
        }
        if self.display_sites:
            evidence["display_sites"] = self.display_sites[:_EXAMPLE_LIMIT]
            evidence["display_site_count"] = len(self.display_sites)
        if self.confidence == "execution-grounded":
            evidence["context"] = (
                "co-display approximated from executed show/scene/hide sites "
                "in per-file script order"
            )
        return evidence


def _convention_match(tag: str, image_tag: str) -> bool:
    """Boundary-safe prefix convention: ``katB`` matches ``kat`` not ``ka``."""
    if not tag.startswith(image_tag) or len(image_tag) >= len(tag):
        return False
    return not tag[len(image_tag)].islower()


def _site(u: dict[str, Any]) -> str:
    return f"{u.get('source_file')}:{u.get('line')}"


def load_manual_overrides(path: Path) -> dict[str, list[str]]:
    """Load user-authored association decisions: ``tag -> [display names]``.

    The file (``association_manual.json`` beside the staged game) is the
    resolution path for ``ambiguous-character-convention`` reviews: two
    characters sharing one say tag is a HUMAN decision, not a heuristic.
    Unknown display names are ignored by the derivation (the review stays
    open with the override noted in its evidence).
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    overrides: dict[str, list[str]] = {}
    for key, value in payload.items():
        if isinstance(value, list) and value:
            overrides[str(key)] = [str(name) for name in value]
    return overrides


def _camel_segments(name: str) -> set[str]:
    """Lowercased word segments of a definition name.

    ``janePaigeIdle1`` -> {jane, paige, idle, 1}; ``scXS1Eyes1`` ->
    {sc, xs, 1, eyes}. Mirrors how the game's authors compose sprite names
    from a character's display name plus a role suffix.
    """
    return {seg.lower() for seg in re.findall(r"[A-Za-z][a-z]*|\d+", name)}


def canonical_override_evidence(
    definition_name: str, names: list[str], missing: list[str]
) -> str:
    """Resolution payload recorded when a manual override closes a review."""
    return json.dumps(
        {
            "definition": definition_name,
            "resolved_to": names,
            "unresolved_names": missing,
            "source": "association_manual.json",
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _target_tag(u: dict[str, Any]) -> str:
    raw = str(u.get("tag") or u.get("name") or "").strip()
    return raw.split()[0] if raw.split() else raw


def derive_character_associations(
    conn: sqlite3.Connection,
    run_id: str,
    usages: list[dict[str, Any]],
    manual_overrides: Mapping[str, list[str]] | None = None,
) -> DerivationStats:
    """Derive and persist composite↔character links for one run.

    ``manual_overrides`` carries user-authored decisions (tag -> character
    display names, see :func:`load_manual_overrides`); they resolve
    ambiguous-convention reviews as ``manual`` links instead of leaving
    them open.

    The whole derivation is one atomic transaction. This matters beyond
    hygiene: ``resolve_speaker`` and the convention checks write review rows
    through bare INSERTs, which would otherwise open an implicit outer
    transaction and silently turn every nested ``transaction()`` into a
    savepoint — the final close would roll the derivation back.
    """
    with transaction(conn):
        return _derive_character_associations(
            conn, run_id, usages, manual_overrides
        )


def _derive_character_associations(
    conn: sqlite3.Connection,
    run_id: str,
    usages: list[dict[str, Any]],
    manual_overrides: Mapping[str, list[str]] | None = None,
) -> DerivationStats:
    """Derivation body; caller owns the transaction."""
    definitions: dict[str, dict[str, Any]] = {}
    for row in conn.execute(
        "SELECT definition_id, name, tag FROM definitions WHERE run_id = ?",
        (run_id,),
    ):
        definitions[str(row["definition_id"])] = {
            "name": str(row["name"]),
            "tag": str(row["tag"] or row["name"]),
        }
    by_tag: dict[str, list[str]] = {}
    for definition_id, info in definitions.items():
        by_tag.setdefault(info["tag"], []).append(definition_id)

    characters_by_tag: dict[str, set[str]] = {}
    characters_by_name: dict[str, str] = {}
    for row in conn.execute(
        """
        SELECT image_tag, character_id, display_name FROM characters
        WHERE run_id = ? AND image_tag IS NOT NULL AND is_system = 0
        """,
        (run_id,),
    ):
        characters_by_tag.setdefault(str(row["image_tag"]), set()).add(
            str(row["character_id"])
        )
        characters_by_name[normalize_alias(row["display_name"])] = str(
            row["character_id"]
        )

    displayed: dict[str, set[str]] = {}
    links: dict[tuple[str, str], _Link] = {}
    say_sites = 0
    speakers_unresolved = 0
    speakers_resolved_by_tag = 0
    overrides = dict(manual_overrides or {})

    # The co-display approximation below consumes show/scene/hide in
    # iteration order, and the shard writes usage records in WALK order —
    # inter-file interleaving would clear `displayed` on a scene from one
    # file while another file's dialogue was still pending, mis-attributing
    # execution-grounded links. Order the corpus the same way
    # build_scene_records publishes it: per file, by source line.
    ordered_usages = sorted(
        enumerate(usages),
        key=lambda pair: (
            str(pair[1].get("source_file") or ""),
            int(pair[1].get("line") or 0),
            pair[0],
        ),
    )

    for _usage_ordinal, usage in ordered_usages:
        statement = str(usage.get("statement") or "")
        if statement == "scene":
            displayed.clear()
        elif statement == "hide":
            displayed.pop(_target_tag(usage), None)
        if statement in ("scene", "show"):
            tag = _target_tag(usage)
            if tag and tag != "(clear)":
                displayed[tag] = set(by_tag.get(tag, ()))
            continue
        if statement != "say":
            continue
        speaker = usage.get("speaker")
        if speaker is None or not str(speaker).strip():
            continue
        say_sites += 1
        resolution = resolve_speaker(
            conn, run_id, speaker, say_tag=str(usage.get("tag") or "") or None
        )
        character_id = resolution.character_id
        if character_id is None or character_id == _NARRATOR_ID:
            if resolution.status != "narrator":
                speakers_unresolved += 1
            continue
        if resolution.status == "resolved-by-say-tag":
            speakers_resolved_by_tag += 1
        site = _site(usage)
        say_tag = str(usage.get("tag") or "").strip()
        displayed_set = {d for ids in displayed.values() for d in ids}
        own = set(by_tag.get(say_tag, ()))
        for definition_id in sorted(displayed_set | own):
            info = definitions[definition_id]
            key = (definition_id, character_id)
            link = links.get(key)
            if info["tag"] == say_tag:
                # The say displayed (or addressed) the speaker's own sprite.
                if link is None:
                    link = links[key] = _Link(
                        character_id=character_id,
                        role="lead",
                        confidence="verified",
                    )
                else:
                    link.role = "lead"
                    link.confidence = "verified"
                link.say_sites.append(site)
            else:
                if link is None:
                    link = links[key] = _Link(
                        character_id=character_id,
                        role="supporting",
                        confidence="execution-grounded",
                    )
                link.display_sites.append(site)

    associations: dict[str, list[AssociateDefinitionInput]] = {}
    for (definition_id, _character_id), link in links.items():
        associations.setdefault(definition_id, []).append(
            AssociateDefinitionInput(
                character_id=link.character_id,
                role=link.role,
                confidence=link.confidence,
                evidence=link.evidence(),
            )
        )

    convention_reviews = 0
    inferred = 0
    manual_links = 0
    name_inferred = 0
    name_reviews = 0
    for definition_id, info in sorted(definitions.items()):
        if any(
            item.confidence == "verified"
            for item in associations.get(definition_id, [])
        ):
            # Execution-proven own-sprite speech outranks the convention.
            continue
        tag = info["tag"]
        if not tag or tag == "(clear)":
            continue
        override_names = overrides.get(tag)
        matches: set[str] = set()
        for image_tag, character_ids in characters_by_tag.items():
            if _convention_match(tag, image_tag):
                matches |= character_ids
        if len(matches) == 1:
            character_id = next(iter(matches))
            associations.setdefault(definition_id, []).append(
                AssociateDefinitionInput(
                    character_id=character_id,
                    role="lead",
                    confidence="inferred",
                    evidence={
                        "convention": f"tag {tag} extends image_tag "
                        f"{next(t for t, ids in characters_by_tag.items() if character_id in ids)}",
                    },
                )
            )
            inferred += 1
        elif len(matches) > 1:
            # Ambiguous convention: two characters share one say tag. The
            # user-authored decision (association_manual.json, keyed on the
            # shared image tag) resolves exactly this case as the cascade's
            # manual tier; without it the review stays open.
            if override_names is None:
                override_names = next(
                    (
                        names
                        for override_tag, names in overrides.items()
                        if override_tag == tag
                        or _convention_match(tag, override_tag)
                    ),
                    None,
                )
            resolved: list[AssociateDefinitionInput] = []
            missing: list[str] = []
            if override_names:
                for display_name in override_names:
                    character_id = characters_by_name.get(
                        normalize_alias(display_name)
                    )
                    if character_id is None:
                        missing.append(display_name)
                        continue
                    resolved.append(
                        AssociateDefinitionInput(
                            character_id=character_id,
                            role="lead",
                            confidence="manual",
                            evidence={
                                "override": "association_manual.json",
                                "tag": tag,
                            },
                        )
                    )
            if resolved:
                associations.setdefault(definition_id, []).extend(resolved)
                manual_links += len(resolved)
                conn.execute(
                    """
                    UPDATE association_reviews
                    SET status = 'resolved', resolution_json = ?
                    WHERE run_id = ? AND subject_type = 'definition'
                      AND subject_id = ? AND status = 'open'
                    """,
                    (
                        canonical_override_evidence(
                            info["name"], override_names or [], missing
                        ),
                        run_id,
                        definition_id,
                    ),
                )
            if not resolved:
                evidence: dict[str, Any] = {"tag": tag, "name": info["name"]}
                if override_names is not None:
                    evidence["override"] = {
                        "names": override_names,
                        "unresolved": missing,
                    }
                _review(
                    conn,
                    run_id,
                    subject_type="definition",
                    subject_id=definition_id,
                    reason="ambiguous-character-convention",
                    candidates=sorted(matches),
                    evidence=evidence,
                )
                convention_reviews += 1

    # Name-tier inference: sprite names composed from a character's display
    # name (lauraIdle1 -> Laura, deniseIdle -> Nurse Denise) that the tag
    # convention cannot reach. A name containing TWO characters' names
    # (janePaigeIdle1) is an honest review, never a guess.
    characters_last_word: dict[str, str] = {}
    for normalized_name, character_id in characters_by_name.items():
        last_word = normalized_name.split()[-1] if normalized_name else ""
        if last_word:
            characters_last_word[character_id] = last_word
    for definition_id, info in sorted(definitions.items()):
        if any(
            item.role == "lead"
            for item in associations.get(definition_id, [])
        ):
            # Verified own-sprite speech and the tag convention outrank the
            # name heuristic.
            continue
        segments = _camel_segments(info["name"])
        name_matches: set[str] = {
            character_id
            for character_id, last_word in characters_last_word.items()
            if last_word in segments
        }
        if len(name_matches) == 1:
            character_id = next(iter(name_matches))
            associations.setdefault(definition_id, []).append(
                AssociateDefinitionInput(
                    character_id=character_id,
                    role="lead",
                    confidence="inferred",
                    evidence={
                        "convention": f"name {info['name']!r} contains the "
                        "character's display name",
                    },
                )
            )
            name_inferred += 1
        elif len(name_matches) > 1:
            _review(
                conn,
                run_id,
                subject_type="definition",
                subject_id=definition_id,
                reason="ambiguous-character-name",
                candidates=sorted(name_matches),
                evidence={"name": info["name"]},
            )
            name_reviews += 1

    for definition_id, items in sorted(associations.items()):
        associate_definition_characters(conn, run_id, definition_id, items)

    verified = sum(
        1
        for items in associations.values()
        for item in items
        if item.confidence == "verified"
    )
    grounded = sum(
        1
        for items in associations.values()
        for item in items
        if item.confidence == "execution-grounded"
    )
    return DerivationStats(
        say_sites=say_sites,
        speakers_unresolved=speakers_unresolved,
        speakers_resolved_by_tag=speakers_resolved_by_tag,
        definitions_associated=len(associations),
        verified_links=verified,
        grounded_links=grounded,
        inferred_links=inferred,
        convention_reviews=convention_reviews,
        name_inferred_links=name_inferred,
        name_reviews=name_reviews,
        manual_links=manual_links,
    )
