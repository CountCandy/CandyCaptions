"""Recipes for the new design: the prompt and thinking for each model step, as data.

A recipe says exactly what the model is sent. A test result is tied to a full copy of the recipe it ran
with, so a later edit never changes what an old result means.

A recipe holds the prompts and thinking for its step, nothing else. The model settings (temperature and
the rest) are set once in Candy Shop (Connect) and shared by every recipe; a test records the copy it ran with.

Two steps use recipes:

- "caption": the caption step (Taste Test, and Candy Factory from build piece 5). Each caption recipe is for
  one kind of dataset, Style, Character or Concept, or for any kind. Each kind has a default recipe.
- "tags": the tag check in Label Maker (Tags). Prompt C is the built-in default. Thinking for the tag check is
  switched in Label Maker, so a tag recipe holds only its prompts.

Built in: Writing prompt v2 (the decided caption prompt, design doc 4, section 10.2), the Old baseline (the bar
to beat; its system prompt is the owner's own prompt writer, pasted in once and kept in the app's data folder,
never in this repository), Style, Character and Concept (writing prompt v2 with each old prefill's own rule
carried over), and Prompt C. Every one can be edited, and put back as it came with Reset.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from .client import image_part, text_part
from .config import MODEL_DEFAULTS, load_json, save_json

PROMPTS = Path(__file__).parent / "prompts"
FILE = "recipes.json"

STEPS = ("caption", "sheet")        # the model steps a caption recipe can switch thinking for
# A two-step caption recipe (owner, 9 December): step 1 shows the model the image and the hints, no tags, and it
# fills in a fact sheet (`sheet_system`, `sheet_request`); step 2 is given the fact sheet (`sheet_line`), the tags
# and the hints, and writes the caption (`system`, `request`). Step 2 is given the image again, first, unless
# `step2_image` is false: a text-only step 2 kept step 1's misreadings and could not check a tag step 1 had missed
# (the owner's two-seed test, 9 December). A recipe with no `sheet_system` is one
# request with the image, as before.
SHEET_KEYS = ("sheet_system", "sheet_request", "sheet_line")
SHEET_LINE = "Fact sheet, from looking at the image:\n{sheet}"
RECIPE_KEYS = ("id", "name", "kind", "system", "request", "tags_line", "facts_line", "note_line", *SHEET_KEYS, "step2_image", "thinking")
KINDS = {"style": "Style", "character": "Character", "concept": "Concept", "": "Any kind"}
SAMPLING_KEYS = ("temperature", "top_k", "top_p", "min_p", "repeat_penalty")
# What recipes held before the model settings moved to Candy Shop (Connect), and the old "locked" mark (every recipe
# can be edited now). Dropped when a recipe is read.
MOVED_KEYS = ("sampling", "max_tokens", "max_tokens_thinking", "long_side", "locked")
# What an edit to a built-in recipe keeps. Its name and id stay as they came.
EDITABLE = ("kind", "system", "request", "tags_line", "facts_line", "note_line", "sheet_system", "sheet_request", "sheet_line",
            "step2_image", "thinking")
# The line that carries the dataset's known facts (owner, 6 December). Recipes saved before it existed get it.
FACTS_LINE = "Facts about every image in this dataset, from the owner: {facts}"
# The Concept recipe's line for the owner to fill in, and the test that it was.
CONCEPT_BLANK = "(write the concept here"
# Character: the full-look recipe since 11 December. The owner's characters are drawn, never real people, and vary
# from image to image, so leaving the "fixed" traits out of the caption taught the LoRA the slips as well.
BUILTIN_DEFAULTS = {"style": "style-2step", "character": "character-full-2step", "concept": "concept-2step", "tags": "prompt-c"}


def _prompt(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8").strip()


def _caption(recipe_id: str, name: str, kind: str, about: str, prompt_file: str, thinking: bool = True) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "caption", "kind": kind, "builtin": True, "about": about,
            "system": _prompt(prompt_file), "request": "Write the caption for this image.",
            "tags_line": "Tags: {tags}", "facts_line": FACTS_LINE, "note_line": "Note from the owner: {note}",
            "thinking": {"caption": thinking}}


# Step 2 audits; it does not transcribe. "Write the caption from this fact sheet." (until 9 December) had step 2
# copy step 1's mistakes even with the image and the tags against them.
STEP2_REQUEST = ("Audit the fact sheet against the image and tags, correct any errors in color, gaze, crop, or clothing, "
                 "and write the final caption.")


def _two_step(recipe_id: str, name: str, kind: str, about: str, prompt_file: str) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "caption", "kind": kind, "builtin": True, "about": about,
            "sheet_system": _prompt("sheet.txt"), "sheet_request": "Fill in the fact sheet for this image.", "sheet_line": SHEET_LINE,
            "system": _prompt(prompt_file), "request": STEP2_REQUEST,
            "tags_line": "Tags: {tags}", "facts_line": FACTS_LINE, "note_line": "Note from the owner: {note}",
            "step2_image": True, "thinking": {"caption": True, "sheet": True}}


def step2_sees_image(recipe: dict[str, Any]) -> bool:
    """Whether step 2 of a two-step recipe is sent the image again. Yes unless the recipe switches it off."""
    return recipe.get("step2_image") is not False


def two_step(recipe: dict[str, Any]) -> bool:
    return bool((recipe.get("sheet_system") or "").strip())


AUDIT_NOTE = ("The list of candidate tags, the conflict groups and the menus are added by the app; this recipe is the "
              "instruction in front of them. Label Maker (Tags) reads JSON with \"remove\", \"conflicts\", \"viewpoint\", "
              "\"framing\" and \"gaze\", so a changed prompt still has to ask for those. Pick the one Hybrid B uses in Label Maker (Tags).")
# "Audit B, strict on hidden things" since 9 December: it did better than Audit B in the owner's test (framing on a
# cropped foot, one noun per garment, a raised eyebrow that was not there).
AUDIT_DEFAULTS = {"hybrid-b": "audit-b2"}
AUDIT_SETTING = {"hybrid-b": "audit_recipe_b"}


def _audit(recipe_id: str, name: str, prompt_file: str, about: str) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "audit", "kind": "", "builtin": True, "about": f"{about} {AUDIT_NOTE}",
            "system": _prompt(prompt_file), "request": "", "tags_line": "", "facts_line": FACTS_LINE,
            "note_line": "Note from the owner: {note}", "thinking": {}}


CRITIC_NOTE = ("Bad Apples (the caption check in Taste Test) puts the caption, and for method A + B the tags, after this "
               "prompt, and reads JSON with \"ok\" and \"issues\" (each with \"category\", \"severity\", \"quote\" and "
               "\"problem\"), so a changed prompt still has to ask for those.")


def _critic(recipe_id: str, name: str, prompt_file: str, about: str) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "critic", "kind": "", "builtin": True, "about": f"{about} {CRITIC_NOTE}",
            "system": _prompt(prompt_file), "request": "", "tags_line": "", "facts_line": FACTS_LINE,
            "note_line": "Note from the owner: {note}", "thinking": {}}


OWN_NOTE = ("Label Maker's mass stage puts your own tags and their meanings after this prompt, with the hints, and reads "
            "JSON with \"present\" and \"absent\", so a changed prompt still has to ask for those.")


def _own(recipe_id: str, name: str, prompt_file: str, about: str) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "owntags", "kind": "", "builtin": True, "about": f"{about} {OWN_NOTE}",
            "system": _prompt(prompt_file), "request": "", "tags_line": "", "facts_line": FACTS_LINE,
            "note_line": "Note from the owner: {note}", "thinking": {}}


def builtin_recipes() -> list[dict[str, Any]]:
    return [
        {"id": "prompt-c", "name": "Prompt C (tag check)", "step": "tags", "kind": "", "builtin": True,
         "about": "The decided tag check (design doc 4, section 10.1): four lines, KEEP, REMOVE, ADD and UNSURE. "
                  "Label Maker (Tags) reads those four lines, so a changed prompt still has to ask for them.",
         "system": _prompt("tag_check_c.txt"), "request": "", "tags_line": "Tags: {tags}", "facts_line": FACTS_LINE,
         "note_line": "Note from the owner: {note}", "thinking": {}},
        _audit("audit-b", "Audit B", "audit_b.txt",
               "The audit before the two stricter rules, kept to compare with: one \"remove\" list (strict on tags only one tagger gave), pick-one conflict "
               "groups, and the viewpoint, framing and gaze menus (v4, after round 3)."),
        _audit("audit-b2", "Audit B, strict on hidden things", "audit_b2.txt",
               "The audit Hybrid B uses unless you pick another. Audit B with two more rules: a tag for something out of "
               "frame, fully hidden or only known from the character's lore is removed whatever its votes, and one "
               "garment keeps one noun."),
        _own("own-tags", "Your own tags", "own_tags.txt",
             "The model is shown one image and your own tags, each with its meaning, and says which the image shows. "
             "A tag it cannot see is left off. Not tested yet."),
        {**_own("style-tags", "Styles", "style_tags.txt",
                "The model is shown one image and the style tags, each with its meaning, and says which fit the look of the "
                "whole image. A style the taggers already gave is not added a second time. Not tested yet."), "step": "styletags"},
        _critic("critic", "Caption critic", "critic.txt",
                "A second model checks a finished caption against the image and lists only what the image contradicts: "
                "color, something that is not there, crop, gaze, text, a count. It never rewrites. Not tested yet."),
        _two_step("style-2step", "Style, two-step", "style",
                  "Two requests for a style LoRA. First the model sees the image and your hints, no tags, and fills in a fact "
                  "sheet. Then it gets the image again with the fact sheet, the tags and your hints, checks them against "
                  "the image, and writes the caption, leaving out the style but keeping drawn effects.", "style_2step.txt"),
        _two_step("character-2step", "Character, two-step", "character",
                  "Two requests for a character LoRA: a fact sheet from the image, then the caption from the image, the fact "
                  "sheet, the tags and your hints, leaving out the character's fixed traits and name.", "character_2step.txt"),
        _two_step("character-full-2step", "Character, two-step, full look", "character",
                  "For a character whose look is not the same in every image (an eye color that is off, a tail or fur that "
                  "is sometimes missing). The same two requests, but the caption describes the character in full as this "
                  "image draws them: hair, eyes, skin and every non-human feature, with where it sits. Only what is drawn "
                  "goes in; nothing is filled in from the character's usual look. Not tested yet.", "character_full_2step.txt"),
        _two_step("concept-2step", "Concept, two-step", "concept",
                  "Two requests for a concept LoRA: a fact sheet from the image, then the caption from the image, the fact "
                  "sheet, the tags and your hints, leaving the concept out. Write your concept on the line near the top of "
                  "the caption prompt first.", "concept_2step.txt"),
        _caption("style", "Style", "style",
                 "Writing prompt v2 for a style LoRA: the style item is left out, and one rule "
                 "keeps the caption from naming the style, the medium or the rendering. Not tested yet.", "style.txt"),
        _caption("character", "Character", "character",
                 "Writing prompt v2 for a character LoRA: one rule leaves out the character's "
                 "fixed traits (face, hair, eye color, body), and the character is not named. Not tested yet.", "character.txt"),
        _caption("concept", "Concept", "concept",
                 "Writing prompt v2 for a concept LoRA: one rule leaves the concept itself out. "
                 "Write your concept on the line near the top first. Not tested yet.", "concept.txt"),
        _caption("writing-v2", "Writing prompt v2", "",
                 "The decided caption prompt (design doc 4, section 10.2), for any kind of dataset.", "writing_v2.txt"),
        {"id": "old-baseline", "name": "Old baseline (prompt writer)", "step": "caption", "kind": "", "builtin": True,
         "about": "The bar to beat: one request with your prompt writer as the system prompt. "
                  "Paste your prompt writer into the system prompt box once.",
         "system": "",
         "request": "Please describe this image in full detail, explaining the style, the subject, and what the "
                    "subject is doing and wearing.",
         "tags_line": "The image is associated with the following tags: {tags}",
         "facts_line": "",              # the bar as it was run by hand: no known facts
         "note_line": "Note from the owner: {note}",
         "thinking": {"caption": False}},
    ]


class RecipeError(Exception):
    """A recipe cannot be saved or used. The message says why, in plain words."""


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "recipe"


def _number(value: Any, low: float, high: float, what: str, whole: bool = False) -> float | int | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise RecipeError(f"{what} has to be a number.")
    if not low <= number <= high:
        raise RecipeError(f"{what} has to be between {low:g} and {high:g}.")
    return int(number) if whole else number


def clean(data: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """A recipe made from `base` with the values in `data`, checked. Unknown keys are dropped."""
    out = copy.deepcopy(base)
    out.setdefault("step", "caption")
    out.setdefault("kind", "")
    out.setdefault("facts_line", FACTS_LINE)
    for key in ("name", "system", "request", "tags_line", "facts_line", "note_line", *SHEET_KEYS):
        if key in data:
            out[key] = str(data[key] or "").replace("\r\n", "\n").strip()
    if "step2_image" in data:
        out["step2_image"] = data["step2_image"] is not False
    if not out["name"]:
        raise RecipeError("Give the recipe a name.")
    if out["step"] in ("audit", "critic", "owntags", "styletags"):
        out["kind"], out["tags_line"], out["request"] = "", "", ""
        if not out.get("system"):
            raise RecipeError("An audit needs its system prompt: it asks for the JSON the review reads." if out["step"] == "audit"
                              else "A critic needs its system prompt: it asks for the JSON that Bad Apples reads." if out["step"] == "critic"
                              else "This prompt needs its system prompt: it asks for the JSON the mass stage reads.")
    elif out["step"] == "tags":
        out["kind"] = ""
        if not out.get("tags_line"):
            raise RecipeError("A tag check needs the tags line: it is how the model gets the tag list. Put {tags} where the list goes.")
        if not out.get("system"):
            raise RecipeError("A tag check needs its system prompt: it asks for the four lines the review reads.")
    else:
        if "kind" in data:
            kind = str(data["kind"] or "")
            if kind not in KINDS:
                raise RecipeError("The kind is Style, Character, Concept or any kind.")
            out["kind"] = kind
        if not out["request"]:
            raise RecipeError("The request cannot be empty. It is the message sent with the image.")
        if two_step(out):
            if not out.get("sheet_request"):
                raise RecipeError("A two-step recipe needs the fact sheet's request: it is the message sent with the image in step 1.")
            if "{sheet}" not in (out.get("sheet_line") or ""):
                raise RecipeError("A two-step recipe needs the fact sheet line, with {sheet} where the fact sheet goes: it is how step 2 gets it.")
            if not out.get("system"):
                raise RecipeError("A two-step recipe needs its caption prompt: it tells step 2 how to write from the fact sheet.")
            out["step2_image"] = out.get("step2_image") is not False
        else:
            out["sheet_system"] = out["sheet_request"] = out["sheet_line"] = ""
            out.pop("step2_image", None)
    if out.get("tags_line") and "{tags}" not in out["tags_line"]:
        raise RecipeError("The tags line needs {tags} where the tag list goes. Leave the line empty to send no tags.")
    if out.get("facts_line") and "{facts}" not in out["facts_line"]:
        raise RecipeError("The dataset hint line needs {facts} where the dataset hint goes. Leave the line empty to send no dataset hint.")
    if out.get("note_line") and "{note}" not in out["note_line"]:
        raise RecipeError("The hint line needs {note} where the hint goes. Leave the line empty to send no hint.")
    for key in MOVED_KEYS:
        out.pop(key, None)
    if out["step"] in ("tags", "audit", "critic", "owntags", "styletags"):
        out["thinking"] = {}          # switched in Label Maker (Tags), for the check and the notes apart
        return out
    thinking = dict(out.get("thinking") or {})
    for step in STEPS:
        if step in (data.get("thinking") or {}):
            thinking[step] = bool(data["thinking"][step])
        thinking.setdefault(step, False)
    out["thinking"] = thinking
    return out


def _saved() -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str]]:
    saved = load_json(FILE, {"edited": {}, "custom": [], "defaults": {}})
    return saved.get("edited") or {}, saved.get("custom") or [], saved.get("defaults") or {}


def _save(edited: dict[str, Any], custom: list[dict[str, Any]], defaults: dict[str, str] | None = None) -> None:
    if defaults is None:
        defaults = _saved()[2]
    save_json(FILE, {"edited": edited, "custom": custom, "defaults": defaults})


def load_recipes() -> list[dict[str, Any]]:
    """The built-in recipes (with the owner's edits), then the owner's own. Each says whether it is the default
    for its kind ("default": True)."""
    edited, custom, defaults = _saved()
    if "audit-a" in edited:
        # "Audit A" went with Hybrid A (9 December). The owner's edited version of it is kept as a recipe of their own.
        old = edited.pop("audit-a")
        if isinstance(old, dict) and old.get("system") and not any(r.get("id") == "audit-a-yours" for r in custom):
            custom.append({**{key: old.get(key) or "" for key in EDITABLE if key not in ("thinking", "step2_image")}, "thinking": {}, "id": "audit-a-yours",
                           "name": "Audit A (your version)", "step": "audit", "kind": "", "request": "", "tags_line": "",
                           "about": "Your edited \"Audit A\", kept when Hybrid A was retired."})
        _save(edited, custom, defaults)
    out = []
    for recipe in builtin_recipes():
        if recipe["id"] in edited:
            try:
                recipe = clean(edited[recipe["id"]], recipe)
                recipe["edited"] = True
            except RecipeError:
                pass          # a saved edit that no longer passes the checks: the built-in text stands
        out.append(recipe)
    for saved in custom:
        recipe = {k: v for k, v in saved.items() if k not in MOVED_KEYS}
        recipe.setdefault("step", "caption")
        recipe.setdefault("kind", "")
        recipe.setdefault("facts_line", FACTS_LINE)
        out.append(dict(recipe, builtin=False))
    picked = {key: default_id(key, out) for key in BUILTIN_DEFAULTS}
    for recipe in out:
        key = "tags" if recipe["step"] == "tags" else "" if recipe["step"] in ("audit", "critic", "owntags", "styletags") else recipe["kind"]
        recipe["default"] = bool(key) and picked.get(key) == recipe["id"]
    return out


def default_id(key: str, recipes: list[dict[str, Any]] | None = None) -> str:
    """The id of the default recipe for a kind ("style", "character", "concept") or for the tag check ("tags")."""
    recipes = recipes if recipes is not None else load_recipes()
    chosen = _saved()[2].get(key)
    fits = lambda r: (r["step"] == "tags") if key == "tags" else (r["step"] == "caption" and r["kind"] == key)  # noqa: E731
    if chosen and any(r["id"] == chosen and fits(r) for r in recipes):
        return chosen
    return BUILTIN_DEFAULTS[key]


def get_recipe(recipe_id: str) -> dict[str, Any]:
    for recipe in load_recipes():
        if recipe["id"] == recipe_id:
            return recipe
    raise RecipeError("That recipe is gone.")


def tag_recipe(dataset_settings: dict[str, Any]) -> dict[str, Any]:
    """The tag-check recipe this dataset uses: the one picked in Label Maker (Tags), or the default."""
    picked = str(dataset_settings.get("tag_recipe") or "")
    recipes = load_recipes()
    for recipe in recipes:
        if recipe["id"] == picked and recipe["step"] == "tags":
            return recipe
    return next(r for r in recipes if r["id"] == default_id("tags", recipes))


def save_recipe(recipe_id: str, data: dict[str, Any]) -> dict[str, Any]:
    current = get_recipe(recipe_id)
    edited, custom, defaults = _saved()
    if current["builtin"]:
        base = next(r for r in builtin_recipes() if r["id"] == recipe_id)
        new = clean({**data, "name": base["name"]}, current)
        edited[recipe_id] = {key: new[key] for key in EDITABLE if key in new}
    else:
        new = clean(data, current)
        new.pop("default", None)
        custom = [new if r["id"] == recipe_id else r for r in custom]
    _save(edited, custom, defaults)
    return get_recipe(recipe_id)


def duplicate_recipe(recipe_id: str, name: str = "") -> dict[str, Any]:
    source = get_recipe(recipe_id)
    edited, custom, defaults = _saved()
    taken = {r["id"] for r in load_recipes()}
    name = name.strip() or f"{source['name']} (copy)"
    new_id, n = _slug(name), 2
    while new_id in taken:
        new_id, n = f"{_slug(name)}-{n}", n + 1
    new = clean({"name": name}, {**source, "id": new_id, "builtin": False,
                                  "about": f"Copied from \"{source['name']}\"."})
    for key in ("edited", "default"):
        new.pop(key, None)
    custom.append(new)
    _save(edited, custom, defaults)
    return new


def audit_recipe(dataset_settings: dict[str, Any], system: str, picked: str = "") -> dict[str, Any]:
    """The audit prompt a hybrid system uses on this dataset: `picked` if given, else the one chosen in Label
    Maker (Tags), else the system's own built-in one."""
    recipes = load_recipes()
    for wanted in (picked, str(dataset_settings.get(AUDIT_SETTING[system]) or ""), AUDIT_DEFAULTS[system]):
        for recipe in recipes:
            if wanted and recipe["id"] == wanted and recipe["step"] == "audit":
                return recipe
    raise RecipeError("The audit prompt is gone.")


def make_default(recipe_id: str) -> dict[str, Any]:
    """Make a recipe the default for its kind, or the default tag check."""
    recipe = get_recipe(recipe_id)
    if recipe["step"] == "audit":
        raise RecipeError("An audit prompt is picked for each dataset in Label Maker (Tags); there is no default to set.")
    if recipe["step"] == "owntags":
        raise RecipeError("A prompt for your own tags is picked in Label Maker (Tags); there is no default to set.")
    if recipe["step"] == "styletags":
        raise RecipeError("A prompt for the style tags is picked in Label Maker (Tags); there is no default to set.")
    if recipe["step"] == "critic":
        raise RecipeError("A critic prompt is picked for each test in Taste Test (Test bench); there is no default to set.")
    key = "tags" if recipe["step"] == "tags" else recipe["kind"]
    if not key:
        raise RecipeError(f"\"{recipe['name']}\" is for any kind of dataset. Pick Style, Character or Concept for it first, then make it a default.")
    edited, custom, defaults = _saved()
    defaults[key] = recipe_id
    _save(edited, custom, defaults)
    return get_recipe(recipe_id)


def delete_recipe(recipe_id: str) -> None:
    """Remove one of the owner's recipes, or put an edited built-in one back as it came."""
    current = get_recipe(recipe_id)
    edited, custom, defaults = _saved()
    if current["builtin"]:
        edited.pop(recipe_id, None)
    else:
        custom = [r for r in custom if r["id"] != recipe_id]
        defaults = {key: value for key, value in defaults.items() if value != recipe_id}
    _save(edited, custom, defaults)


# -- what the model is sent --------------------------------------------------

def split_tags(text: str) -> list[str]:
    return [t.strip() for t in (text or "").replace("\n", ",").split(",") if t.strip()]


def tidy(text: str) -> str:
    """A hint or the known facts as one line, spaces tidied."""
    return " ".join((text or "").split())


def sheet_text(recipe: dict[str, Any], note: str = "", facts: str = "") -> str:
    """Step 1's message, sent after the image: the request, the dataset hint and the image's hint. Never the tags."""
    parts = [recipe["sheet_request"]] if recipe.get("sheet_request") else []
    if tidy(facts) and recipe.get("facts_line"):
        parts.append(recipe["facts_line"].replace("{facts}", tidy(facts)))
    if note.strip() and recipe.get("note_line"):
        parts.append(recipe["note_line"].replace("{note}", " ".join(note.split())))
    return "\n\n".join(parts)


def sheet_messages(recipe: dict[str, Any], image_url: str, note: str = "", http_url: str | None = None,
                   facts: str = "") -> list[dict[str, Any]]:
    """Step 1 of a two-step recipe: the fact sheet prompt, then the image followed by its message."""
    return [{"role": "system", "content": recipe["sheet_system"]},
            {"role": "user", "content": [image_part(image_url, http_url), text_part(sheet_text(recipe, note, facts))]}]


def sheet_key(recipe: dict[str, Any]) -> str:
    """What step 1 is asked, as one string: a fact sheet made with another wording is not this recipe's fact sheet."""
    return "\n\x1f".join(str(recipe.get(key) or "") for key in ("sheet_system", "sheet_request", "facts_line", "note_line"))


# The character's name for the caption: the dataset's trigger word, when the owner has switched that on. It is the
# one place the trigger word is sent to the model, and only to the step that writes the caption. The spelling is
# often odd on purpose (a word no model knows), so the line says to keep it.
NAME_LINE = ("The character's name is {name}. Write it exactly this way, letter for letter, even if it looks misspelled, "
             "and do not use anything you may know about a character with a similar name.")


def named(recipe: dict[str, Any], name: str) -> dict[str, Any]:
    """The recipe with the character's name to write, or as it was when there is none."""
    return {**recipe, "character_name": name.strip()} if name.strip() else recipe


# The style tags (owner, 14 December). The Styles list places style tags on the images, but a caption took its style
# from the fact sheet alone, and the style tags sat unmarked among the other tags, so no caption carried them. The
# caption step is now told which of an image's tags are style tags. A caption is free prose, so it is not to repeat
# the tags as a list: it describes the style itself and works each tag's words into that description. Never for a
# Style recipe, whose captions leave the style out on purpose.
STYLE_LINE = ("Style tags for this image: {styles}. These are settled for this image. Describe the style and medium in your "
              "own words first, as the fact sheet and the image show it: the medium, the line work, the shading and how "
              "color is handled. Work each style tag into that description where it fits, in the tag's own words written "
              "as ordinary words, with brackets dropped. Do not simply list the tags, and do not describe the style in a "
              "way that contradicts them.")


def styled(recipe: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """The recipe with the dataset's style tag names (the Styles list), or as it was for a Style recipe or no list."""
    if not names or recipe.get("kind") == "style" or recipe.get("step", "caption") != "caption":
        return recipe
    return {**recipe, "style_names": list(names)}


def style_tags_in(recipe: dict[str, Any], tags: str) -> list[str]:
    """Which of these tags are style tags the caption is to name: those on the dataset's Styles list."""
    wanted = {" ".join(name.lower().replace("_", " ").split()) for name in recipe.get("style_names") or []}
    return [tag for tag in split_tags(tags) if " ".join(tag.lower().replace("_", " ").split()) in wanted]


def user_text(recipe: dict[str, Any], tags: str = "", note: str = "", facts: str = "", sheet: str = "") -> str:
    """The message of the caption request: the request (a tag check has none), then the fact sheet (a two-step
    recipe), the tags, the dataset's known facts and the image's hint, each when there is one."""
    parts = [recipe["request"]] if recipe.get("request") else []
    if two_step(recipe):
        parts.append((recipe.get("sheet_line") or SHEET_LINE).replace("{sheet}", sheet.strip() or "(the fact sheet from step 1 goes here)"))
    listed = ", ".join(split_tags(tags))
    if listed and recipe.get("tags_line"):
        parts.append(recipe["tags_line"].replace("{tags}", listed))
    if tidy(facts) and recipe.get("facts_line"):
        parts.append(recipe["facts_line"].replace("{facts}", tidy(facts)))
    if note.strip() and recipe.get("note_line"):
        parts.append(recipe["note_line"].replace("{note}", " ".join(note.split())))
    styles = style_tags_in(recipe, tags)
    if styles:
        parts.append(STYLE_LINE.replace("{styles}", ", ".join(styles)))
    if recipe.get("character_name") and recipe.get("step", "caption") == "caption":
        parts.append(NAME_LINE.replace("{name}", recipe["character_name"]))
    return "\n\n".join(parts)


def caption_messages(recipe: dict[str, Any], image_url: str, tags: str = "", note: str = "",
                     http_url: str | None = None, facts: str = "", sheet: str = "") -> list[dict[str, Any]]:
    """The caption request. One request with the image, or, for a two-step recipe, step 2: the image first, then
    the fact sheet, the tags and the hints (or no image at all, when the recipe's `step2_image` is off)."""
    messages: list[dict[str, Any]] = []
    if recipe.get("system"):
        messages.append({"role": "system", "content": recipe["system"]})
    if two_step(recipe) and not step2_sees_image(recipe):
        messages.append({"role": "user", "content": user_text(recipe, tags, note, facts, sheet)})
    elif two_step(recipe):
        messages.append({"role": "user", "content": [image_part(image_url, http_url), text_part(user_text(recipe, tags, note, facts, sheet))]})
    else:
        messages.append({"role": "user", "content": [image_part(image_url, http_url), text_part(user_text(recipe, tags, note, facts))]})
    return messages


def check_model_settings(data: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """The Candy Shop's model settings from `data`, checked. An empty box means the server's own value."""
    out = dict(base or MODEL_DEFAULTS)
    limits = {"temperature": (0, 2, False, "Temperature"), "top_k": (0, 1000, True, "Top K"), "top_p": (0, 1, False, "Top P"),
              "min_p": (0, 1, False, "Min P"), "repeat_penalty": (0.5, 2, False, "Repeat penalty"),
              "max_tokens": (50, 8000, True, "Longest answer"), "max_tokens_thinking": (256, 32000, True, "Thinking room"),
              "long_side": (256, 4096, True, "Image long side")}
    for key, (low, high, whole, what) in limits.items():
        if key in data:
            value = _number(data[key], low, high, what, whole)
            if value is None and key not in SAMPLING_KEYS:
                raise RecipeError(f"{what} cannot be empty.")
            out[key] = value
    return {key: out.get(key) for key in MODEL_DEFAULTS}


def sampling_for(settings: dict[str, Any] | None, thinking: bool, seed: int | None) -> dict[str, Any]:
    """The model settings in the shape the request builder takes, with thinking for this one request."""
    settings = {**MODEL_DEFAULTS, **(settings or {})}
    sampling = {key: settings[key] for key in SAMPLING_KEYS if settings.get(key) is not None}
    sampling.update(thinking=bool(thinking), max_tokens_thinking=int(settings["max_tokens_thinking"]),
                    long_side=int(settings["long_side"]))
    if seed is not None:
        sampling["seed"] = int(seed)
    return sampling


def ready(recipe: dict[str, Any]) -> str:
    """Plain words for why a recipe cannot be run yet, or an empty string."""
    if recipe["id"] == "old-baseline" and not recipe.get("system"):
        return ("The old baseline needs your prompt writer. Paste it into the system prompt box of "
                "\"Old baseline (prompt writer)\" and save.")
    if CONCEPT_BLANK in (recipe.get("system") or ""):
        return (f"\"{recipe['name']}\" needs your concept. In Recipe Box (Prompts), replace the line "
                "\"(write the concept here...)\" near the top of its system prompt with your concept, and save.")
    return ""
