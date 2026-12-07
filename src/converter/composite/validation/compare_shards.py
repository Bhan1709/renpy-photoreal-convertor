"""Semantic shard comparison: what changed between two runs, precisely.

Performance or correctness changes must be judged against the canonical
state space, not file counts: this tool diffs two report directories
(each containing ``shards/introspect.ndjson``, ``composites.json`` and
``unresolved_review.json``) and classifies every difference:

- state additions / removals per composite, by ORDERED component stack
  (stacking order is visually significant — sorted fingerprints would
  hide reorderings),
- unresolved-state changes (with dims and reasons),
- usage changes (every show/scene/say site),
- review-file deltas (art gaps, missing components, part_of skips,
  screen errors).

Exit code is 0 unless ``--fail-on-removal`` is set and any RENDERABLE
state disappeared — a removal during a pure optimization is the red
flag; correctness fixes may legitimately add states (or remove
fabricated ones, which the report names explicitly).

Run:  uv run python -m converter.composite.validation.compare_shards \
        --old <old-reports-dir> --new <new-reports-dir> [--fail-on-removal]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from converter.composite.merge import load_shard

_STATE_FIELDS = (
    "source",
    "kind",
    "x",
    "y",
    "zorder",
    "flip_x",
    "flip_y",
    "alpha",
    "zoom",
    "zoom_y",
    "crop",
    "xanchor",
    "yanchor",
    "condition",
    "group",
    "attribute",
)


def _comp_sig(c: dict) -> tuple:
    return tuple(
        (str(c.get(f)) if c.get(f) is not None else None) for f in _STATE_FIELDS
    )


def _state_sig(st: dict) -> tuple:
    """Canonical ordered signature of one worker state."""
    comps = tuple(
        _comp_sig(c) for c in (st.get("components") or []) if isinstance(c, dict)
    )
    return (
        tuple(str(a) for a in (st.get("attrs") or [])),
        str(st.get("state_tag") or ""),
        bool(st.get("renderable", True)),
        str(st.get("coverage") or ""),
        comps,
    )


def _unresolved_sig(st: dict) -> tuple:
    return (
        tuple(str(a) for a in (st.get("attrs") or [])),
        str(st.get("state_tag") or ""),
        tuple(str(d) for d in (st.get("assumed_dims") or [])),
    )


def _load(reports: Path) -> dict:
    shard = load_shard(reports / "shards" / "introspect.ndjson")
    states: dict[str, set] = defaultdict(set)
    unresolved: dict[str, set] = defaultdict(set)
    for idef in shard.image_defs:
        name = str(idef.get("name"))
        for st in idef.get("states") or []:
            if st.get("renderable") is False:
                unresolved[name].add(_unresolved_sig(st))
            else:
                states[name].add(_state_sig(st))
    usages = {
        (
            str(u.get("statement")),
            str(u.get("tag") or u.get("name")),
            str(u.get("source_file")),
            int(u.get("line", 0) or 0),
        )
        for u in shard.usages
    }
    manifest = {}
    mpath = reports / "composites.json"
    if mpath.exists():
        d = json.loads(mpath.read_text(encoding="utf-8"))
        recs = d.get("composites") if isinstance(d, dict) and "composites" in d else d
        if isinstance(recs, dict):
            recs = list(recs.values())
        for r in recs or []:
            manifest[str(r.get("name"))] = {
                str(st.get("suffix")): str(st.get("status"))
                for st in (r.get("states") or [])
            }
    review = {}
    rpath = reports / "unresolved_review.json"
    if rpath.exists():
        review = json.loads(rpath.read_text(encoding="utf-8"))
    return {
        "states": states,
        "unresolved": unresolved,
        "usages": usages,
        "manifest": manifest,
        "review": review,
        "meta": shard.meta,
    }


def _review_section(review: dict, key: str) -> set:
    sec = review.get(key) or []
    out = set()
    for item in sec:
        if isinstance(item, dict):
            out.add(json.dumps(item, sort_keys=True, default=str))
        else:
            out.add(str(item))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True, type=Path)
    ap.add_argument("--new", required=True, type=Path)
    ap.add_argument(
        "--fail-on-removal",
        action="store_true",
        help="Exit 1 when any renderable state disappeared.",
    )
    args = ap.parse_args()

    old = _load(args.old)
    new = _load(args.new)

    all_names = sorted(set(old["states"]) | set(new["states"]))
    total_added = total_removed = 0
    removed_composites: list[str] = []
    print(f"{'composite':<28} {'+states':>8} {'-states':>8} {'+unres':>7} {'-unres':>7}")
    for name in all_names:
        o, n = old["states"].get(name, set()), new["states"].get(name, set())
        added, removed = n - o, o - n
        ou, nu = (
            old["unresolved"].get(name, set()),
            new["unresolved"].get(name, set()),
        )
        u_add, u_rem = nu - ou, ou - nu
        if not (added or removed or u_add or u_rem):
            continue
        total_added += len(added)
        total_removed += len(removed)
        if removed:
            removed_composites.append(name)
        print(
            f"{name:<28} {len(added):>8} {len(removed):>8}"
            f" {len(u_add):>7} {len(u_rem):>7}"
        )
    print(
        f"\nstates: +{total_added} / -{total_removed}"
        f" | composites with removals: {len(removed_composites)}"
    )
    if removed_composites:
        print("  removals in:", ", ".join(removed_composites[:12]))

    u_add = new["usages"] - old["usages"]
    u_rem = old["usages"] - new["usages"]
    print(f"usages: +{len(u_add)} / -{len(u_rem)}")

    old_man, new_man = old["manifest"], new["manifest"]
    fabricated_removed = []
    for name in removed_composites:
        for suffix, status in (old_man.get(name) or {}).items():
            if status == "rendered" and (new_man.get(name) or {}).get(suffix) != "rendered":
                fabricated_removed.append(f"{name}{suffix}")
    if fabricated_removed:
        print(
            "  rendered states removed (expected for fabricated "
            "registry-default renders): "
            + ", ".join(fabricated_removed[:12])
        )

    for key in (
        "art_gaps",
        "missing_component_states",
        "part_of_skipped",
        "skipped_no_visible_layers",
        "screen_errors",
    ):
        o, n = _review_section(old["review"], key), _review_section(new["review"], key)
        if o != n:
            print(f"review.{key}: +{len(n - o)} / -{len(o - n)}")

    om, nm = old["meta"] or {}, new["meta"] or {}
    for k in ("partial", "walk_steps", "walk_carried_seeds"):
        if om.get(k) != nm.get(k):
            print(f"meta.{k}: {om.get(k)} -> {nm.get(k)}")

    if args.fail_on_removal and total_removed:
        print("\nFAIL: renderable states were removed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
