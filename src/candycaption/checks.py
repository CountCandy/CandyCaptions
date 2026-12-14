"""Step 5 of the new design: the code checks. They only flag; a caption is never changed.

Since 9 December there is a fourth, "format": a literal "\\n", more than one paragraph, a double space, a raw tag
(an underscore, as in grey_sweater_vest), a rating code, or the fact sheet's placeholder "not visible". And the banned word "signature" is let through when the
image's hint speaks of a signature, because the caption prompt allows it then.

Three checks, as design doc 4 (section 7, step 5) sets them, cut down from `lint.py` on `safer-captions`:

- banned words: the words the dataset's ticked Leave-Out Jars (leave-out presets) keep out of the descriptions;
- hedges: "appears to", "seems", "possibly", "as if", "suggesting", the words writing prompt v2 forbids, in their
  other forms too ("appear to", "seemingly", "suggests");
- a body part's own left or right: "her left hand", "the right eye".

Text inside quotation marks is never judged: it is copied from the image ("IT FUCKEN" on floof (2)).
Each flag names the sentence it is in, so the owner can find it and edit it or leave it.
"""

from __future__ import annotations

import re
from typing import Any

BODY = ("eye|ear|eyebrow|hand|arm|leg|foot|feet|shoulder|hip|cheek|wrist|knee|thigh|elbow|temple|palm|fist|"
        "forearm|ankle|wing|horn|paw")
_SIDE = re.compile(rf"\b(?:left|right) (?:{BODY})s?\b", re.I)
_HEDGE = re.compile(r"\b(?:appears? to|appearing to|seems?|seemingly|seeming|possibly|as if|as though|suggests?|suggesting)\b", re.I)
# Straight and curly quotation marks. An unclosed quote runs to the end of the text.
_QUOTED = re.compile(r'"[^"]*(?:"|$)|“[^”]*(?:”|$)')

KINDS = {
    "banned": "uses a word this dataset leaves out",
    "hedge": "hedges",
    "side": "uses a body part's own left or right",
    "format": "is not clean prose",
}
_RAW_TAG = re.compile(r"(?<![\w/\\.])[a-z0-9]+(?:_[a-z0-9()]+)+(?![\w/])", re.I)
_RATING = re.compile(r"\brating:\s?\w+", re.I)


def unquoted(text: str) -> str:
    """The text with anything in quotation marks blanked out, so visible text is never judged."""
    return _QUOTED.sub(lambda match: " " * len(match.group(0)), text)


def sentences(text: str) -> list[str]:
    """Split after . ! or ? followed by a space, keeping quoted text whole."""
    parts, start, quoted = [], 0, False
    for n, char in enumerate(text):
        ends = n + 1 == len(text) or text[n + 1].isspace()
        if char in '"“”':
            quoted = not quoted if char == '"' else char == "“"
            # A sentence that ends inside the quote: "It reads "CLOSED." Her hand ..." splits after the quote mark.
            if not quoted and n and text[n - 1] in ".!?" and ends:
                piece = text[start:n + 1].strip()
                if piece:
                    parts.append(piece)
                start = n + 1
        elif char in ".!?" and not quoted and ends:
            piece = text[start:n + 1].strip()
            if piece:
                parts.append(piece)
            start = n + 1
    rest = text[start:].strip()
    return parts + ([rest] if rest else [])


def _phrase(word: str) -> re.Pattern[str]:
    """A banned word or phrase as a pattern. A space or a hyphen in it matches either, so "paint splatter" also
    finds "paint-splatter" and "cel-shaded" also finds "cel shaded"."""
    parts = [re.escape(part) for part in re.split(r"[-\s]+", word.strip()) if part]
    return re.compile(r"(?<!\w)" + r"[-\s]+".join(parts) + r"(?!\w)", re.I)


def style_words(tag: str) -> str:
    """A style tag as a caption would write it: "toon (style)" is "toon", "photo (medium)" is "photo"."""
    return " ".join(re.sub(r"\s*\([^)]*\)\s*$", "", tag.replace("_", " ")).split())


def check(caption: str, banned: list[str] | None = None, hint: str = "", name: str = "",
          styles: list[str] | None = None) -> list[dict[str, Any]]:
    """Every sentence that trips a check: {"sentence", "number" (from 0), "kinds", "found" ({kind: what tripped it})}.
    An empty list means the caption passes. The caption itself is not touched. `hint` is the image's hint: when it
    speaks of a signature, the word "signature" is not flagged. `name` is the character's name the caption was to
    use (the trigger word): a caption without it, spelled exactly, is flagged on its first sentence. `styles` are
    the style tags the caption was told to name: each one whose words are nowhere in it is flagged the same way."""
    unstyled = [tag for tag in styles or [] if (caption or "").strip() and style_words(tag)
                and not _phrase(style_words(tag)).search(caption or "")]
    unnamed = bool(name.strip()) and bool((caption or "").strip()) and not re.search(
        r"(?<!\w)" + re.escape(name.strip()) + r"(?!\w)", caption or "", re.I)
    signed = bool(re.search(r"\bsignature\b", hint or "", re.I))
    patterns = [(word.strip(), _phrase(word)) for word in banned or []
                if word.strip() and not (signed and word.strip().lower() == "signature")]
    out = []
    paragraphs = len([part for part in re.split(r"\n\s*", (caption or "").strip()) if part.strip()]) > 1
    for number, sentence in enumerate(sentences(caption or "")):
        plain = unquoted(sentence)
        form = []
        if "\\n" in sentence:
            form.append("a literal \\n")
        if paragraphs and number == 0:
            form.append("more than one paragraph")
        if unnamed and number == 0:
            form.append(f"the name \"{name.strip()}\" is missing or misspelled")
        if unstyled and number == 0:
            form.append("a style tag is not named (" + ", ".join(unstyled) + ")")
        if re.search(r"\S {2,}\S", sentence) or (number == 0 and re.search(r"[.!?\"”] {2,}\S", caption or "")):
            form.append("a double space")
        if re.search(r"\bnot visible\b", plain, re.I):
            form.append("\"not visible\" (a fact sheet placeholder)")
        form += [f"a raw tag ({m.group(0)})" for m in _RAW_TAG.finditer(plain)]
        form += [f"a rating ({m.group(0)})" for m in _RATING.finditer(plain)]
        found = {
            "banned": [word for word, pattern in patterns if pattern.search(plain)],
            "hedge": list(dict.fromkeys(m.group(0) for m in _HEDGE.finditer(plain))),
            "side": list(dict.fromkeys(m.group(0) for m in _SIDE.finditer(plain))),
            "format": list(dict.fromkeys(form)),
        }
        found = {kind: words for kind, words in found.items() if words}
        if found:
            out.append({"sentence": sentence, "number": number, "kinds": list(found), "found": found})
    return out


NAMES = {"banned": "banned words", "hedge": "hedges", "side": "left or right", "format": "format"}


def summary(flags: list[dict[str, Any]]) -> str:
    """One plain line for a caption's flags, such as "2 sentences flagged: hedges (seems); left or right (left hand)"."""
    if not flags:
        return "No flags."
    parts = []
    for kind, name in NAMES.items():
        words = list(dict.fromkeys(w for f in flags for w in f["found"].get(kind) or []))
        if words:
            parts.append(f"{name} ({', '.join(words)})")
    count = len(flags)
    return f"{count} sentence{'s' if count != 1 else ''} flagged: " + "; ".join(parts)
