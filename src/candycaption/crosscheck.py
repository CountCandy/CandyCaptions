"""Bad Apples, method A: the finished caption checked against the image's tags, in code. No model is asked.

A caption that disagrees with its tags is not always the wrong one: the tag can be the mistake. So a flag here says
"these two disagree, look at the image", never "the caption is wrong". Like every code check it only flags.

High flags (each has few false alarms):
- gaze: the tags say "looking at viewer" and the caption has the subject looking away, or the other way round;
- framing: a framing tag (portrait, upper body, cowboy shot, full body) against where the caption says the body is cut;
- eye color and hair color: the tag's color against the color the caption gives the same feature.
Gaze, eye color and hair color are judged on single-character images only: with two characters, code cannot tell
whose eyes a sentence is about.

Low flags (more false alarms, so they are shown apart and never make a caption "flagged" alone):
- clothing color: a tag such as "purple shirt" against "dark blue t-shirt";
- left out: two or more concrete things all three taggers agreed on that the caption never names;
- short: a caption well under the usual length of the captions checked beside it.

When the image has a fact sheet (a two-step recipe), each high flag also says whether the fact sheet made the same
statement as the caption: that is step 2 copying step 1 where the tags said otherwise.
"""

from __future__ import annotations

import re
import statistics
from typing import Any

from .checks import sentences, unquoted

# A color word, and the color families a tag may name for it. Most words stand for one family; a few sit between two.
WORDS: dict[str, set[str]] = {
    "red": {"red"}, "crimson": {"red"}, "scarlet": {"red"}, "maroon": {"red"}, "burgundy": {"red"},
    "pink": {"pink"}, "magenta": {"pink", "purple"}, "rose": {"pink"},
    "orange": {"orange"}, "amber": {"orange", "yellow", "brown"},
    "yellow": {"yellow"}, "golden": {"yellow", "blonde"}, "gold": {"yellow", "blonde"},
    "blonde": {"blonde", "yellow"}, "blond": {"blonde", "yellow"},
    "green": {"green"}, "emerald": {"green"}, "lime": {"green"}, "olive": {"green"},
    "aqua": {"aqua"}, "teal": {"aqua", "blue", "green"}, "turquoise": {"aqua", "blue", "green"}, "cyan": {"aqua", "blue"},
    "blue": {"blue"}, "navy": {"blue"}, "azure": {"blue"}, "indigo": {"blue", "purple"},
    "purple": {"purple"}, "violet": {"purple"}, "lavender": {"purple", "pink"}, "lilac": {"purple", "pink"},
    "brown": {"brown"}, "hazel": {"brown", "green"}, "tan": {"brown"}, "chestnut": {"brown"}, "auburn": {"brown", "red", "orange"},
    "black": {"black"}, "white": {"white"}, "grey": {"grey"}, "gray": {"grey"}, "silver": {"grey", "white"},
}
# Families close enough that a tag in one and a caption in the other is not a disagreement worth a look.
NEAR = {frozenset(pair) for pair in (("aqua", "blue"), ("aqua", "green"), ("grey", "white"), ("yellow", "blonde"), ("purple", "pink"))}
_COLOR = "|".join(sorted(WORDS, key=len, reverse=True))
_COLORS = rf"(?:{_COLOR})(?:(?:[- ]and[- ]|, | and |/|-)(?:{_COLOR}))*"

# Tags that mean a feature has more than one color, so one color against another proves nothing.
MIXED = {"eyes": ("heterochromia", "multicolored eyes", "two-tone eyes", "gradient eyes"),
         "hair": ("multicolored hair", "two-tone hair", "gradient hair", "streaked hair", "colored inner hair", "split-color hair",
                  "colored tips", "rainbow hair")}

# Clothing a color tag can be about, and the words a caption may use for it.
CLOTHES: dict[str, tuple[str, ...]] = {
    "shirt": ("shirt", "t-shirt", "tee"), "t-shirt": ("t-shirt", "shirt", "tee"), "dress": ("dress", "gown"), "skirt": ("skirt",),
    "jacket": ("jacket",), "coat": ("coat",), "sweater": ("sweater", "jumper", "pullover"), "hoodie": ("hoodie",),
    "cardigan": ("cardigan",), "vest": ("vest",), "bow": ("bow",), "bowtie": ("bowtie", "bow tie"), "ribbon": ("ribbon",),
    "hat": ("hat",), "beret": ("beret",), "scarf": ("scarf",), "gloves": ("glove",), "shorts": ("shorts",),
    "pants": ("pants", "trousers"), "socks": ("sock",), "thighhighs": ("thighhigh", "thigh-high", "thigh high", "stocking"),
    "pantyhose": ("pantyhose", "tights"), "shoes": ("shoe",), "boots": ("boot",), "bikini": ("bikini",),
    "swimsuit": ("swimsuit",), "kimono": ("kimono",), "necktie": ("necktie", "tie"), "choker": ("choker",),
    "cape": ("cape",), "apron": ("apron",), "hairband": ("hairband", "headband"), "leotard": ("leotard",),
    "neckerchief": ("neckerchief",), "sailor collar": ("sailor collar",), "sleeves": ("sleeve",), "bodysuit": ("bodysuit",),
}
# Things a caption should name when all three taggers saw them, and the words that count as naming them.
THINGS: dict[str, tuple[str, ...]] = {
    **CLOTHES,
    "bag": ("bag", "backpack", "purse", "handbag", "satchel", "tote", "pouch"), "backpack": ("backpack", "bag", "rucksack"),
    "plant": ("plant", "leaf", "leaves", "fern", "vine", "foliage", "ivy", "bush", "shrub"),
    "flower": ("flower", "blossom", "rose", "petal", "bloom", "bouquet", "lily", "tulip", "daisy"),
    "glasses": ("glasses", "eyeglasses", "spectacles"), "sunglasses": ("sunglasses", "shades"),
    "cup": ("cup", "mug", "teacup", "glass"), "book": ("book",), "umbrella": ("umbrella", "parasol"),
    "sword": ("sword", "katana", "blade"), "phone": ("phone", "smartphone", "cellphone"), "chair": ("chair", "stool", "seat"),
    "table": ("table", "desk"), "window": ("window",), "bed": ("bed",), "tree": ("tree",), "tail": ("tail",),
    "wings": ("wing",), "horns": ("horn",), "halo": ("halo",), "necklace": ("necklace", "pendant"),
    "earrings": ("earring",), "bracelet": ("bracelet", "bangle"), "mask": ("mask",), "headphones": ("headphones", "headset"),
    "bottle": ("bottle",), "guitar": ("guitar",), "gun": ("gun", "pistol", "rifle", "handgun"), "cat": ("cat", "kitten"),
    "dog": ("dog", "puppy"), "bird": ("bird",), "hair ornament": ("hair ornament", "hairpin", "hair clip", "hairclip", "barrette", "ornament", "clip"),
    "animal ears": ("ears",), "belt": ("belt",),
    "pillow": ("pillow", "cushion"), "couch": ("couch", "sofa"), "cake": ("cake",), "balloon": ("balloon",),
    # For "left out" only: a caption that says "stockings" has named the pantyhose, and a "bow" the ribbon. The
    # color check above keeps them apart, since a red ribbon and a black bow can be two things.
    "pantyhose": ("pantyhose", "tights", "hosiery", "stocking", "thigh-high", "thigh high", "thighhigh"),
    "thighhighs": ("thighhigh", "thigh-high", "thigh high", "stocking", "pantyhose", "tights"),
    "skirt": ("skirt", "miniskirt"), "shirt": ("shirt", "t-shirt", "tee", "top", "blouse"), "collar": ("collar", "choker"),
    "ribbon": ("ribbon", "bow"), "hair ribbon": ("ribbon", "bow"), "bow": ("bow", "ribbon"), "hair bow": ("bow", "ribbon"),
    "microphone": ("microphone", "mic"), "camera": ("camera",), "bicycle": ("bicycle", "bike"), "lantern": ("lantern",),
    "fan": ("fan",), "staff": ("staff",), "shield": ("shield",), "crown": ("crown", "tiara"), "tiara": ("tiara", "crown"),
}

# Where a body can be cut off, from the top down, and what each framing tag allows.
LADDER = {"face": 0, "head": 0, "chin": 0, "neck": 1, "shoulder": 1, "collarbone": 2, "chest": 2, "bust": 2, "breast": 2,
          "waist": 3, "midriff": 3, "stomach": 3, "navel": 3, "hip": 4, "thigh": 5, "knee": 6, "calf": 7, "calves": 7, "shin": 7,
          "ankle": 8, "foot": 8, "feet": 8, "toe": 8}
_PART = "|".join(sorted(LADDER, key=len, reverse=True))
FRAMING = {"close-up": (0, 1), "portrait": (0, 2), "upper body": (2, 4), "cowboy shot": (4, 6), "full body": (8, 8)}
# What a caption may call the shot outright.
SHOTS = [(r"\bfull[- ]body\b|\bhead to toe\b|\bfull[- ]length\b", (8, 8)), (r"\bcowboy shot\b", (4, 6)),
         (r"\bupper[- ]body\b|\bbust[- ](?:up|shot)\b", (2, 4)), (r"\bwaist[- ]up\b", (3, 3)), (r"\bclose[- ]up\b", (0, 2))]
_CUE = re.compile(r"\b(?:crop\w*|cut(?:s|ting)? off|fram\w+|shown from|seen from|visible from|out of frame|"
                  r"edge of the (?:image|frame|picture)|from the [\w-]+ up|shows? (?:her|him|them|the \w+) from|"
                  r"from (?:the |her |his |their )?(?:head|face|top)\b[^.]{0,20}\bto)\b", re.I)
_VIEW = re.compile(r"\b(?:image|frame|framing|shot|view|picture|composition)\b", re.I)
_CUT = re.compile(rf"\b(?:at|above|below|around|near|to) (?:just |about |roughly )?(?:the |her |his |their |its )?"
                  rf"((?:upper |lower |mid[- ]?)?(?:{_PART}))(?:s|es)?\b", re.I)

_VIEWER = re.compile(r"\b(?:at|toward|towards|into) the (?:viewer|camera)\b|\beye contact\b", re.I)
_AWAY = re.compile(
    r"\b(?:look(?:s|ing)?|gaz(?:e|es|ing)|glanc(?:e|es|ing)|star(?:e|es|ing)|(?:eyes?|gaze) (?:is |are )?(?:directed|turned|cast|fixed|focused))"
    r" (?:\w+ )?(?:away|off\b|to(?:ward|wards)? (?:the |her |his |their |one )?(?:left|right|side)|down(?:ward)?s?\b|up(?:ward)?s?\b|aside|"
    r"sideways|at (?!the viewer|the camera)\w+)|\beyes (?:are |is )?(?:closed|shut)\b|\bclosed eyes\b", re.I)
AWAY_TAGS = {"looking away", "looking to the side", "looking down", "looking up", "looking afar", "looking ahead", "closed eyes",
             "facing away", "looking at another", "looking at object", "looking at phone", "looking at hand", "looking outside"}
_MANY = re.compile(r"^(?:[2-9]\+?|multiple) ?(?:girls|boys|others)$")

HIGH = {"gaze", "framing", "eye color", "hair color"}
NAMES = {"gaze": "gaze", "framing": "framing", "eye color": "eye color", "hair color": "hair color",
         "clothing color": "clothing color", "left out": "left out", "short": "short caption"}


def _norm(tag: str) -> str:
    return " ".join(tag.replace("_", " ").lower().split())


def _fits(word: str, families: set[str]) -> bool:
    mine = WORDS.get(word.lower(), set())
    return any(a == b or frozenset((a, b)) in NEAR for a in mine for b in families)


def _words(found: str) -> list[str]:
    return [w.lower() for w in re.findall(rf"\b(?:{_COLOR})\b", found, re.I)]


def solo(tags: list[str]) -> bool:
    """One character in the image, by the tags."""
    names = set(tags)
    if any(_MANY.match(t) for t in names):
        return False
    return "solo" in names or len(names & {"1girl", "1boy", "1other"}) == 1


def feature_colors(text: str, noun: str) -> list[tuple[str, list[str]]]:
    """Every color the text gives a feature ("eyes" or "hair"): [(the words as written, the color words)]."""
    stem = "eyes?" if noun == "eyes" else "hair"
    after = r"(?![- ]?(?:brows?|lash|shadow|liner|patch|ball))" if noun == "eyes" else \
        r"(?![- ]?(?:ornament|bow|ribbon|band|clip|pin|tie|flower|accessor|bun cover|net|stick))"
    skip = r"(?!(?:hair|eyes?|and|with|over|above|under|behind|covering|her|his|their|the|a|an|on|in|of)\b)"
    between = rf"(?:{skip}[\w-]+ ){{0,{1 if noun == 'eyes' else 2}}}"
    out = []
    for m in re.finditer(rf"\b({_COLORS})(?:[- ]colou?red)? {between}{stem}\b{after}", text, re.I):
        out.append((m.group(0), _words(m.group(1))))
    for m in re.finditer(rf"\b{stem}\b{after} (?:is|are|being) (?:a |both |each )?(?:[\w-]+ )?({_COLORS})\b", text, re.I):
        out.append((m.group(0), _words(m.group(1))))
    return out


_NOT = re.compile(r"(?:\bnot|n't|\bnever|\brather than|\binstead of|\baway from|\bwithout|\bneither|\bnor)\s+(?:\w+\s+){0,2}$", re.I)


def _gaze(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    """The first place the text states this gaze. One that is denied does not count: "rather than at the viewer",
    "not looking away"."""
    return next((m for m in pattern.finditer(text) if not _NOT.search(text[:m.start()])), None)


def gaze_of(text: str) -> set[str]:
    return ({"viewer"} if _gaze(_VIEWER, text) else set()) | ({"away"} if _gaze(_AWAY, text) else set())


def cut_of(text: str, gate: bool = True) -> list[tuple[str, tuple[float, float], bool]]:
    """Where the text says the body is cut off: [(the words, (highest, lowest) rung of the ladder, stated)].
    `stated` is true for a place the text names ("cuts off at mid-calf") and false for the name of a shot
    ("a full-body view"). With `gate`, a shot's name counts only in a sentence about the framing: the first two,
    or one that speaks of the image, frame or shot. A stated cut counts wherever it is written."""
    out: list[tuple[str, tuple[float, float], bool]] = []
    for number, sentence in enumerate(sentences(text)):
        plain = unquoted(sentence)
        framing = number < 2 or bool(_VIEW.search(plain))
        for pattern, span in SHOTS if framing or not gate else ():
            if (m := re.search(pattern, plain, re.I)):
                out.append((m.group(0), span, False))
        if not _CUE.search(plain):
            continue
        for m in re.finditer(rf"\bfrom the ((?:upper |lower |mid[- ]?)?(?:{_PART}))(?:s|es)? up\b", plain, re.I):
            out.append((m.group(0), _rung(m.group(1)), True))
        for m in _CUT.finditer(plain):
            if re.search(r"\bcropped (?:top|jacket|shirt|sweater|hoodie|pants|jeans|vest|tee|t-shirt)\b", plain, re.I):
                continue
            out.append((m.group(0), _rung(m.group(1)), True))
    return out


def _rung(part: str) -> tuple[float, float]:
    word = re.sub(r"^(?:upper |lower |mid[- ]?)", "", part.lower())
    level = LADDER.get(word, LADDER.get(word.rstrip("s"), 0))
    return (level - 0.5, level + 0.5)


def _sheet_line(sheet: str, label: str) -> str:
    found = re.search(rf"^{label}[^:\n]*:(.*?)(?=^\w[\w ,]*:|\Z)", sheet or "", re.M | re.S | re.I)
    return found.group(1).strip() if found else ""


def run(caption: str, tags: list[str], sheet: str = "", sure: list[str] | None = None, median: float = 0.0) -> list[dict[str, Any]]:
    """The cross-check flags for one caption: [{"source": "code", "kind", "severity", "tag", "quote", "why", "sheet"}].
    `tags` is the list the caption was written with, `sheet` the fact sheet (or ""), `sure` the tags all three
    taggers agreed on (or None when that is not known), `median` the usual word count of the captions checked."""
    text = unquoted(caption or "")
    tags = [_norm(t) for t in tags if t.strip()]
    flags: list[dict[str, Any]] = []
    subject = _sheet_line(sheet, "SUBJECT")
    one = solo(tags)

    def flag(kind: str, tag: str, quote: str, why: str, echoed: bool = False) -> None:
        flags.append({"source": "code", "kind": kind, "severity": "high" if kind in HIGH else "low", "tag": tag, "quote": quote,
                      "why": why, "sheet": "The fact sheet says the same as the caption, so step 2 may have copied step 1's reading."
                      if echoed else ""})

    # Eye color and hair color.
    for noun in ("eyes", "hair") if one else ():
        if any(t in MIXED[noun] for t in tags):
            continue
        mine = [(t, m.group(1)) for t in tags if (m := re.fullmatch(rf"(?:light |dark |pale )?({_COLOR}) {noun}", t))]
        families = set().union(*(WORDS[color] for _, color in mine)) if mine else set()
        if len(mine) != 1:
            continue
        said = feature_colors(text, noun)
        wrong = [(words, colors) for words, colors in said if colors and not any(_fits(c, families) for c in colors)]
        if wrong and len(wrong) == len(said):
            echoed = any(colors and not any(_fits(c, families) for c in colors) for _, colors in feature_colors(subject, noun))
            flag(f"{'eye' if noun == 'eyes' else 'hair'} color", mine[0][0], wrong[0][0],
                 f"The tags say \"{mine[0][0]}\"; the caption says \"{wrong[0][0]}\".", echoed)

    # Gaze.
    if one:
        tagged = ({"viewer"} if "looking at viewer" in tags else set()) | ({"away"} if any(t in AWAY_TAGS for t in tags) else set())
        said = gaze_of(text)
        if len(tagged) == 1 and len(said) == 1 and tagged != said:
            tag = "looking at viewer" if tagged == {"viewer"} else next(t for t in tags if t in AWAY_TAGS)
            found = _gaze(_AWAY if said == {"away"} else _VIEWER, text)
            flag("gaze", tag, found.group(0), f"The tags say \"{tag}\"; the caption says \"{found.group(0)}\".", gaze_of(subject) == said)

    # Framing.
    framing = [t for t in tags if t in FRAMING]
    if len(framing) == 1:
        low, high = FRAMING[framing[0]]
        # A place the caption names outweighs the name it gives the shot: "a cowboy shot that cuts off at mid-calf"
        # is flagged for the mid-calf. With no place named, every shot name has to be off.
        said = cut_of(caption or "")
        stated = [cut for cut in said if cut[2]] or said
        off = [(words, span) for words, span, _ in stated if span[1] < low or span[0] > high]
        if off and (len(off) == len(stated) or any(cut[2] for cut in said)):
            sheet_cuts = cut_of(_sheet_line(sheet, "FRAMING"), gate=False)
            echoed = bool(sheet_cuts) and any(span[1] < low or span[0] > high for _, span, _ in sheet_cuts)
            flag("framing", framing[0], off[0][0], f"The tags say \"{framing[0]}\"; the caption says \"{off[0][0]}\".", echoed)

    # Clothing color.
    wanted: dict[str, list[tuple[str, str]]] = {}
    for t in tags:
        if (m := re.fullmatch(rf"(?:light |dark |pale )?({_COLOR}) (.+)", t)) and m.group(2) in CLOTHES:
            wanted.setdefault(m.group(2), []).append((t, m.group(1)))
    for noun, mine in wanted.items():
        families = set().union(*(WORDS[color] for _, color in mine))
        names = "|".join(re.escape(w).replace(r"\ ", "[- ]") for w in CLOTHES[noun])
        said = [(m.group(0), _words(m.group(1))) for m in re.finditer(
            rf"\b({_COLORS})(?:[- ]colou?red)? (?:(?!(?:{_COLOR}|and|with|over|under|on|in|of|her|his|the|a)\b)[\w-]+ )?(?:{names})(?:s|es)?\b", text, re.I)]
        wrong = [(words, colors) for words, colors in said if not any(_fits(c, families) for c in colors)]
        if wrong and len(wrong) == len(said):
            listed = ", ".join(f"\"{t}\"" for t, _ in mine)
            flag("clothing color", mine[0][0], wrong[0][0], f"The tags say {listed}; the caption says \"{wrong[0][0]}\".")

    # Concrete things all three taggers saw that the caption never names.
    if sure:
        low_text, missing = text.lower(), []
        for t in dict.fromkeys(_norm(s) for s in sure):
            bare = re.sub(rf"^(?:(?:light|dark|pale) )?(?:{_COLOR}) ", "", t)
            key = bare if bare in THINGS else bare.split(" ")[-1] if bare.split(" ")[-1] in THINGS else ""
            if key and not any(re.search(rf"\b{re.escape(w)}", low_text) for w in THINGS[key]):
                missing.append(t)
        if len(missing) >= 2:
            flag("left out", ", ".join(missing), "", f"All three taggers saw these, and the caption names none of them: {', '.join(missing)}. "
                 "A recipe may leave some things out on purpose.")

    # A caption far shorter than the others.
    words = len((caption or "").split())
    if median and words and words < 0.6 * median:
        flag("short", "", "", f"{words} words, against a usual {round(median)} for the captions checked with it. A part may have been skipped.")
    return flags


def usual_length(captions: list[str]) -> float:
    """The median word count, or 0 when there are too few captions to say what is usual."""
    counts = [len(c.split()) for c in captions if c.strip()]
    return float(statistics.median(counts)) if len(counts) >= 5 else 0.0


def verdict(flags: list[dict[str, Any]]) -> str:
    """"flagged" (a high flag), "glance" (only low flags) or "clean"."""
    if any(f["severity"] == "high" for f in flags):
        return "flagged"
    return "glance" if flags else "clean"
