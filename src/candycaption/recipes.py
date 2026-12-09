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

STEPS = ("caption",)        # the model steps a caption recipe can switch thinking for
KINDS = {"style": "Style", "character": "Character", "concept": "Concept", "": "Any kind"}
SAMPLING_KEYS = ("temperature", "top_k", "top_p", "min_p", "repeat_penalty")
# What recipes held before the model settings moved to Candy Shop (Connect), and the old "locked" mark (every recipe
# can be edited now). Dropped when a recipe is read.
MOVED_KEYS = ("sampling", "max_tokens", "max_tokens_thinking", "long_side", "locked")
# What an edit to a built-in recipe keeps. Its name and id stay as they came.
EDITABLE = ("kind", "system", "request", "tags_line", "facts_line", "note_line", "thinking")
# The line that carries the dataset's known facts (owner, 6 December). Recipes saved before it existed get it.
FACTS_LINE = "Facts about every image in this dataset, from the owner: {facts}"
# The Concept recipe's line for the owner to fill in, and the test that it was.
CONCEPT_BLANK = "(write the concept here"
BUILTIN_DEFAULTS = {"style": "style", "character": "character", "concept": "concept", "tags": "prompt-c"}


def _prompt(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8").strip()


def _caption(recipe_id: str, name: str, kind: str, about: str, prompt_file: str, thinking: bool = True) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "caption", "kind": kind, "builtin": True, "about": about,
            "system": _prompt(prompt_file), "request": "Write the caption for this image.",
            "tags_line": "Tags: {tags}", "facts_line": FACTS_LINE, "note_line": "Note from the owner: {note}",
            "thinking": {"caption": thinking}}


AUDIT_NOTE = ("The list of candidate tags, the conflict groups and the menus are added by the app; this recipe is the "
              "instruction in front of them. Label Maker (Tags) reads JSON with \"remove\", \"conflicts\", \"viewpoint\", "
              "\"framing\" and \"gaze\", so a changed prompt still has to ask for those. Pick the one Hybrid B uses in Label Maker (Tags).")
AUDIT_DEFAULTS = {"hybrid-b": "audit-b"}
AUDIT_SETTING = {"hybrid-b": "audit_recipe_b"}


def _audit(recipe_id: str, name: str, prompt_file: str, about: str) -> dict[str, Any]:
    return {"id": recipe_id, "name": name, "step": "audit", "kind": "", "builtin": True, "about": f"{about} {AUDIT_NOTE}",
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
               "The audit Hybrid B starts with: one \"remove\" list (strict on tags only one tagger gave), pick-one conflict "
               "groups, and the viewpoint, framing and gaze menus (v4, after round 3)."),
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
    for key in ("name", "system", "request", "tags_line", "facts_line", "note_line"):
        if key in data:
            out[key] = str(data[key] or "").replace("\r\n", "\n").strip()
    if not out["name"]:
        raise RecipeError("Give the recipe a name.")
    if out["step"] == "audit":
        out["kind"], out["tags_line"], out["request"] = "", "", ""
        if not out.get("system"):
            raise RecipeError("An audit needs its system prompt: it asks for the JSON the review reads.")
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
    if out.get("tags_line") and "{tags}" not in out["tags_line"]:
        raise RecipeError("The tags line needs {tags} where the tag list goes. Leave the line empty to send no tags.")
    if out.get("facts_line") and "{facts}" not in out["facts_line"]:
        raise RecipeError("The dataset hint line needs {facts} where the dataset hint goes. Leave the line empty to send no dataset hint.")
    if out.get("note_line") and "{note}" not in out["note_line"]:
        raise RecipeError("The hint line needs {note} where the hint goes. Leave the line empty to send no hint.")
    for key in MOVED_KEYS:
        out.pop(key, None)
    if out["step"] in ("tags", "audit"):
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
            custom.append({**{key: old.get(key) or "" for key in EDITABLE if key != "thinking"}, "thinking": {}, "id": "audit-a-yours",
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
        key = "tags" if recipe["step"] == "tags" else "" if recipe["step"] == "audit" else recipe["kind"]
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
        edited[recipe_id] = {key: new[key] for key in EDITABLE}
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


def user_text(recipe: dict[str, Any], tags: str = "", note: str = "", facts: str = "") -> str:
    """The message that goes with the image: the request (a tag check has none), then the tags, the dataset's
    known facts and the image's hint, each when there is one."""
    parts = [recipe["request"]] if recipe.get("request") else []
    listed = ", ".join(split_tags(tags))
    if listed and recipe.get("tags_line"):
        parts.append(recipe["tags_line"].replace("{tags}", listed))
    if tidy(facts) and recipe.get("facts_line"):
        parts.append(recipe["facts_line"].replace("{facts}", tidy(facts)))
    if note.strip() and recipe.get("note_line"):
        parts.append(recipe["note_line"].replace("{note}", " ".join(note.split())))
    return "\n\n".join(parts)


def caption_messages(recipe: dict[str, Any], image_url: str, tags: str = "", note: str = "",
                     http_url: str | None = None, facts: str = "") -> list[dict[str, Any]]:
    """One request, one image: the system prompt, then the image followed by the message."""
    messages: list[dict[str, Any]] = []
    if recipe.get("system"):
        messages.append({"role": "system", "content": recipe["system"]})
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
