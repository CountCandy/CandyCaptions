"""The quick picks under a hint box (owner, 15 to 17 December): the categories, their tags, a short description of
each tag, and the owner's own example image for it.

The page shows the tags as buttons under Pantry's hint boxes; a click writes the tag into the hint. Hovering over
one for a second shows its description and, where the owner has put one in, an example image. The categories, the
descriptions and the images are edited in Recipe Box (Prompts).

The app ships no example images: the pictures on Danbooru belong to their artists. The owner's images live in the
app's data folder (`hintpicks/`), never in a dataset and never in the repository.

A category's `one` says which of its picks replace each other: "all" (the whole row holds one pick), "some" (only
the tags in `group`), or "" (any number at once).
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
from pathlib import Path
from typing import Any

from PIL import Image

from .config import data_dir, load_json, save_json

FILE = "hintpicks.json"
IMAGE_SIDE = 640                       # an example image is shrunk to fit this
IMAGE_LIMIT = 12 * 1024 * 1024         # and refused above this many bytes as sent


class HintPickError(Exception):
    pass


def key(tag: str) -> str:
    return " ".join(str(tag).lower().replace("_", " ").split())


CATEGORIES: list[dict[str, Any]] = [
    {"name": "Framing", "one": "all", "group": [],
     "tags": ["close-up", "portrait", "upper body", "cowboy shot", "full body", "lower body", "wide shot", "very wide shot"]},
    {"name": "Perspective", "one": "some", "group": ["from above", "from below"],
     "tags": ["facing viewer", "profile", "from side", "from above", "from below", "facing away", "from behind", "dutch angle",
              "straight-on", "three quarter view", "medium shot"]},
    {"name": "How many", "one": "all", "group": [],
     "tags": ["solo", "solo focus", "two characters", "three characters", "four or more characters", "no humans"]},
    {"name": "Arms and hands", "one": "", "group": [],
     "tags": ["arms at sides", "arm up", "arms up", "hand up", "hands up", "v", "waving", "pointing", "hand on own hip",
              "hands on own hips", "crossed arms", "arms behind back", "arms behind head", "own hands together",
              "hand on own chest", "outstretched arm", "reaching towards viewer", "hands in pockets", "clenched hand",
              "fingernails", "bad hands"]},
    {"name": "Breasts size", "one": "all", "group": [],
     "tags": ["flat chest", "small breasts", "medium breasts", "large breasts", "huge breasts", "gigantic breasts"]},
    {"name": "Gaze direction", "one": "", "group": [],
     "tags": ["looking at viewer", "looking ahead", "looking afar", "looking at another", "looking to the side", "looking down",
              "looking up", "looking back", "looking away", "sideways glance", "averting eyes", "facing to the side", "eyes closed"]},
    {"name": "Time and location", "one": "some", "group": ["indoors", "outdoors"],
     "tags": ["indoors", "outdoors", "day", "sunset", "evening", "morning", "sunrise", "night", "dark", "very dark", "dark theme",
              "dim lighting", "twilight", "overcast"]},
    {"name": "Style", "one": "", "group": [],
     "tags": ["3d", "anime screenshot", "anime coloring", "realistic", "flat color", "toon (style)", "monochrome", "greyscale",
              "spot color"]},
]

# What each tag means, as Danbooru uses it, in plain words. Written for the app; the owner can change any of them.
NOTES: dict[str, str] = {
    # Framing
    "close-up": "The frame is filled by one part of the subject, such as the face, a hand or an eye.",
    "portrait": "The head and shoulders, down to about the collarbone.",
    "upper body": "From the head down to about the waist or navel.",
    "cowboy shot": "From the head down to the hips or mid-thigh. The knees are not in the picture.",
    "full body": "The whole figure, head to feet, is in the picture.",
    "lower body": "Only the body below the waist: hips, legs or feet. The head is out of frame.",
    "wide shot": "The whole figure, small in the frame, with a lot of the surroundings around it.",
    "very wide shot": "The figure is tiny and the scenery fills almost all of the picture.",
    # Perspective
    "facing viewer": "The head or body is turned toward the viewer. This says nothing about where the eyes look.",
    "profile": "The face is seen exactly from the side, so only one eye shows.",
    "from side": "The camera is at the side of the subject.",
    "from above": "The camera looks down on the subject.",
    "from below": "The camera looks up at the subject.",
    "facing away": "The head or body is turned away from the viewer.",
    "from behind": "The camera is behind the subject, showing the back.",
    "dutch angle": "The whole picture is tilted, so the horizon is not level.",
    "straight-on": "The camera faces the subject squarely, at its own height, with no tilt.",
    "three quarter view": "Turned halfway between facing the viewer and a side view: both eyes show, one side of the face more than the other.",
    "medium shot": "From the head down to about the waist, with some room around the figure. A film term; Danbooru itself uses \"upper body\" and \"cowboy shot\" for this.",
    # How many
    "solo": "One character in the picture and no one else.",
    "solo focus": "Other people are in the picture, but one character is clearly the subject. The others are partly out of frame, blurred or in the background.",
    "two characters": "Exactly two characters in the picture.",
    "three characters": "Exactly three characters in the picture.",
    "four or more characters": "Four or more characters in the picture.",
    "no humans": "No people or humanlike characters at all: only scenery, objects or animals.",
    # Arms and hands
    "arms at sides": "Both arms hang down at the sides of the body.",
    "arm up": "One arm is raised above the shoulder.",
    "arms up": "Both arms are raised above the shoulders.",
    "hand up": "One hand is raised to about chest or head height, with the arm bent.",
    "hands up": "Both hands are raised to about chest or head height.",
    "v": "A peace sign: the index and middle fingers held up in a V.",
    "waving": "A hand raised and waving in greeting or goodbye.",
    "pointing": "A finger is pointed at something or someone.",
    "hand on own hip": "One hand rests on the character's own hip.",
    "hands on own hips": "Both hands rest on the character's own hips.",
    "crossed arms": "The arms are folded across the chest.",
    "arms behind back": "Both arms are held behind the back, so the hands do not show from the front.",
    "arms behind head": "Both arms are raised with the hands behind the head.",
    "own hands together": "The character's two hands touch or hold each other.",
    "hand on own chest": "One hand rests on the character's own chest.",
    "outstretched arm": "One arm is held straight out, away from the body.",
    "reaching towards viewer": "A hand or arm reaches out toward the viewer, usually drawn larger because it is closer.",
    "hands in pockets": "Both hands are tucked into pockets.",
    "clenched hand": "One hand is closed into a fist.",
    "fingernails": "The fingernails are clearly drawn and easy to see.",
    "bad hands": "The hands are drawn wrong: the wrong number of fingers, or fingers that bend or join in a way they cannot. A quality label, not something in the scene.",
    # Breasts size
    "flat chest": "A flat chest with no visible breasts.",
    "small breasts": "Small breasts: a slight curve.",
    "medium breasts": "Medium breasts: clearly there, about average.",
    "large breasts": "Large breasts: each about the size of the character's head or a little smaller.",
    "huge breasts": "Huge breasts: each larger than the character's head.",
    "gigantic breasts": "Gigantic breasts: far beyond what is possible, each much larger than the head.",
    # Gaze direction
    "looking at viewer": "The eyes look straight out of the picture at the viewer.",
    "looking ahead": "The eyes look straight forward in the direction the head faces, not at the viewer.",
    "looking afar": "The eyes look into the distance, at something far away.",
    "looking at another": "The character looks at another character in the picture.",
    "looking to the side": "The eyes look off to one side.",
    "looking down": "The eyes look downward.",
    "looking up": "The eyes look upward.",
    "looking back": "The character looks back over the shoulder, with the body facing away.",
    "looking away": "The eyes are turned away from the viewer, in no particular direction.",
    "sideways glance": "The head faces one way while the eyes slide to the side to look at something.",
    "averting eyes": "The character avoids looking at someone, out of shyness or embarrassment.",
    "facing to the side": "The head or body is turned to the side. This is about the head, not the eyes.",
    "eyes closed": "Both eyes are shut.",
    # Time and location
    "indoors": "The scene is inside a building or room.",
    "outdoors": "The scene is outside.",
    "day": "Daytime, with daylight.",
    "sunset": "The sun is going down, with orange or red light.",
    "evening": "Late in the day, with fading light, after the sun is low and before full night.",
    "morning": "Early in the day, with fresh morning light.",
    "sunrise": "The sun is coming up over the horizon.",
    "night": "Nighttime, with a dark sky.",
    "dark": "The picture as a whole is dark, with little light.",
    "very dark": "Almost everything is in darkness and hard to make out.",
    "dark theme": "Dark colors run through the whole picture as a choice of mood, whatever the time of day.",
    "dim lighting": "Low, weak light: things can be seen but are not brightly lit.",
    "twilight": "The half-light just after sunset or before sunrise, often blue or purple.",
    "overcast": "The sky is covered by gray cloud, with flat, soft light.",
    # Style
    "3d": "A rendered 3D model, not a drawing.",
    "anime screenshot": "An actual frame from an animated show, with the flat look and soft edges of video.",
    "anime coloring": "Looks like a frame from a TV anime, with clean lines and flat, cel-shaded color.",
    "realistic": "Lifelike proportions, lighting and textures, though still drawn or painted. Not a photograph.",
    "flat color": "Flat fills of color with little or no shading or gradients.",
    "toon (style)": "A western cartoon look, with bold outlines and simple, exaggerated shapes. Not Japanese anime art.",
    "monochrome": "One color in different shades.",
    "greyscale": "Black, white and gray only.",
    "spot color": "Black and white except for one or two colored things.",
}


def folder() -> Path:
    path = data_dir() / "hintpicks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _tags(value: Any) -> list[str]:
    """Tags as typed: a list or a comma-separated string; underscores become spaces, repeats are dropped."""
    parts = value.split(",") if isinstance(value, str) else list(value or [])
    out: list[str] = []
    for part in parts:
        tag = " ".join(str(part).replace("_", " ").split())
        if tag and key(tag) not in {key(t) for t in out}:
            out.append(tag)
    return out


def clean(value: Any) -> dict[str, Any]:
    """The categories and descriptions in the shape the app keeps. Raises when there is nothing usable."""
    if not isinstance(value, dict) or not isinstance(value.get("categories"), list):
        raise HintPickError("The quick picks need a list of categories.")
    categories, names = [], set()
    for item in value["categories"]:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").split())
        tags = _tags(item.get("tags"))
        if not name and not tags:
            continue
        if not name:
            raise HintPickError("Every category needs a name.")
        if name.lower() in names:
            raise HintPickError(f"Two categories are called \"{name}\". Give each its own name.")
        names.add(name.lower())
        one = item.get("one") if item.get("one") in ("all", "some") else ""
        group = [t for t in _tags(item.get("group")) if key(t) in {key(x) for x in tags}] if one == "some" else []
        categories.append({"name": name, "tags": tags, "one": one if (one != "some" or len(group) > 1) else "", "group": group})
    if not categories:
        raise HintPickError("Keep at least one category, or put the starting list back.")
    notes = {key(tag): " ".join(str(text).split()) for tag, text in (value.get("notes") or {}).items() if key(tag)}
    return {"categories": categories, "notes": notes}


def load() -> dict[str, Any]:
    """The quick picks as the page uses them. Until the owner saves, they are the starting list. A description the
    owner has not written falls back to the app's own, so a tag moved to another category keeps its text."""
    saved = load_json(FILE, {})
    try:
        own = clean(saved) if saved.get("categories") else None
    except HintPickError:
        own = None
    categories = own["categories"] if own else copy.deepcopy(CATEGORIES)
    notes = {**NOTES, **(own["notes"] if own else {key(t): str(v) for t, v in (saved.get("notes") or {}).items()})}
    images = {k: name for k, name in (saved.get("images") or {}).items() if (folder() / str(name)).is_file()}
    return {"categories": categories, "notes": notes, "images": images, "changed": bool(own)}


def save(value: Any) -> dict[str, Any]:
    cleaned = clean(value)
    saved = load_json(FILE, {})
    # Only descriptions that differ from the app's own are kept, so a later improvement to those still shows.
    notes = {k: v for k, v in cleaned["notes"].items() if v != NOTES.get(k, "")}
    save_json(FILE, {"categories": cleaned["categories"], "notes": notes, "images": saved.get("images") or {}})
    return load()


def reset() -> dict[str, Any]:
    """The starting categories and descriptions again. The owner's example images are kept."""
    save_json(FILE, {"images": (load_json(FILE, {}).get("images") or {})})
    return load()


def set_image(tag: str, data: str) -> dict[str, Any]:
    """Keep the owner's example image for a tag (a data URL or base64), or remove it when `data` is empty."""
    name = key(tag)
    if not name:
        raise HintPickError("Say which tag the image is for.")
    saved = load_json(FILE, {})
    images = dict(saved.get("images") or {})
    old = images.pop(name, None)
    if old and (folder() / str(old)).is_file():
        (folder() / str(old)).unlink()
    if data:
        raw = data.split(",", 1)[1] if data.startswith("data:") and "," in data else data
        try:
            blob = base64.b64decode(raw, validate=False)
        except ValueError:
            raise HintPickError("That file could not be read as an image.") from None
        if len(blob) > IMAGE_LIMIT:
            raise HintPickError("That image is too large. Use one under 12 MB.")
        try:
            picture = Image.open(io.BytesIO(blob))
            picture.load()
        except Exception:
            raise HintPickError("That file could not be read as an image.") from None
        if picture.mode not in ("RGB", "L"):
            flat = Image.new("RGB", picture.size, (255, 255, 255))
            rgba = picture.convert("RGBA")
            flat.paste(rgba, mask=rgba.split()[-1])
            picture = flat
        picture = picture.convert("RGB")
        picture.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
        file = f"{hashlib.sha1(name.encode('utf-8')).hexdigest()[:16]}-{hashlib.sha1(blob).hexdigest()[:8]}.jpg"
        picture.save(folder() / file, "JPEG", quality=88)
        images[name] = file
    save_json(FILE, {**saved, "images": images})
    return load()


def image_path(file: str) -> Path | None:
    """The stored image of that name, or None. Only a plain file name inside the app's own folder is accepted."""
    if not file or Path(file).name != file:
        return None
    path = folder() / file
    return path if path.is_file() else None
