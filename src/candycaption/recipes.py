"""Recipes for the new design: the prompt, the settings and thinking for each step, as data.

A recipe says exactly what the model is sent. A test result is tied to a full copy of the recipe it ran
with, so a later edit never changes what an old result means.

A recipe holds the prompts and thinking for each step, nothing else. The model settings (temperature and
the rest) are set once in Candy Shop (Connect) and shared by every recipe; a test records the copy it ran with.

Two recipes come built in:

- "Writing prompt v2" is the decided caption prompt (design doc 4, section 10.2). It is locked: to try a
  change, duplicate it, so every version keeps its own results.
- "Old baseline" is the bar to beat. Its request is built in, but its system prompt is the owner's own
  prompt writer, which is pasted in once and kept in the app's data folder, never in this repository.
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

STEPS = ("caption",)        # the model steps a recipe can switch thinking for; later pieces add to this
SAMPLING_KEYS = ("temperature", "top_k", "top_p", "min_p", "repeat_penalty")
# What recipes held before the model settings moved to Candy Shop (Connect). Dropped when a recipe is read.
MOVED_KEYS = ("sampling", "max_tokens", "max_tokens_thinking", "long_side")


def _prompt(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8").strip()


def builtin_recipes() -> list[dict[str, Any]]:
    return [
        {
            "id": "writing-v2", "name": "Writing prompt v2", "builtin": True, "locked": True,
            "about": "The decided caption prompt. Locked: duplicate it to try a change.",
            "system": _prompt("writing_v2.txt"),
            "request": "Write the caption for this image.",
            "tags_line": "Tags: {tags}",
            "note_line": "Note from the owner: {note}",
            "thinking": {"caption": True},
        },
        {
            "id": "old-baseline", "name": "Old baseline (prompt writer)", "builtin": True, "locked": False,
            "about": "The bar to beat: one request with your prompt writer as the system prompt. "
                     "Paste your prompt writer into the system prompt box once.",
            "system": "",
            "request": "Please describe this image in full detail, explaining the style, the subject, and what the "
                       "subject is doing and wearing.",
            "tags_line": "The image is associated with the following tags: {tags}",
            "note_line": "Note from the owner: {note}",
            "thinking": {"caption": False},
        },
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
    for key in ("name", "system", "request", "tags_line", "note_line"):
        if key in data:
            out[key] = str(data[key] or "").replace("\r\n", "\n").strip()
    if not out["name"]:
        raise RecipeError("Give the recipe a name.")
    if not out["request"]:
        raise RecipeError("The request cannot be empty. It is the message sent with the image.")
    if out["tags_line"] and "{tags}" not in out["tags_line"]:
        raise RecipeError("The tags line needs {tags} where the tag list goes. Leave the line empty to send no tags.")
    if out["note_line"] and "{note}" not in out["note_line"]:
        raise RecipeError("The hint line needs {note} where the hint goes. Leave the line empty to send no hint.")
    for key in MOVED_KEYS:
        out.pop(key, None)
    thinking = dict(out.get("thinking") or {})
    for step in STEPS:
        if step in (data.get("thinking") or {}):
            thinking[step] = bool(data["thinking"][step])
        thinking.setdefault(step, False)
    out["thinking"] = thinking
    return out


def load_recipes() -> list[dict[str, Any]]:
    """The built-in recipes (with the owner's edits to an unlocked one), then the owner's own."""
    saved = load_json(FILE, {"edited": {}, "custom": []})
    edited, custom = saved.get("edited") or {}, saved.get("custom") or []
    out = []
    for recipe in builtin_recipes():
        if not recipe["locked"] and recipe["id"] in edited:
            try:
                recipe = clean(edited[recipe["id"]], recipe)
            except RecipeError:
                pass          # a saved edit that no longer passes the checks: the built-in text stands
            recipe["edited"] = True
        out.append(recipe)
    return out + [dict({k: v for k, v in r.items() if k not in MOVED_KEYS}, builtin=False, locked=False) for r in custom]


def get_recipe(recipe_id: str) -> dict[str, Any]:
    for recipe in load_recipes():
        if recipe["id"] == recipe_id:
            return recipe
    raise RecipeError("That recipe is gone.")


def _save(edited: dict[str, Any], custom: list[dict[str, Any]]) -> None:
    save_json(FILE, {"edited": edited, "custom": custom})


def _saved() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    saved = load_json(FILE, {"edited": {}, "custom": []})
    return saved.get("edited") or {}, saved.get("custom") or []


def save_recipe(recipe_id: str, data: dict[str, Any]) -> dict[str, Any]:
    current = get_recipe(recipe_id)
    if current["locked"]:
        raise RecipeError(f"\"{current['name']}\" is locked so its results stay comparable. Duplicate it to try a change.")
    edited, custom = _saved()
    if current["builtin"]:
        base = next(r for r in builtin_recipes() if r["id"] == recipe_id)
        new = clean({**data, "name": base["name"]}, current)
        edited[recipe_id] = {key: new[key] for key in ("system", "request", "tags_line", "note_line", "thinking")}
    else:
        new = clean(data, current)
        custom = [new if r["id"] == recipe_id else r for r in custom]
    _save(edited, custom)
    return get_recipe(recipe_id)


def duplicate_recipe(recipe_id: str, name: str = "") -> dict[str, Any]:
    source = get_recipe(recipe_id)
    edited, custom = _saved()
    taken = {r["id"] for r in load_recipes()}
    name = name.strip() or f"{source['name']} (copy)"
    new_id, n = _slug(name), 2
    while new_id in taken:
        new_id, n = f"{_slug(name)}-{n}", n + 1
    new = clean({"name": name}, {**source, "id": new_id, "builtin": False, "locked": False,
                                  "about": f"Copied from \"{source['name']}\"."})
    new.pop("edited", None)
    custom.append(new)
    _save(edited, custom)
    return new


def delete_recipe(recipe_id: str) -> None:
    """Remove one of the owner's recipes, or put an edited built-in one back as it came."""
    current = get_recipe(recipe_id)
    if current["locked"]:
        raise RecipeError(f"\"{current['name']}\" is built in and cannot be removed.")
    edited, custom = _saved()
    if current["builtin"]:
        edited.pop(recipe_id, None)
    else:
        custom = [r for r in custom if r["id"] != recipe_id]
    _save(edited, custom)


# -- what the model is sent --------------------------------------------------

def split_tags(text: str) -> list[str]:
    return [t.strip() for t in (text or "").replace("\n", ",").split(",") if t.strip()]


def user_text(recipe: dict[str, Any], tags: str = "", note: str = "") -> str:
    """The message that goes with the image: the request, then the tags and the hint when there are any."""
    parts = [recipe["request"]]
    listed = ", ".join(split_tags(tags))
    if listed and recipe.get("tags_line"):
        parts.append(recipe["tags_line"].replace("{tags}", listed))
    if note.strip() and recipe.get("note_line"):
        parts.append(recipe["note_line"].replace("{note}", " ".join(note.split())))
    return "\n\n".join(parts)


def caption_messages(recipe: dict[str, Any], image_url: str, tags: str = "", note: str = "",
                     http_url: str | None = None) -> list[dict[str, Any]]:
    """One request, one image: the system prompt, then the image followed by the message."""
    messages: list[dict[str, Any]] = []
    if recipe.get("system"):
        messages.append({"role": "system", "content": recipe["system"]})
    messages.append({"role": "user", "content": [image_part(image_url, http_url), text_part(user_text(recipe, tags, note))]})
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
    return ""
