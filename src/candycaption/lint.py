"""Checks a caption has to pass before it is written, done in code with no model.

A model can be told not to guess left from right, not to hedge and not to run long, and it will still do
all three some of the time. These checks read the finished caption sentence by sentence and say what is
wrong with it. The pipeline gives the model one chance to rewrite, and then takes out what still fails.

Nothing here knows what a caption is about. Each check is a pattern a reader could apply by eye.
"""

from __future__ import annotations

import re
from typing import Any

from .autopilot import sentences

BODY = ("eye|eyes|eyebrow|ear|hand|arm|leg|foot|shoulder|hip|cheek|wrist|knee|thigh|elbow|temple|palm|fist|"
        "forearm|ankle")
OWNER = r"(?:her|his|their|its|the (?:girl|boy|woman|man|character|figure|person)'s)"

# "her left hand" can be put right without a model: the first one becomes "one hand", the next "her other hand".
_SIDE_FIX = re.compile(rf"\b(her|his|their|its) (left|right) ({BODY})\b", re.I)
_SIDE = re.compile(rf"\b{OWNER} (?:own )?(?:left|right)\b|\b(?:left|right) (?:{BODY})\b|\bto {OWNER} (?:left|right)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:no|not|without|never|none|neither|nor|lacks?|lacking|absent|missing|isn't|aren't|doesn't|"
                       r"don't|cannot|can't|nothing|nobody)\b", re.I)
_EMPTY_BUBBLE = re.compile(r"\bbubbles?\b", re.I)
# "Leaves appear at the left edge" states a fact; "she appears to be waving" does not. Only the second is a hedge.
_HEDGE = re.compile(r"\b(?:as if|as though|appears? to|appearing to|appears? as|apparently|seems?|seemingly|possibly|perhaps|"
                    r"probably|maybe|might|may be|could be|likely|suggests?|suggesting|resembles?|resembling|presumably|"
                    r"looks? like|what looks like|kind of|sort of|or)\b", re.I)
_QUARTER = re.compile(r"\bquadrants?\b|\((?:top|bottom|upper|lower)[ -](?:left|right)\)", re.I)
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')

REASONS = {
    "side": "uses left or right for a body part",
    "negative": "says what is not there",
    "hedge": "hedges or offers two readings",
    "quarter": "carries a position label",
    "avoid": "uses a word this dataset leaves out",
    "color": "names a color in a black and white image",
}


def unquoted(text: str) -> str:
    """The text with anything in quotation marks blanked out, so visible text is never judged."""
    return _QUOTED.sub(lambda match: " " * len(match.group(0)), text)


def fix_sides(text: str) -> str:
    """Replace a body part's left or right with wording that cannot be wrong: "her left hand" becomes "one hand",
    and the next hand named becomes "her other hand". Text in quotation marks is left alone."""
    plain = unquoted(text)
    seen: dict[tuple[str, str], int] = {}
    out, last = [], 0
    for match in _SIDE_FIX.finditer(plain):
        owner, noun = match.group(1), match.group(3)
        key = (owner.lower(), noun.lower())
        seen[key] = seen.get(key, 0) + 1
        new = f"one {noun}" if seen[key] == 1 else f"{owner.lower()} other {noun}"
        if match.group(0)[0].isupper():
            new = new[0].upper() + new[1:]
        out.append(text[last:match.start()] + new)
        last = match.end()
    return "".join(out) + text[last:]


def problems(sentence: str, *, avoid: list[str] | None = None, colors: list[str] | None = None) -> list[str]:
    """What is wrong with one sentence, as keys of REASONS. An empty list means it passes."""
    plain = unquoted(sentence)
    found = []
    if _SIDE.search(plain):
        found.append("side")
    if _NEGATIVE.search(plain) and not _EMPTY_BUBBLE.search(plain):
        found.append("negative")           # "an empty speech bubble with no text" is the one thing allowed
    if _HEDGE.search(plain):
        found.append("hedge")
    if _QUARTER.search(plain):
        found.append("quarter")
    if any(re.search(r"(?<!\w)" + re.escape(phrase.strip()) + r"(?!\w)", plain, re.I) for phrase in avoid or [] if phrase.strip()):
        found.append("avoid")
    if colors and any(re.search(r"\b" + re.escape(color) + r"\b", plain, re.I) for color in colors):
        found.append("color")
    return found


def avoided(sentence: str, avoid: list[str] | None) -> list[str]:
    """The leave-out words a sentence uses, so the model can be told which ones."""
    plain = unquoted(sentence)
    return [phrase.strip() for phrase in avoid or []
            if phrase.strip() and re.search(r"(?<!\w)" + re.escape(phrase.strip()) + r"(?!\w)", plain, re.I)]


FIXES = {
    "side": "Never use left or right for a body part. Write \"one hand\", \"the other hand\", or the side of the image.",
    "negative": "Never say what is absent or not visible. Say only what is there.",
    "hedge": "State it as a plain fact with no \"appears to\", \"as if\" or \"or\". Where two readings are offered, "
             "keep the plainer one or use a word that covers both.",
    "quarter": "Leave out position labels such as \"quadrant\" or \"(top left)\".",
    "avoid": "Leave these words out and keep the rest",
    "color": "This image is black and white. Name no colors other than black, white and gray.",
}


def same_content(old: str, new: str) -> bool:
    """Whether a rewritten sentence still says what the old one said: most of its words are kept and it is
    not much longer. A model asked to fix one thing sometimes writes something else entirely."""
    was = set(re.findall(r"[a-z0-9]+", old.lower()))
    now = set(re.findall(r"[a-z0-9]+", new.lower()))
    if _HOLLOW.search(unquoted(new)):
        return False                 # "A is at the lower right": the word went and left a hole where the thing was
    return bool(now) and len(was & now) * 2 >= len(was) and words(new) <= words(old) * 1.3 + 3


# What is left when a model takes a noun out and keeps the rest: an article with nothing after it.
_HOLLOW = re.compile(r"\b(?:a|an|the)\s+(?:is|are|was|were|sits|sit|appears?|stands?|hangs?|lies|rests?|and|or|with|of|in|on|at)\b"
                     r"|\b(?:a|an|the)\s*[.,;]", re.I)


FIXES = {
    "side": "Never use left or right for a body part. Write \"one hand\", \"the other hand\", or the side of the image.",
    "negative": "Never say what is absent or not visible. Say only what is there.",
    "hedge": "State it as a plain fact with no \"appears to\", \"as if\" or \"or\". Where two readings are offered, "
             "keep the plainer one or use a word that covers both.",
    "quarter": "Leave out position labels such as \"quadrant\" or \"(top left)\".",
    "avoid": "Leave these words out and keep the rest",
    "color": "This image is black and white. Name no colors other than black, white and gray.",
}


def same_content(old: str, new: str) -> bool:
    """Whether a rewritten sentence still says what the old one said: most of its words are kept and it is
    not much longer. A model asked to fix one thing sometimes writes something else entirely."""
    was = set(re.findall(r"[a-z0-9]+", old.lower()))
    now = set(re.findall(r"[a-z0-9]+", new.lower()))
    if _HOLLOW.search(unquoted(new)):
        return False                 # "A is at the lower right": the word went and left a hole where the thing was
    return bool(now) and len(was & now) * 2 >= len(was) and words(new) <= words(old) * 1.3 + 3


# What is left when a model takes a noun out and keeps the rest: an article with nothing after it.
_HOLLOW = re.compile(r"\b(?:a|an|the)\s+(?:is|are|was|were|sits|sit|appears?|stands?|hangs?|lies|rests?|and|or|with|of|in|on|at)\b"
                     r"|\b(?:a|an|the)\s*[.,;]", re.I)


def leads(sentence: str, avoid: list[str] | None) -> bool:
    """Whether a leave-out word is what the sentence is about: it comes in the first few words ("A signature is
    in the corner"). Such a sentence has nothing left once the word is gone, so it is taken out, not mended."""
    start = " ".join(unquoted(sentence).split()[:4])
    return bool(avoided(start, avoid))


def words(text: str) -> int:
    return len(text.split())


def review(caption: str, *, max_words: int, avoid: list[str] | None = None, colors: list[str] | None = None) -> dict[str, Any]:
    """Every sentence that fails a check, and whether the caption runs long."""
    failing = []
    for number, sentence in enumerate(sentences(caption)):
        found = problems(sentence, avoid=avoid, colors=colors)
        if found:
            failing.append({"number": number, "sentence": sentence, "why": found, "avoided": avoided(sentence, avoid)})
    return {"failing": failing, "words": words(caption), "over": max(0, words(caption) - int(max_words))}


def complaints(report: dict[str, Any], max_words: int) -> list[str]:
    """What to tell the model about its last attempt, in plain words."""
    lines = []
    if report["over"]:
        lines.append(f"It was {report['words']} words long. The limit is {max_words}. Keep every fact and use fewer words.")
    for key in REASONS:
        hits = [f["sentence"] for f in report["failing"] if key in f["why"]]
        if not hits:
            continue
        fix = FIXES[key]
        if key == "avoid":
            named = list(dict.fromkeys(w for f in report["failing"] if key in f["why"] for w in f.get("avoided") or []))
            fix = f"{fix}: {', '.join(named)}." if named else fix + "."
        lines.append(f"This {REASONS[key]}: \"{hits[0]}\" {fix}")
    return lines


def enforce(caption: str, *, max_words: int, avoid: list[str] | None = None, colors: list[str] | None = None) -> tuple[str, dict[str, Any]]:
    """Take out what still fails after the model's rewrite. Returns (caption, what was done).

    A failing sentence is dropped whole; words are never cut out of the middle of one. The first sentence
    is the exception: it carries the subject the rest refers to, so it stays and the caption is flagged
    for a person instead. A caption that is still too long loses whole sentences from the end, keeping
    any that hold quoted text.
    """
    parts = sentences(caption)
    kept, dropped, flagged = [], [], []
    for number, sentence in enumerate(parts):
        found = problems(sentence, avoid=avoid, colors=colors)
        if not found:
            kept.append(sentence)
        elif number == 0:
            kept.append(sentence)
            flagged.append(f"The first sentence {REASONS[found[0]]}.")
        else:
            dropped.append(f"{sentence} ({REASONS[found[0]]})")
    trimmed = 0
    while words(" ".join(kept)) > max_words and len(kept) > 1:
        # From the end, the first sentence that holds no quoted text. The opening sentence always stays.
        victim = next((n for n in range(len(kept) - 1, 0, -1) if not _QUOTED.search(kept[n])), None)
        if victim is None:
            break
        kept.pop(victim)
        trimmed += 1
    return " ".join(kept), {"dropped": dropped, "trimmed": trimmed, "flagged": flagged}


def is_gray(image: dict[str, Any]) -> bool:
    """Whether the app measured this image as black and white. False when it was never measured."""
    stats = ((image.get("health") or {}).get("stats")) or {}
    try:
        return float(stats["saturation"]) < 16 and float(stats["colorfulness"]) < 8
    except (KeyError, TypeError, ValueError):
        return False


def color_words(wordlists: dict[str, Any]) -> list[str]:
    """Color names from the editable word lists, without the ones a black and white image really has."""
    plain = {"black", "white", "gray", "grey", "silver"}
    return sorted({word.lower() for group in (wordlists.get("categories") or {}).get("colors") or [] for word in group
                   if word.lower() not in plain and not word.isdigit()})
