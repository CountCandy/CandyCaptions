"""The tagger's threshold lists, build piece 7 (design doc 4, section 9, "Tests without captions").

The tagger already records how sure it was of every tag it gave any real weight (5% and up), whether or not the
tag made it into the tag file. So the lists at other thresholds come from that one run, with no tagging again:
general tags at 35, 45, 55, 65 and 75%, and character tags at 50, 60, 70 and 80%. Each tag shows the level it
drops out at. Nothing is scored, and no tag file changes: you, or your scoring model, judge which tags were true.

The dataset's never list and ticked Leave-Out Jars are applied, as the tagger applies them, so a tag that would
never be written is not listed. The trigger word is not the tagger's, so it is never here.
"""

from __future__ import annotations

import fnmatch
import time
from typing import Any

from .dataset import Project
from .store import natural_key
from .tagger import CHARACTER, GENERAL, categories, tag_rules
from .tagcheck import same

GENERAL_LEVELS = (0.35, 0.45, 0.55, 0.65, 0.75)
CHARACTER_LEVELS = (0.50, 0.60, 0.70, 0.80)
# The tagger records tags from 5% up. A record whose lowest tag is above this was written before that, with only
# the tags that made it into the file, so the lower levels are not known for it.
FULL_BELOW = 0.30


def _level(score: float, levels: tuple[float, ...]) -> float | None:
    """The first level the tag drops out at, or None when it stays at every level."""
    return next((level for level in levels if score < level), None)


def image_lists(image: dict[str, Any], kinds: dict[str, int] | None, never: list[str]) -> dict[str, Any]:
    """One image's tags with their confidence, sorted from surest down, each with the level it drops out at.
    Tags below the lowest level are left out."""
    scores = (image.get("tagging") or {}).get("scores") or {}
    patterns = [same(p) for p in never if not p.startswith("<")]
    general, character = [], []
    for tag, score in scores.items():
        key = same(tag)
        if any(fnmatch.fnmatchcase(key, p) for p in patterns):
            continue
        kind = (kinds or {}).get(key, GENERAL)
        if kind == CHARACTER and score >= CHARACTER_LEVELS[0]:
            character.append({"tag": tag, "score": round(float(score), 3), "drops_at": _level(score, CHARACTER_LEVELS)})
        elif kind == GENERAL and score >= GENERAL_LEVELS[0]:
            general.append({"tag": tag, "score": round(float(score), 3), "drops_at": _level(score, GENERAL_LEVELS)})
    general.sort(key=lambda t: (-t["score"], same(t["tag"])))
    character.sort(key=lambda t: (-t["score"], same(t["tag"])))
    return {"id": image["id"], "rel": image["rel"], "recorded": bool(scores),
            "partial": bool(scores) and min(scores.values()) > FULL_BELOW,
            "general": general, "character": character,
            "general_counts": [sum(1 for t in general if t["score"] >= level) for level in GENERAL_LEVELS],
            "character_counts": [sum(1 for t in character if t["score"] >= level) for level in CHARACTER_LEVELS]}


def view(project: Project, app_settings: dict[str, Any], which: str = "all") -> dict[str, Any]:
    """Every image's lists, the totals at each level, and what could not be worked out."""
    kinds = categories(app_settings)
    never = tag_rules(project.store.settings())[1]
    images = [i for i in project.store.images() if not (i.get("health") or {}).get("unreadable")]
    if which == "pins":
        pinned = set(project.store.testset())
        images = [i for i in images if i["id"] in pinned]
    images.sort(key=lambda image: natural_key(image["rel"]))
    rows = [image_lists(image, kinds, never) for image in images]
    done = [r for r in rows if r["recorded"]]
    return {"general_levels": list(GENERAL_LEVELS), "character_levels": list(CHARACTER_LEVELS),
            "known_kinds": kinds is not None, "images": rows, "which": which,
            "missing": [r["rel"] for r in rows if not r["recorded"]],
            "partial": [r["rel"] for r in done if r["partial"]],
            "now": {"general": float(app_settings.get("tagger_general", 0.35)), "character": float(app_settings.get("tagger_character", 0.85))},
            "general_totals": [sum(r["general_counts"][n] for r in done) for n in range(len(GENERAL_LEVELS))],
            "character_totals": [sum(r["character_counts"][n] for r in done) for n in range(len(CHARACTER_LEVELS))]}


def _pct(level: float) -> str:
    return f"{round(level * 100)}%"


def export_markdown(data: dict[str, Any], label: str) -> str:
    g, c = data["general_levels"], data["character_levels"]
    lines = [f"# CandyCaption tagger threshold lists: {label}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M')}",
             f"- Images: {len(data['images'])} ({'pinned in the Sampler Box' if data['which'] == 'pins' else 'every image'})",
             f"- Thresholds in use now: general {_pct(data['now']['general'])}, character {_pct(data['now']['character'])}",
             "- Every list comes from the tagger's one recorded run: how sure it was of each tag. No image was tagged again "
             "and no tag file changed. The dataset's never list and ticked Leave-Out Jars are applied. Nothing was scored.",
             *(["- The tagger's tag list was not on disk, so character tags could not be told apart and every tag is listed as general."]
               if not data["known_kinds"] else []),
             *([f"- No confidence recorded (tag them, or use \"Only record how sure the tagger is\" in Label Maker): {', '.join(data['missing'])}"]
               if data["missing"] else []),
             *([f"- Recorded with only the tags that were written, so the lower levels are incomplete: {', '.join(data['partial'])}"]
               if data["partial"] else []), "",
             "## Totals", "",
             "| General | " + " | ".join(_pct(level) for level in g) + " |",
             "|---|" + "---:|" * len(g),
             "| Tags | " + " | ".join(str(n) for n in data["general_totals"]) + " |", "",
             "| Character | " + " | ".join(_pct(level) for level in c) + " |",
             "|---|" + "---:|" * len(c),
             "| Tags | " + " | ".join(str(n) for n in data["character_totals"]) + " |", "",
             "## The images", ""]
    for row in data["images"]:
        lines += [f"### {row['rel']}", ""]
        if not row["recorded"]:
            lines += ["(no confidence recorded)", ""]
            continue
        for name, key, levels in (("General", "general", g), ("Character", "character", c)):
            tags = row[key]
            if not tags:
                lines += [f"- {name}: none at {_pct(levels[0])} or above"]
                continue
            lines += [f"- {name} at {_pct(levels[0])}: {', '.join(t['tag'] for t in tags)}"]
            for level in levels[1:]:
                gone = [f"{t['tag']} ({round(t['score'] * 100)}%)" for t in tags if t["drops_at"] == level]
                if gone:
                    lines += [f"  - drop out at {_pct(level)}: {', '.join(gone)}"]
        lines += [""]
    return "\n".join(lines).rstrip() + "\n"
