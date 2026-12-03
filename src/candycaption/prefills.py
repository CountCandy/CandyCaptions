"""Prefills, caption fields, sampling presets and the requests built from them.

Fields are data, not code: each prefill stores its own field list and the JSON
schema is built from it, so any field can be renamed, removed or added.
Nudity handling lives only in prefill text; nothing here is specific to it.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from .client import image_part, text_part
from .config import load_json, save_json

# key, name, what it holds. The form is short on purpose: every field is a question the model feels it has to
# answer, and a field with nothing real to report is where invented details come from.
BASE_FIELDS = [
    ("quality", "Quality", "finish (rough sketch or finished piece) and any defect that is plain to see, "
                           "such as a watermark, signature, heavy compression blocks or blur; say \"no visible defects\" when there are none"),
    ("style", "Style and medium", "medium (digital, pencil, paint, 3D, photo), line work, color, shading"),
    ("camera", "Framing", "how much of the subject is in view, as one of: close-up, upper body, cowboy shot (from the thighs up), "
                          "full body, wide shot; add the view only when it is obvious: from above, from below, from behind, "
                          "from the side. Use the tagger's framing tags when they are given"),
    ("subjects", "Subjects", "how many and what: one girl; two boys; a woman and a cat. A name only when the tags or "
                             "the known facts give one"),
    ("appearance", "Appearance", "hair, eyes, skin, body, ears, tail, wings"),
    ("clothing", "Clothing and accessories", "what is worn and its colors, jewelry, anything worn or carried on the body"),
    ("expression", "Expression and gaze", "facial expression, where they are looking"),
    ("action", "Action and pose", "what they are doing, pose, objects held"),
    ("setting", "Setting and background", "place, background and props, and where the main things are in the image; "
                                          "a plain border around the picture; a light source, time of day or weather "
                                          "only when the image clearly shows one"),
    ("text", "Visible text", "exact transcription of any visible text, in quotes, line breaks kept; a speech or thought "
                             "bubble with nothing in it is reported here as an empty bubble"),
    ("rating", "Content rating", "one of: safe, suggestive, explicit"),
]
# What the built-in recipes had before the form was shortened. A recipe still on exactly these is brought up to date.
OLD_FIELD_KEYS = ["quality", "style", "camera", "subjects", "appearance", "clothing", "expression", "action", "setting",
                  "layout", "details", "lighting", "text", "other", "rating"]
# Fields added after the first release. A recipe saved before then got them once, in these places.
ADDED_FIELDS = {"layout": "setting", "details": "layout", "other": "text"}       # new key: the key it follows


def _fields(overrides: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for key, name, holds in BASE_FIELDS:
        item = {"key": key, "name": name, "holds": holds, "in_caption": True, "caption_note": ""}
        if key == "rating":
            item["in_caption"] = False
            item["choices"] = ["safe", "suggestive", "explicit"]
        if key == "camera":
            # A yes or no question about "cowboy shot" is a coin toss for a model, and was refused in seven of
            # eight real images. Framing is a label, not a claim, so Check each claim leaves it alone.
            item["check"] = False
        item.update(overrides.get(key, {}))
        out.append(item)
    return out


OLD_LOOK_PROMPT = (
    "You are describing one image for an image-model training set. Fill in every field of the form "
    "with short, plain, factual notes about what is visible. Do not write a caption yet."
)
LOOK_PROMPT_3 = (
    "You are describing one image for an image-model training set. Fill in every field of the form "
    "with plain, factual notes about what is visible. Be thorough: write one to three full sentences for a "
    "field that has something to report, and name concrete things such as colors, counts, materials, "
    "positions and shapes. Look at the whole image, including the edges and the background, before you "
    "answer. Do not repeat the same fact in two fields. Do not write a caption yet."
)
LOOK_PROMPT = (
    "You are describing one image for an image-model training set. Fill in the form with plain facts about "
    "what is clearly visible. Write each field as short phrases separated by semicolons, one fact per phrase. "
    "Report only what you can see for certain: when something is small, partly hidden or unclear, describe "
    "only the part you are sure of, or leave it out. A wrong detail is worse than a missing one. Write "
    "\"none\" for a field with nothing certain to report. Do not repeat a fact in two fields. Do not write "
    "a caption yet."
)

RULES_3 = [
    "Write in American English.",
    "Describe only what is visible. Never guess names, series, artists or intent.",
    "The tags come from an automatic tagger and can be wrong. When a tag and the image disagree, the image wins.",
    "If a field has nothing to report, write \"none\".",
    "Quality records finish and defects as facts. Never write praise such as \"masterpiece\" or \"high quality\".",
    "Report a defect only when you can point to where it is in the image. Soft focus, fog, depth of field, film grain "
    "and dithered shading are part of the picture, not defects.",
    "Transcribe visible text exactly, in quotes, keeping line breaks.",
    "Describe nudity plainly and factually, with no euphemism, judgment or qualifiers such as \"artistic\" "
    "or \"tasteful\", and never explain it by art style, period or medium.",
]
COMMON_RULES = [
    "Write in American English.",
    "Describe only what is visible. Never guess names, series, artists or intent. A name given in the tags or in "
    "the known facts is not a guess and may be used.",
    "The tags come from an automatic tagger and can be wrong. When a tag and the image disagree, the image wins.",
    "If a field has nothing certain to report, write \"none\".",
    "Never say what is absent, missing or not visible. The one exception is a speech or thought bubble with "
    "nothing in it, which is reported as an empty bubble.",
    "Never use left or right for a body part or for a side of a person (\"her left hand\", \"his right eye\"). "
    "Write \"one hand\", \"the other hand\", \"one eye\", or give the side of the image (\"on the left side of the image\").",
    "Describe a hand only by a clear action, such as holding a cup or resting on a hip. Never describe finger "
    "positions and never count fingers. A hand that holds nothing is not given something to hold.",
    "Describe nothing that cannot be seen: a figure seen from behind has no face, eyes or expression to report.",
    "With two or more people, describe each one separately and keep each person's details with that person.",
    "State each thing once, as a plain fact. Never write \"appears to\", \"seems\", \"as if\", \"possibly\" "
    "or \"suggesting\", and never offer two readings joined by \"or\".",
    "In a black and white image, name no colors other than black, white and gray.",
    "Say nothing about lenses, focus, depth of field or how the image is lit unless the image plainly shows it: "
    "a blurred area, a lamp, a window, fire, a sunset, beams of light.",
    "Quality records finish and defects as facts. Never write praise such as \"masterpiece\" or \"high quality\".",
    "Report a defect only when you can point to where it is in the image. Soft focus, fog, depth of field, film grain "
    "and dithered shading are part of the picture, not defects.",
    "Transcribe visible text exactly, in quotes, in its own language, keeping line breaks. Never translate it. "
    "Give partly hidden text only as far as it can be read.",
    "Describe nudity plainly and factually, with no euphemism, judgment or qualifiers such as \"artistic\" "
    "or \"tasteful\", and never explain it by art style, period or medium.",
]

OLD_COMPOSE_PROMPT = (
    "Turn the notes into one paragraph that describes the image, {min_words} to {max_words} words long. "
    "Follow the order of the notes. Use plain declarative sentences. Use only what the notes state, and keep "
    "their concrete details (colors, counts, objects, expressions, what is where); when space is short, cut "
    "filler words before you cut a fact. "
    "skip any note that says \"none\". Do not mention notes, fields or tags. End on a complete sentence: if you are "
    "running long, stop one sentence early instead of breaking one off. Reply with the paragraph only."
)
COMPOSE_PROMPT_3 = (
    "Turn the notes into one paragraph that describes the image, {min_words} to {max_words} words long. "
    "Follow the order of the notes. Use plain declarative sentences. Use only what the notes state, and keep "
    "their concrete details (colors, counts, objects, expressions, what is where); when space is short, cut "
    "filler words before you cut a fact. Never pad: if the notes do not fill the length, stop when they are "
    "used up instead of adding general remarks. "
    "Skip any note that says \"none\". Do not mention notes, fields or tags. End on a complete sentence: if you are "
    "running long, stop one sentence early instead of breaking one off. Reply with the paragraph only."
)
COMPOSE_PROMPT_5 = (
    "Turn the notes into one paragraph that describes the image, at most {max_words} words long. The notes are "
    "short phrases: join them into plain declarative sentences, in the order of the notes, and add nothing. Every "
    "sentence must come from a note. Never pad: when the notes are used up, stop, even if the paragraph is short. "
    "Do not add remarks about lighting, the camera, the framing, mood or style that the notes do not make. Say each "
    "thing once. "
    "Skip any note that says \"none\". Do not mention notes, fields or tags. End on a complete sentence. "
    "Reply with the paragraph only."
)
COMPOSE_PROMPT = (
    "Turn the notes into one paragraph that describes the image, at most {max_words} words long. The notes are "
    "short phrases: join them into plain declarative sentences, in the order of the notes, and add nothing. Put "
    "related facts in the same sentence, so that most sentences carry several facts: write \"She has long orange "
    "hair, blue eyes and freckles\", never one short sentence for each. Every "
    "sentence must come from a note. Never pad: when the notes are used up, stop, even if the paragraph is short. "
    "Do not add remarks about lighting, the camera, the framing, mood or style that the notes do not make. Say each "
    "thing once. "
    "Skip any note that says \"none\". Do not mention notes, fields or tags. End on a complete sentence. "
    "Reply with the paragraph only."
)

# MOSS-Image's own long captions are detailed descriptions; this is that length, not the old medium one.
LONG_WORDS = (110, 160)
OLD_WORDS = (40, 70)
WORDING = 6      # raised whenever the built-in wording changes in a way saved recipes should pick up

COMMON_TOGGLES = [
    {"id": "use_trigger", "label": "Refer to the subject as the trigger word", "line": "Refer to the character as {trigger}.", "stage": "compose", "on": False},
    {"id": "watermarks", "label": "Mention watermarks", "line": "Mention any watermark or signature.", "stage": "compose", "on": False},
    {"id": "no_preamble", "label": "Avoid phrases like \"This image shows\"", "line": "Never open with phrases like \"This image shows\" or \"The image depicts\".", "stage": "compose", "on": True},
    {"id": "no_mood", "label": "Leave out mood", "line": "Leave out mood and atmosphere words.", "stage": "compose", "on": True},
]

COMMON_BANNED = ["artistic", "tasteful", "tastefully", "masterpiece", "best quality", "high quality", "stunning", "breathtaking", "this image shows", "the image depicts"]


def _toggles(on: set[str], line_overrides: dict[str, str] | None = None) -> list[dict[str, Any]]:
    toggles = copy.deepcopy(COMMON_TOGGLES)
    for toggle in toggles:
        if toggle["id"] in on:
            toggle["on"] = True
        if line_overrides and toggle["id"] in line_overrides:
            toggle["line"] = line_overrides[toggle["id"]]
    return toggles


DEFAULT_PREFILLS: list[dict[str, Any]] = [
    {
        "id": "style", "name": "Style", "builtin": True,
        "summary": "Describes everything the image shows and never names the style, so the LoRA absorbs it.",
        "look_prompt": LOOK_PROMPT,
        "compose_prompt": COMPOSE_PROMPT,
        "rules": list(COMMON_RULES),
        "caption_rules": ["Never mention the art style, medium, line work, coloring or rendering."],
        # Quality is recorded and kept out of the description: the trigger should not have to carry a signature
        # or a watermark, and MOSS-Image's own captions never mention them.
        "fields": _fields({
            "quality": {"in_caption": False},
            "style": {"in_caption": False},
        }),
        "toggles": _toggles(set(), {"use_trigger": "Begin the caption with {trigger}."}),
        # The last four keep a "nothing wrong with it" Quality note from turning into a sentence of the caption.
        "banned_words": COMMON_BANNED + ["art style", "in the style of", "anime style", "stylized", "stylised",
                                         "no visible defects", "no watermark", "no visible watermark", "the piece is finished"],
        "preset": "Balanced", "min_words": LONG_WORDS[0], "max_words": LONG_WORDS[1], "wording": WORDING,
    },
    {
        "id": "character", "name": "Character", "builtin": True,
        "summary": "Describes everything including style, but leaves the character's fixed traits to the trigger word.",
        "look_prompt": LOOK_PROMPT,
        "compose_prompt": COMPOSE_PROMPT,
        "rules": list(COMMON_RULES),
        "caption_rules": ["Do not describe the character's fixed traits (face, hair, eye color, body). "
                          "Only mention appearance that differs from their usual look."],
        "fields": _fields({
            "quality": {"caption_note": "mention defects only; skip this note if it reports none"},
            "appearance": {"caption_note": "only changes from the character's usual look; skip the fixed traits"},
        }),
        "toggles": _toggles({"use_trigger"}),
        "banned_words": list(COMMON_BANNED),
        "preset": "Balanced", "min_words": LONG_WORDS[0], "max_words": LONG_WORDS[1], "wording": WORDING,
    },
    {
        "id": "concept", "name": "Concept", "builtin": True,
        "summary": "Describes everything including style, but leaves the concept itself to the trigger word. "
                   "Untick the field that holds your concept, such as Action and pose for a pose.",
        "look_prompt": LOOK_PROMPT,
        "compose_prompt": COMPOSE_PROMPT,
        "rules": list(COMMON_RULES),
        "caption_rules": ["Name the concept only by its trigger word and do not describe it further."],
        "fields": _fields({"quality": {"caption_note": "mention defects only; skip this note if it reports none"}}),
        "toggles": _toggles({"use_trigger"}, {"use_trigger": "Name the concept as {trigger}."}),
        "banned_words": list(COMMON_BANNED),
        "preset": "Balanced", "min_words": LONG_WORDS[0], "max_words": LONG_WORDS[1], "wording": WORDING,
    },
]

# Starting points to tune on the test bench, not measured values.
DEFAULT_SAMPLING = {
    "temperature": 0.3, "top_p": 0.95, "top_k": 40, "min_p": 0.05, "repeat_penalty": 1.05,
    "max_tokens_fields": 1800, "max_tokens_compose": 330, "seed": 42, "thinking": False,
    "max_tokens_thinking": 2048, "long_side": 1536,
}

DEFAULT_PRESETS: list[dict[str, Any]] = [
    {"name": "Faithful", "builtin": True, "sampling": {"temperature": 0.15, "top_p": 0.9, "top_k": 40, "min_p": 0.05, "repeat_penalty": 1.05}},
    {"name": "Balanced", "builtin": True, "sampling": {"temperature": 0.3, "top_p": 0.95, "top_k": 40, "min_p": 0.05, "repeat_penalty": 1.05}},
    {"name": "Varied", "builtin": True, "sampling": {"temperature": 0.7, "top_p": 0.95, "top_k": 60, "min_p": 0.03, "repeat_penalty": 1.05}},
]


# -- storage ---------------------------------------------------------------

_SPELLING = [("colour", "color"), ("Colour", "Color"), ("judgement", "judgment"), ("flavour", "flavor")]


def _american(value: Any) -> Any:
    """Recipes saved before the app switched to American spelling get the same change."""
    if isinstance(value, str):
        for old, new in _SPELLING:
            value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [_american(v) for v in value]
    if isinstance(value, dict):
        return {k: _american(v) for k, v in value.items()}
    return value

def load_prefills() -> list[dict[str, Any]]:
    saved = load_json("prefills.json", None)
    if not saved:
        return copy.deepcopy(DEFAULT_PREFILLS)
    saved = _american(saved)
    for prefill in saved:
        default = default_prefill(prefill.get("id", ""))
        if default is None:
            continue
        upgrade_prefill(prefill, default)
    ids = {p["id"] for p in saved}
    return saved + [copy.deepcopy(p) for p in DEFAULT_PREFILLS if p["id"] not in ids]


def upgrade_prefill(prefill: dict[str, Any], default: dict[str, Any]) -> None:
    """Bring a built-in recipe saved by an older version up to date. Nothing of the user's is removed,
    and anything they changed from the old default is left as they set it."""
    wording = prefill.get("wording", 1)
    if wording < 2:
        # The American English rule, and (Style) the phrases that keep a clean Quality note out of the caption.
        rule = "Write in American English."
        if rule not in prefill.get("rules", []):
            prefill["rules"] = [rule] + list(prefill.get("rules", []))
        have = {w.lower() for w in prefill.get("banned_words", [])}
        prefill["banned_words"] = list(prefill.get("banned_words", [])) + [
            w for w in default["banned_words"] if w.lower() not in have and w.startswith(("no ", "the piece"))]
    if wording < 3:
        # Longer captions: three more fields, fuller notes, and the long length MOSS-Image was trained on.
        fields = prefill.setdefault("fields", [])
        for key, after in ADDED_FIELDS.items():
            new = next((copy.deepcopy(f) for f in default["fields"] if f["key"] == key), None)
            if new is None or any(f["key"] == key for f in fields):
                continue                  # the form has since been shortened, and no longer has this field
            at = next((n + 1 for n, f in enumerate(fields) if f["key"] == after), len(fields))
            fields.insert(at, new)
        if prefill.get("look_prompt") == OLD_LOOK_PROMPT:
            prefill["look_prompt"] = LOOK_PROMPT_3
        if prefill.get("compose_prompt") == OLD_COMPOSE_PROMPT:
            prefill["compose_prompt"] = COMPOSE_PROMPT_3
        if (prefill.get("min_words"), prefill.get("max_words")) == OLD_WORDS:
            prefill["min_words"], prefill["max_words"] = LONG_WORDS
    if wording < 4:
        # The shorter form. Whatever was still as the app wrote it is replaced; whatever the user changed is kept,
        # and "Reset to the built-in recipe" brings the rest over.
        fields = prefill.setdefault("fields", [])
        if [f["key"] for f in fields] in (OLD_FIELD_KEYS, [k for k in OLD_FIELD_KEYS if k not in ADDED_FIELDS]):
            prefill["fields"] = copy.deepcopy(default["fields"])
        if prefill.get("look_prompt") in (LOOK_PROMPT_3, OLD_LOOK_PROMPT):
            prefill["look_prompt"] = LOOK_PROMPT
        if prefill.get("compose_prompt") in (COMPOSE_PROMPT_3, OLD_COMPOSE_PROMPT):
            prefill["compose_prompt"] = COMPOSE_PROMPT
        if prefill.get("rules") == RULES_3:
            prefill["rules"] = list(COMMON_RULES)
        else:
            # Edited rules stay as they are, and the new ones are added after them.
            mine = list(prefill.get("rules") or [])
            prefill["rules"] = mine + [rule for rule in COMMON_RULES if rule not in mine and rule not in RULES_3
                                       and not any(rule.split(".")[0] == old.split(".")[0] for old in mine)]
        for toggle in prefill.get("toggles") or []:
            # "Include the lighting" asked for a lighting sentence on every image, real light or not.
            if toggle.get("id") in ("lighting", "watermarks"):
                toggle["on"] = False
    if wording < 5:
        # "Include the framing" made the model state a framing even when the notes gave none.
        prefill["toggles"] = [t for t in prefill.get("toggles") or []
                              if not (t.get("id") == "camera" and t.get("line") in ("Include the framing.", "Include the camera angle and framing."))]
        for field in prefill.get("fields") or []:
            if field.get("key") == "camera":
                field.setdefault("check", False)
    if wording < 6 and prefill.get("compose_prompt") == COMPOSE_PROMPT_5:
        prefill["compose_prompt"] = COMPOSE_PROMPT       # some models wrote one short sentence per fact
    prefill["wording"] = WORDING


def save_prefills(prefills: list[dict[str, Any]]) -> None:
    save_json("prefills.json", prefills)


def get_prefill(prefill_id: str, prefills: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    prefills = prefills if prefills is not None else load_prefills()
    for prefill in prefills:
        if prefill["id"] == prefill_id:
            return prefill
    return prefills[0]


def default_prefill(prefill_id: str) -> dict[str, Any] | None:
    for prefill in DEFAULT_PREFILLS:
        if prefill["id"] == prefill_id:
            return copy.deepcopy(prefill)
    return None


def load_presets() -> list[dict[str, Any]]:
    saved = load_json("presets.json", None)
    custom = [p for p in (saved or []) if not p.get("builtin")]
    return copy.deepcopy(DEFAULT_PRESETS) + custom


def save_presets(presets: list[dict[str, Any]]) -> None:
    save_json("presets.json", [p for p in presets if not p.get("builtin")])


# -- building requests -----------------------------------------------------

def fill(text: str, values: dict[str, Any]) -> str:
    """Replace {placeholders}; unknown ones are left alone."""
    def swap(match: re.Match) -> str:
        key = match.group(1)
        return str(values[key]) if key in values else match.group(0)
    return re.sub(r"\{(\w+)\}", swap, text)


DIRECT_PROMPT = (
    "You are describing one image for an image-model training set. Look at the whole image, then write the "
    "description yourself, in one go: one paragraph of plain declarative sentences, at most {max_words} words. "
    "Describe what is clearly visible, in the order the description field lists. Put related facts in the same "
    "sentence. When something is small, partly hidden or unclear, describe only the part you are sure of, or "
    "leave it out: a wrong detail is worse than a missing one. Never pad. The tags tell you what is likely in "
    "the image; they are not a description, so describe what you see and do not list them back. Then fill in "
    "the other fields."
)
DIRECT_KEY = "description"


def direct_prefill(prefill: dict[str, Any]) -> dict[str, Any]:
    """The same recipe, with the caption written in one pass instead of from a form.

    Every field that would have gone into the caption is folded into one Description field, which the model
    writes as the finished paragraph while it looks at the image. The fields a recipe records and keeps out of
    the caption (the style card of a Style recipe, the content rating) stay as they are. What each folded
    field held, and any note it carried, becomes the list of things the description should cover, so the
    difference between a Style, a Character and a Concept recipe carries over.
    """
    out = copy.deepcopy(prefill)
    covered, kept = [], []
    for item in out.get("fields") or []:
        if item.get("in_caption"):
            note = f" ({item['caption_note']})" if item.get("caption_note") else ""
            covered.append(f"{item['name'].lower()}{note}: {item.get('holds', '')}")
        else:
            kept.append(item)
    aside = ", ".join(item["name"].lower() for item in kept if item["key"] in ("style", "quality"))
    holds = ("the finished description, as one paragraph of at most "
             f"{int(out.get('max_words', LONG_WORDS[1]))} words. Cover, in this order and only where there is "
             "something certain to say: " + " | ".join(covered)
             + (f". Keep {aside} out of this paragraph: each has its own field" if aside else ""))
    out["fields"] = [{"key": DIRECT_KEY, "name": "Description", "holds": holds, "in_caption": True,
                      "caption_note": "", "direct": True}] + kept
    out["look_prompt"] = DIRECT_PROMPT
    out["direct"] = True
    return out


def _lines(snapshot: dict[str, Any], stage: str, values: dict[str, Any]) -> list[str]:
    """Rules, switched-on toggles and extra instructions, in layer order."""
    prefill = snapshot["prefill"]
    lines = list(prefill.get("rules") or [])
    # Written in one pass, the look is also where the caption is made, so what would guide the compose step guides it.
    direct = bool(prefill.get("direct")) and stage == "look"
    if stage == "compose" or direct:
        lines += list(prefill.get("caption_rules") or [])
    for toggle in prefill.get("toggles") or []:
        if toggle.get("on") and (toggle.get("stage", "compose") in (stage, "both") or direct):
            lines.append(toggle["line"])
    extra = (snapshot.get("extra_instructions") or "").strip()
    if extra:
        lines.extend(line.strip() for line in extra.splitlines() if line.strip())
    out = []
    for line in lines:
        # A line that needs a trigger word says nothing useful without one.
        if "{trigger}" in line and not values.get("trigger"):
            continue
        out.append(fill(line, values))
    return out


def field_schema(prefill: dict[str, Any]) -> dict[str, Any]:
    props = {}
    for item in prefill["fields"]:
        prop: dict[str, Any] = {"type": "string", "description": item.get("holds", "")}
        if item.get("choices"):
            prop["enum"] = list(item["choices"])
        props[item["key"]] = prop
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def placeholder_values(snapshot: dict[str, Any], tags: str = "", filename: str = "") -> dict[str, Any]:
    prefill = snapshot["prefill"]
    return {
        "tags": tags, "trigger": (snapshot.get("trigger") or "").strip(), "filename": filename,
        "min_words": prefill.get("min_words", LONG_WORDS[0]), "max_words": prefill.get("max_words", LONG_WORDS[1]),
    }


DATASET_FACTS = (
    "Known facts about this whole dataset, from the person who made it: {note}\n"
    "Treat these as true. They may give names for people and things that appear in some of the images; use a "
    "name only for an image that shows it."
)
KNOWN_FACTS = (
    "Known facts about this image, from the person who made the dataset: {note}\n"
    "Treat these as true even where the image is hard to read, and use their words for what things and "
    "characters are called. A name given here is not a guess: use it directly, as in \"Link stands\", "
    "not \"a figure known as Link\"."
)


def tag_brief(groups: list[tuple[str | None, list[str]]], names: dict[str, str], scores: dict[str, float],
              settled: set[str], trusted: bool) -> str:
    """The tags as the model is shown them: sorted under the field they belong to, each with how sure the
    tagger was. `settled` tags were added by a person or corrected by the model's check, so they carry no number.
    When the user has checked the tags, no numbers are shown at all: every tag is a fact."""
    def show(tag: str) -> str:
        text = tag.replace("_", " ") if len(tag) > 3 else tag
        score = None if trusted or tag in settled else scores.get(tag)
        return f"{text} {round(score * 100)}%" if score is not None else text

    lines = [f"- {names.get(key, 'Other') if key else 'Other'}: {', '.join(show(t) for t in tags)}" for key, tags in groups]
    if trusted:
        head = ("Tags for this image, checked by a person and sorted by the field they belong to. Treat them as facts "
                "about what is in the image: everything they name should appear in that field. They list contents "
                "and are not a description, so still describe what you see.")
    else:
        numbered = any("%" in line for line in lines)
        head = ("Tags from a tagger, sorted by the field they most likely belong to. They are hints and may be wrong."
                + (" The percentage after a tag is how sure the tagger was: trust a high one more, and look closely "
                   "before using a low one. A tag with no percentage was added or corrected after the tagger ran, "
                   "so it is more reliable than any percentage." if numbered else ""))
    return head + "\n" + "\n".join(lines)


def look_messages(snapshot: dict[str, Any], image_url: str, tags: str, filename: str,
                  http_url: str | None = None, note: str = "", brief: str | None = None) -> list[dict[str, Any]]:
    """Fixed text first and the image last, so the server can reuse the shared opening."""
    prefill = snapshot["prefill"]
    values = placeholder_values(snapshot, tags, filename)
    form = "\n".join(f"- {f['key']} ({f['name']}): {f['holds']}" for f in prefill["fields"])
    system = "\n\n".join([
        fill(prefill["look_prompt"], values),
        "Rules:\n" + "\n".join(f"- {line}" for line in _lines(snapshot, "look", values)),
        "Fields:\n" + form,
        "Reply with one JSON object that has exactly these keys, each a string.",
    ])
    if prefill.get("direct"):
        banned = [w for w in prefill.get("banned_words") or [] if w.strip()]
        banned += [w for w in snapshot.get("avoid") or [] if w.strip() and w.lower() not in {b.lower() for b in banned}]
        if banned:
            system += "\n\nNever use these words or phrases in the description: " + ", ".join(banned) + "."
    if tags and brief:
        tag_text = brief
    elif tags and snapshot.get("tags_trusted"):
        tag_text = ("Tags for this image, checked by a person. Treat them as facts about what is in the image: "
                    "everything they name should appear in the field where it belongs. They list contents and "
                    f"are not a description, so still describe what you see: {tags}")
    else:
        tag_text = f"Tags from the tagger (hints, may be wrong): {tags}" if tags else "No tags are available for this image."
    if (snapshot.get("knowledge") or "").strip():
        tag_text += "\n\n" + DATASET_FACTS.format(note=snapshot["knowledge"].strip())
    if note.strip():
        tag_text += "\n\n" + KNOWN_FACTS.format(note=note.strip())
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": [text_part(tag_text), image_part(image_url, http_url)]},
    ]


_CLEAN_START = re.compile(r"^(no|not|without|free of|free from|lacks?|none|nothing|n/a)\b")
_CLEAN_WHOLE = re.compile(r"^( the| this| a)?( piece| image| picture| render| digital render| illustration| artwork| work)?"
                          r"( is| looks)?( a)?( finished| complete| completed| clean| polished)*"
                          r"( piece| render| work| image| illustration)?$")
_DEFECT_NOUNS = {"defect", "defects", "watermark", "watermarks", "signature", "signatures", "blur", "artifacts",
                 "jpeg artifacts", "compression artifacts", "compression blocks", "noise", "text", "visible defects"}


def reports_no_defects(value: str) -> bool:
    """True when a Quality note only says the image is finished and clean.

    "finished piece, no visible watermark, signature, or blur" is clean;
    "finished piece, small signature in the corner" is not.
    """
    after_no = False
    for clause in re.split(r"[,;.]|\band\b|\bor\b|\bwith\b", value.lower()):
        clause = clause.strip()
        if not clause:
            continue
        if _CLEAN_START.match(clause):
            after_no = True
        elif after_no and clause in _DEFECT_NOUNS:
            continue                      # still inside the "no watermark, signature, or blur" list
        elif _CLEAN_WHOLE.match(" " + clause):
            after_no = False
        else:
            return False
    return True


def caption_fields(prefill: dict[str, Any], fields: dict[str, str]) -> list[tuple[dict[str, Any], str]]:
    """The fields this prefill lets into the caption, in its order, skipping empty ones."""
    out = []
    for item in prefill["fields"]:
        value = str(fields.get(item["key"], "") or "").strip()
        if not item.get("in_caption") or not value or value.lower().strip(". ") in ("none", "n/a", "nothing"):
            continue
        # A "defects only" field with no defects to report stays out, so the model cannot restate
        # "no watermark, signature, or blur" as a sentence of the caption.
        if "defects only" in (item.get("caption_note") or "").lower() and reports_no_defects(value):
            continue
        out.append((item, value))
    return out


def compose_messages(snapshot: dict[str, Any], fields: dict[str, str], avoid: list[str] | None = None,
                     note: str = "", wrong: list[str] | None = None, last: str = "") -> list[dict[str, Any]]:
    """`avoid` are banned words the last attempt used; `wrong` is what the code checks found in it, in plain
    words, and `last` is that attempt, so the model can see the sentences it is told about."""
    prefill = snapshot["prefill"]
    values = placeholder_values(snapshot)
    banned = [w for w in prefill.get("banned_words") or [] if w.strip()]
    banned += [w for w in snapshot.get("avoid") or [] if w.strip() and w.lower() not in {b.lower() for b in banned}]
    parts = [
        fill(prefill["compose_prompt"], values),
        "Rules:\n" + "\n".join(f"- {line}" for line in _lines(snapshot, "compose", values)),
    ]
    if banned:
        parts.append("Never use these words or phrases: " + ", ".join(banned) + ".")
    if (snapshot.get("knowledge") or "").strip():
        parts.append(DATASET_FACTS.format(note=snapshot["knowledge"].strip()))
    if note.strip():
        parts.append(KNOWN_FACTS.format(note=note.strip()))
    if avoid:
        parts.append("Your last attempt used banned wording. Rewrite without: " + ", ".join(avoid) + ".")
    if wrong:
        parts.append("Your last attempt broke the rules below. Write the paragraph again from the notes and fix each one.\n"
                     + "\n".join(f"- {line}" for line in wrong) + (f"\nYour last attempt: {last}" if last else ""))
    notes = []
    for item, value in caption_fields(prefill, fields):
        label = item["name"] + (f" ({item['caption_note']})" if item.get("caption_note") else "")
        notes.append(f"{label}: {value}")
    return [
        {"role": "system", "content": "\n\n".join(parts)},
        {"role": "user", "content": "Notes:\n" + "\n".join(notes)},
    ]


def find_banned(text: str, banned: list[str]) -> list[str]:
    hits = []
    for word in banned or []:
        word = word.strip()
        if word and re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text, re.I):
            hits.append(word)
    return hits


def parse_fields(text: str, prefill: dict[str, Any]) -> dict[str, str] | None:
    """Parse the model's field reply. None means malformed or empty."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```\w*\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict):
        return None
    out, filled = {}, 0
    for item in prefill["fields"]:
        value = data.get(item["key"], data.get(item["name"]))
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        value = "" if value is None else str(value).strip()
        filled += bool(value)
        out[item["key"]] = value or "none"
    # Fewer than half the fields filled in counts as an empty reply.
    return out if filled * 2 >= len(prefill["fields"]) else None
