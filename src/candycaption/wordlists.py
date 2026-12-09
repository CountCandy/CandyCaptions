"""The word lists: the Leave-Out Jars (leave-out presets) and the tag groups a jar can take in.

Each Leave-Out Jar keeps some tags out of the tag files ("tags", with * standing for anything) and some words out
of the captions ("phrases", which the code checks flag). A jar can also take in a whole tag group by name
("tag_groups"). Both are edited at the bottom of Recipe Box (Prompts).
"""

from __future__ import annotations

import copy
from typing import Any

from .config import load_json, save_json

DEFAULT_WORDLISTS: dict[str, Any] = {
    # Leave-Out Jars: things to keep out of the tag files, the captions, or both. Each dataset ticks the ones it
    # wants. "on" says where a jar starts ticked: "all", or a list of dataset kinds. "Style and medium" starts
    # unticked: every dataset's kind is "style" until it is changed, and it would drop true tags unasked. "tags" are
    # patterns for tags never to write (* stands for anything); "tag_groups" adds every pattern a tag group below
    # holds; "phrases" are words a caption may not use. Nothing here names anatomy: that wording lives in the recipes.
    "leave_out": [
        {"id": "marks", "name": "Watermarks and signatures", "on": "all",
         "why": "you clean these off the images, so a stray mention should not come back in the words",
         "tags": ["watermark", "signature", "artist name", "artist logo", "web address", "dated", "* username", "username",
                  "logo", "character name", "copyright name", "company name"],
         "phrases": ["watermark", "watermarks", "signature", "artist name", "web address"]},
        {"id": "ratings", "name": "Ratings", "on": "all",
         "why": "a rating says who may see the post, not what the image shows",
         "tags": ["rating:*", "rating *", "general", "sensitive", "questionable", "explicit", "safe", "nsfw", "sfw"],
         "phrases": []},
        {"id": "labels", "name": "Labels about the picture, not in it", "on": "all",
         "why": "they say what kind of post it was, not what the image shows",
         "tags": ["animification", "parody", "fanart", "derivative work", "alternate costume", "alternate hairstyle",
                  "alternate hair length", "alternate hair color", "commentary*", "*request", "translated", "*translation",
                  "official alternate costume", "adapted costume", "genderswap*", "cosplay", "virtual youtuber",
                  "borrowed character", "personification", "alternate breast size*", "original"],
         "phrases": []},
        {"id": "style", "name": "Style and medium", "on": [],
         "why": "for a style LoRA, the style is what the trigger learns, so the words must not name it",
         "tags": ["dithering", "crosshatching", "hatching (texture)",
                  "linear hatching", "anime coloring", "impasto", "soft shading", "hard shading", "outline", "* outline",
                  "* (style)", "* style", "* (medium)"],
         "tag_groups": ["style"],
         "phrases": ["cel shading", "cel-shaded", "line work", "linework", "lineart", "shading",
                     "brushstroke", "brushstrokes", "brush stroke", "brush strokes", "paint splatter", "paint splatters",
                     "ink splatter", "ink splatters", "plain paper", "rendered with", "art style", "hatching", "cross-hatching", "crosshatching"]},
        {"id": "camera", "name": "Camera and lighting terms", "on": [],
         "why": "for sets of flat illustrations, where these are almost always made up",
         "tags": ["depth of field", "blurry background", "blurry foreground", "bokeh", "lens flare", "chromatic aberration",
                  "film grain", "motion blur"],
         "phrases": ["depth of field", "bokeh", "color temperature", "soft shadows", "studio lighting", "frontal lighting",
                     "diffuse lighting", "diffused lighting", "even lighting", "evenly lit", "flat lighting"]},
        {"id": "praise", "name": "Praise and quality words", "on": "all",
         "why": "they describe an opinion, not the image",
         "tags": ["masterpiece", "best quality", "high quality", "highres", "absurdres", "incredibly absurdres", "lowres",
                  "official art", "game cg", "bad anatomy"],
         "phrases": ["masterpiece", "best quality", "high quality", "stunning", "breathtaking", "beautifully"]},
        {"id": "text", "name": "Text and speech bubbles", "on": [],
         "why": "these are in the image, so leave this off unless you have removed all text",
         "tags": ["english text", "* text", "speech bubble", "thought bubble", "text focus", "sound effects"],
         "phrases": []},
    ],
    # Tag groups a jar can take in by name: "Style and medium" takes in "style". * stands for anything.
    "tag_groups": [
        {"field": "style", "patterns": ["monochrome", "greyscale", "sketch", "lineart", "traditional_media", "*_(medium)", "pixel_art",
                                    "chibi", "realistic", "flat_color", "painterly", "comic", "4koma", "spot_color", "limited_palette",
                                    "sepia", "cel_shading", "3d", "photo*", "official_art", "retro_artstyle", "*_style"]},
    ],
}


NEW_JARS = {"ratings"}          # built-in jars added after the first release of the lists


def load_wordlists() -> dict[str, Any]:
    """The saved word lists. Lists saved by the first design also held the review signals' word categories and
    tag map; only the jars and the tag groups a jar takes in are kept from them."""
    saved = load_json("wordlists.json", None)
    if not isinstance(saved, dict):
        return copy.deepcopy(DEFAULT_WORDLISTS)
    jars = saved.get("leave_out") if isinstance(saved.get("leave_out"), list) else copy.deepcopy(DEFAULT_WORDLISTS["leave_out"])
    # A built-in jar added after the lists were saved (such as "Ratings") joins them; the saved jars stay as they are.
    have = {jar.get("id") for jar in jars if isinstance(jar, dict)}
    jars = jars + [copy.deepcopy(jar) for jar in DEFAULT_WORDLISTS["leave_out"] if jar["id"] not in have and jar["id"] in NEW_JARS]
    groups = saved.get("tag_groups")
    if not isinstance(groups, list):
        old = (saved.get("tag_map") or {}).get("tag_groups") or []
        wanted = {name for jar in jars for name in jar.get("tag_groups") or []}
        groups = [g for g in old if g.get("field") in wanted] or copy.deepcopy(DEFAULT_WORDLISTS["tag_groups"])
    return {"leave_out": jars, "tag_groups": groups}


def save_wordlists(wordlists: dict[str, Any]) -> None:
    save_json("wordlists.json", wordlists)


# -- leave-out presets -------------------------------------------------------

def presets_for(wordlists: dict[str, Any], ds: dict[str, Any]) -> list[dict[str, Any]]:
    """Every leave-out preset with an "active" flag for this dataset: its own tick, or else where the preset starts on."""
    chosen = ds.get("leave_out") or {}
    recipe = str(ds.get("prefill_id") or "")
    out = []
    for preset in wordlists.get("leave_out") or []:
        starts = preset.get("on")
        default = starts == "all" or any(recipe == r or recipe.startswith(r + "-") for r in (starts if isinstance(starts, list) else []))
        out.append(dict(preset, active=bool(chosen.get(preset.get("id"), default))))
    return out


def leave_out_tags(wordlists: dict[str, Any], ds: dict[str, Any]) -> list[str]:
    """Tag patterns the ticked presets keep out of the tag files."""
    groups = wordlists.get("tag_groups") or []
    patterns: list[str] = []
    for preset in presets_for(wordlists, ds):
        if not preset["active"]:
            continue
        patterns += list(preset.get("tags") or [])
        for field in preset.get("tag_groups") or []:
            patterns += [p for group in groups if group.get("field") == field for p in group.get("patterns") or []]
    return list(dict.fromkeys(patterns))


def leave_out_phrases(wordlists: dict[str, Any], ds: dict[str, Any]) -> list[str]:
    """Words the ticked presets keep out of the captions. The code checks flag them."""
    return list(dict.fromkeys(p for preset in presets_for(wordlists, ds) if preset["active"] for p in preset.get("phrases") or []))


def _items(value: Any) -> list[str]:
    """A list from a text box: one item per line or between commas, spaces tidied, repeats dropped."""
    items = value if isinstance(value, list) else str(value or "").replace("\n", ",").split(",")
    out = [" ".join(str(item).split()) for item in items]
    return list(dict.fromkeys(item for item in out if item))


def edit_jar(wordlists: dict[str, Any], jar_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """The word lists with one Leave-Out Jar changed: its tags, its caption words, its name or why. With
    data["reset"], the jar goes back as it came. Returns the new word lists; nothing is saved here."""
    out = copy.deepcopy(wordlists)
    jars = out.setdefault("leave_out", [])
    jar = next((j for j in jars if j.get("id") == jar_id), None)
    if jar is None:
        raise KeyError(jar_id)
    if data.get("reset"):
        default = next((j for j in DEFAULT_WORDLISTS["leave_out"] if j["id"] == jar_id), None)
        if default is None:
            raise KeyError(jar_id)
        jars[jars.index(jar)] = copy.deepcopy(default)
        return out
    if "tags" in data:
        jar["tags"] = _items(data["tags"])
    if "phrases" in data:
        jar["phrases"] = _items(data["phrases"])
    for key in ("name", "why"):
        if key in data and str(data[key] or "").strip():
            jar[key] = " ".join(str(data[key]).split())
    return out
