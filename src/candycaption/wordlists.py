"""Editable word lists and the tag-to-field map used by the review signals.

``categories`` decide when two alternatives the model weighed differ in
meaning: words in the same inner list are wordings of one fact ("red",
"crimson"); words in different lists of one category are different facts
("red", "blue"). Only these categories are compared.
"""

from __future__ import annotations

import copy
from typing import Any

from .config import load_json, save_json

DEFAULT_WORDLISTS: dict[str, Any] = {
    "categories": {
        "colors": [
            ["red", "crimson", "scarlet", "ruby"],
            ["orange", "amber"],
            ["yellow", "golden", "gold", "blonde", "blond"],
            ["green", "emerald", "lime", "olive"],
            ["blue", "navy", "azure", "cobalt"],
            ["aqua", "teal", "turquoise", "cyan"],
            ["purple", "violet", "lavender", "lilac"],
            ["pink", "magenta", "rose"],
            ["brown", "brunette", "chestnut", "auburn", "tan"],
            ["black"],
            ["white"],
            ["gray", "grey", "silver"],
        ],
        "counts": [
            ["one", "1", "single", "solo", "alone"],
            ["two", "2", "pair", "couple", "both"],
            ["three", "3", "trio"],
            ["four", "4"],
            ["five", "5"],
            ["six", "6"],
            ["several", "many", "multiple", "group", "crowd"],
        ],
        "sides": [
            ["left"], ["right"],
            ["above", "over"], ["below", "under", "beneath"],
            ["front"], ["behind", "back"],
        ],
        "objects": [
            ["cup", "mug", "teacup"], ["glass", "bottle"], ["phone", "smartphone", "cellphone"],
            ["book", "notebook"], ["sword", "katana", "blade"], ["gun", "pistol", "rifle"],
            ["umbrella", "parasol"], ["bag", "backpack", "purse"], ["staff", "wand"],
            ["cat", "kitten"], ["dog", "puppy"], ["fox"], ["rabbit", "bunny"], ["bird"], ["horse"],
            ["dress", "gown"], ["skirt"], ["shirt", "blouse"], ["jacket", "coat", "blazer"],
            ["hat", "cap"], ["scarf"], ["gloves"], ["boots"], ["shoes", "sneakers"],
            ["day", "daytime", "daylight"], ["night", "nighttime"], ["sunset", "dusk"], ["sunrise", "dawn"],
            ["indoors", "inside"], ["outdoors", "outside"],
            ["standing"], ["sitting", "seated"], ["lying", "reclining"], ["kneeling"], ["running"], ["walking"],
            ["smiling", "smile", "grinning"], ["frowning", "frown"], ["crying", "tears"],
        ],
    },
    # Leave-out presets: things to keep out of the tag files, the descriptions, or both. Each dataset ticks the
    # ones it wants. "on" says where a preset starts ticked: "all", or a list of the old prefill ids. "Style and medium"
    # starts unticked: every dataset's old prefill id is "style" by default, and it would drop true tags unasked. "tags" are patterns
    # for tags never to write (* stands for anything); "tag_groups" adds every pattern a tag group above holds;
    # "phrases" are words a description may not use. Nothing here names anatomy: that wording lives in the recipes.
    "leave_out": [
        {"id": "marks", "name": "Watermarks and signatures", "on": "all",
         "why": "you clean these off the images, so a stray mention should not come back in the words",
         "tags": ["watermark", "signature", "artist name", "artist logo", "web address", "dated", "* username", "username",
                  "logo", "character name", "copyright name", "company name"],
         "phrases": ["watermark", "watermarks", "signature", "artist name", "web address"]},
        {"id": "labels", "name": "Labels about the picture, not in it", "on": "all",
         "why": "they say what kind of post it was, not what the image shows",
         "tags": ["animification", "parody", "fanart", "derivative work", "alternate costume", "alternate hairstyle",
                  "alternate hair length", "alternate hair color", "commentary*", "*request", "translated", "*translation",
                  "official alternate costume", "adapted costume", "genderswap*", "cosplay", "virtual youtuber"],
         "phrases": []},
        {"id": "style", "name": "Style and medium", "on": [],
         "why": "for a style LoRA, the style is what the trigger learns, so the words must not name it",
         "tags": ["halftone", "halftone background", "screentone", "dithering", "crosshatching", "hatching (texture)",
                  "linear hatching", "anime coloring", "impasto", "soft shading", "hard shading", "outline", "* outline"],
         "tag_groups": ["style"],
         "phrases": ["halftone", "screentone", "cel shading", "cel-shaded", "line work", "linework", "lineart",
                     "brushstrokes", "brush strokes", "art style", "hatching", "cross-hatching", "crosshatching"]},
        {"id": "camera", "name": "Camera and lighting terms", "on": [],
         "why": "for sets of flat illustrations, where these are almost always made up",
         "tags": ["depth of field", "blurry background", "blurry foreground", "bokeh", "lens flare", "chromatic aberration",
                  "film grain", "motion blur"],
         "phrases": ["depth of field", "bokeh", "color temperature", "soft shadows", "studio lighting", "frontal lighting",
                     "diffuse lighting", "diffused lighting", "even lighting", "evenly lit", "flat lighting"]},
        {"id": "praise", "name": "Praise and quality words", "on": "all",
         "why": "they describe an opinion, not the image",
         "tags": ["masterpiece", "best quality", "high quality", "highres", "absurdres", "incredibly absurdres", "lowres",
                  "official art", "game cg"],
         "phrases": ["masterpiece", "best quality", "high quality", "stunning", "breathtaking", "beautifully"]},
        {"id": "text", "name": "Text and speech bubbles", "on": [],
         "why": "these are in the image, so leave this off unless you have removed all text",
         "tags": ["english text", "* text", "speech bubble", "thought bubble", "text focus", "sound effects"],
         "phrases": []},
    ],
    "tag_map": {
        # <color>_<attribute> tags are checked against the words near these nouns.
        "attributes": {
            "hair": {"field": "appearance", "nouns": ["hair", "ponytail", "twintails", "braid", "braids", "bangs"]},
            "eyes": {"field": "appearance", "nouns": ["eyes", "eye"]},
            "skin": {"field": "appearance", "nouns": ["skin"]},
            "shirt": {"field": "clothing", "nouns": ["shirt", "t-shirt", "blouse"]},
            "dress": {"field": "clothing", "nouns": ["dress", "gown"]},
            "skirt": {"field": "clothing", "nouns": ["skirt"]},
            "jacket": {"field": "clothing", "nouns": ["jacket", "coat", "blazer"]},
            "coat": {"field": "clothing", "nouns": ["coat", "jacket"]},
            "sweater": {"field": "clothing", "nouns": ["sweater", "jumper", "cardigan"]},
            "hoodie": {"field": "clothing", "nouns": ["hoodie"]},
            "pants": {"field": "clothing", "nouns": ["pants", "trousers", "jeans"]},
            "shorts": {"field": "clothing", "nouns": ["shorts"]},
            "thighhighs": {"field": "clothing", "nouns": ["thighhighs", "thigh-highs", "stockings", "socks"]},
            "pantyhose": {"field": "clothing", "nouns": ["pantyhose", "tights"]},
            "gloves": {"field": "clothing", "nouns": ["gloves", "glove"]},
            "footwear": {"field": "clothing", "nouns": ["shoes", "boots", "sneakers", "heels", "sandals"]},
            "headwear": {"field": "clothing", "nouns": ["hat", "cap", "beret", "hood"]},
            "scarf": {"field": "clothing", "nouns": ["scarf"]},
            "ribbon": {"field": "clothing", "nouns": ["ribbon"]},
            "bow": {"field": "clothing", "nouns": ["bow", "bowtie"]},
            "necktie": {"field": "clothing", "nouns": ["tie", "necktie"]},
            "bikini": {"field": "clothing", "nouns": ["bikini"]},
            "swimsuit": {"field": "clothing", "nouns": ["swimsuit"]},
            "kimono": {"field": "clothing", "nouns": ["kimono", "yukata"]},
            "legwear": {"field": "clothing", "nouns": ["stockings", "socks", "tights", "leggings", "thighhighs", "thigh-highs"]},
            "socks": {"field": "clothing", "nouns": ["socks", "sock"]},
            "cape": {"field": "clothing", "nouns": ["cape", "cloak"]},
            "vest": {"field": "clothing", "nouns": ["vest", "waistcoat"]},
            "apron": {"field": "clothing", "nouns": ["apron"]},
            "leotard": {"field": "clothing", "nouns": ["leotard"]},
            "bodysuit": {"field": "clothing", "nouns": ["bodysuit", "jumpsuit"]},
            "hairband": {"field": "clothing", "nouns": ["hairband", "headband"]},
            "nails": {"field": "appearance", "nouns": ["nails", "fingernails"]},
            "lips": {"field": "appearance", "nouns": ["lips", "lipstick"]},
            "fur": {"field": "appearance", "nouns": ["fur"]},
            "wings": {"field": "appearance", "nouns": ["wings", "wing"]},
            "tail": {"field": "appearance", "nouns": ["tail"]},
            "horns": {"field": "appearance", "nouns": ["horns", "horn"]},
            "background": {"field": "setting", "nouns": ["background", "backdrop"]},
        },
        # Things that cannot both be true. Each set is a list of choices; a choice has the tags that mean it
        # and the wordings a field would use for it. A clash is a tag from one choice while the field uses
        # only another choice's wording. "per_person" sets are skipped when the tags show several people,
        # since one may be sitting while another stands.
        "opposites": [
            {"name": "hair length", "field": "appearance", "per_person": True, "choices": [
                {"tags": ["short_hair", "very_short_hair"], "says": ["short hair", "short-haired", "cropped hair", "bob cut", "pixie cut"]},
                {"tags": ["long_hair", "very_long_hair", "absurdly_long_hair"], "says": ["long hair", "long-haired", "waist-length hair", "hip-length hair", "floor-length hair"]}]},
            {"name": "pose", "field": "action", "per_person": True, "choices": [
                {"tags": ["sitting", "seiza", "wariza", "indian_style"], "says": ["sitting", "sits", "seated", "sat"]},
                {"tags": ["standing"], "says": ["standing", "stands"]},
                {"tags": ["lying", "on_back", "on_stomach", "on_side"], "says": ["lying", "lies", "reclining", "reclines"]},
                {"tags": ["kneeling"], "says": ["kneeling", "kneels"]}]},
            {"name": "eyes", "field": "expression", "per_person": True, "choices": [
                {"tags": ["closed_eyes"], "says": ["eyes closed", "closed eyes", "eyes are closed", "eyes shut"]},
                {"tags": ["looking_at_viewer"], "says": ["looking at the viewer", "looks at the viewer", "looking at the camera",
                                                         "looks at the camera", "looking directly", "eye contact"]}]},
            {"name": "mouth", "field": "expression", "per_person": True, "choices": [
                {"tags": ["closed_mouth"], "says": ["mouth closed", "closed mouth", "lips closed", "lips pressed"]},
                {"tags": ["open_mouth"], "says": ["mouth open", "open mouth", "mouth is open", "mouth wide open"]}]},
            {"name": "framing", "field": "camera", "choices": [
                {"tags": ["full_body"], "says": ["full body", "full-body", "head to toe"]},
                {"tags": ["upper_body"], "says": ["upper body", "upper-body", "waist up", "from the waist up", "bust shot"]},
                {"tags": ["cowboy_shot"], "says": ["cowboy shot", "thighs up", "from the thighs up", "knees up"]},
                {"tags": ["portrait", "close-up"], "says": ["close-up", "closeup", "close up", "headshot", "head shot"]}]},
            {"name": "height of view", "field": "camera", "choices": [
                {"tags": ["from_above"], "says": ["from above", "high angle", "bird's-eye", "birds-eye", "overhead"]},
                {"tags": ["from_below"], "says": ["from below", "low angle", "worm's-eye"]}]},
            {"name": "side of view", "field": "camera", "choices": [
                {"tags": ["from_behind"], "says": ["from behind", "back view", "rear view", "seen from the back"]},
                {"tags": ["straight-on"], "says": ["from the front", "front view", "straight on", "straight-on", "head-on"]}]},
            {"name": "place", "field": "setting", "choices": [
                {"tags": ["indoors"], "says": ["indoors", "indoor", "interior"]},
                {"tags": ["outdoors"], "says": ["outdoors", "outdoor", "outside"]}]},
            {"name": "time of day", "field": "lighting", "choices": [
                {"tags": ["day", "blue_sky"], "says": ["daylight", "daytime", "midday", "noon", "sunlit", "sunny"]},
                {"tags": ["night", "night_sky", "starry_sky"], "says": ["night", "nighttime", "moonlight", "moonlit", "starlight"]}]},
            {"name": "color", "field": "style", "choices": [
                {"tags": ["monochrome", "greyscale"], "says": ["monochrome", "grayscale", "black and white", "black-and-white"]},
                {"tags": [], "says": ["full color", "full-color", "colorful", "vivid colors", "brightly colored"]}]},
        ],
        # A tag for a thing, while a field says in so many words that the thing is not there ("no hat").
        # Tags that are themselves about absence or are too general to check this way are left out.
        "absence_skip": ["solo", "no_humans", "simple_background", "white_background", "transparent_background",
                         "text", "signature", "background"],
        "people_tag": "no_humans",
        "attributes_version": 2,
        # Which field a tag most likely belongs to, so the captioner is shown its tags sorted. The first
        # entry with a matching pattern wins; * stands for anything. A tag that matches nothing goes under "Other".
        "tag_groups": [
            {"field": "subjects", "patterns": ["1girl", "1boy", "1other", "?girls", "?boys", "6+girls", "6+boys", "multiple_*", "solo",
                                               "solo_focus", "no_humans", "cat", "dog", "bird", "horse", "fish", "rabbit", "fox", "dragon",
                                               "animal", "robot", "monster", "creature"]},
            {"field": "quality", "patterns": ["watermark", "signature", "artist_name", "web_address", "jpeg_artifacts", "border", "*_border",
                                              "letterboxed", "pillarboxed", "blurry", "lowres", "scan*", "dated", "username", "logo"]},
            {"field": "style", "patterns": ["monochrome", "greyscale", "sketch", "lineart", "traditional_media", "*_(medium)", "pixel_art",
                                            "chibi", "realistic", "flat_color", "painterly", "comic", "4koma", "spot_color", "limited_palette",
                                            "sepia", "cel_shading", "3d", "photo*", "official_art", "retro_artstyle", "*_style"]},
            {"field": "text", "patterns": ["*_text", "text_focus", "speech_bubble", "thought_bubble", "sound_effects", "character_name", "copyright_name"]},
            {"field": "camera", "patterns": ["full_body", "upper_body", "lower_body", "cowboy_shot", "portrait", "close-up", "from_*", "dutch_angle",
                                             "pov", "profile", "straight-on", "wide_shot", "very_wide_shot", "*_focus", "depth_of_field",
                                             "fisheye", "perspective", "foreshortening", "cropped_*", "out_of_frame", "head_out_of_frame"]},
            {"field": "lighting", "patterns": ["day", "night", "sunset", "sunrise", "twilight", "dusk", "dawn", "evening", "sunlight", "moonlight",
                                               "backlighting", "sidelighting", "lens_flare", "light_rays", "shadow", "dappled_sunlight",
                                               "dark", "glowing", "*_lighting", "rain", "snowing", "fog", "sunbeam"]},
            {"field": "setting", "patterns": ["indoors", "outdoors", "*_background", "background", "sky", "*_sky", "cloud", "clouds", "cloudy_sky",
                                              "tree", "grass", "forest", "nature", "mountain", "water", "ocean", "sea", "beach", "river", "lake",
                                              "field", "garden", "city", "cityscape", "street", "building", "house", "room", "bedroom",
                                              "kitchen", "classroom", "library", "window", "door", "wall", "floor", "bed", "chair", "table",
                                              "desk", "couch", "fence", "bridge", "road", "stairs", "snow", "moon", "sun", "star_(sky)",
                                              "scenery", "landscape", "ruins", "castle", "shrine", "train*", "plant", "potted_plant", "bush"]},
            {"field": "expression", "patterns": ["smile", "grin", "blush", "frown", "open_mouth", "closed_mouth", "closed_eyes", "one_eye_closed",
                                                 "half-closed_eyes", "looking_*", "expressionless", "tears", "crying", "angry", "sad", "happy",
                                                 "surprised", "embarrassed", "tongue", "tongue_out", "teeth", "fang", "fangs", "pout", "smirk",
                                                 "light_smile", "laughing", ":d", ":o", ":3", ";)", "^_^", ">_<", "parted_lips", "eye_contact",
                                                 "serious", "nervous", "sleepy", "wince", "sweat", "sweatdrop"]},
            {"field": "action", "patterns": ["sitting", "standing", "lying", "on_back", "on_side", "on_stomach", "kneeling", "squatting", "walking",
                                             "running", "jumping", "leaning*", "holding", "holding_*", "arm_*", "arms_*", "hand_*", "hands_*",
                                             "leg_*", "legs_*", "pointing", "waving", "reaching", "eating", "drinking", "reading", "writing",
                                             "sleeping", "dancing", "flying", "floating", "fighting", "hug", "hugging", "carrying", "riding",
                                             "playing_*", "crossed_arms", "crossed_legs", "outstretched_*", "v", "peace_sign", "salute",
                                             "stretching", "seiza", "wariza", "indian_style", "head_tilt", "*_pose", "wading", "swimming"]},
            {"field": "clothing", "patterns": ["hair_ornament", "hair_ribbon", "hair_bow", "hair_flower", "hairclip", "hairband", "hairpin", "scrunchie",
                                               "*_shirt", "shirt", "*_dress", "dress", "*_skirt", "skirt", "*_jacket", "jacket", "*_coat", "coat",
                                               "*_pants", "pants", "*_shorts", "shorts", "*_hat", "hat", "*_gloves", "gloves", "*_boots", "boots",
                                               "*_shoes", "shoes", "*_footwear", "*_socks", "socks", "*_legwear", "thighhighs", "pantyhose",
                                               "kneehighs", "*_ribbon", "ribbon", "*_bow", "bow", "bowtie", "*_bowtie", "*_scarf", "scarf",
                                               "*_necktie", "necktie", "*_uniform", "uniform", "serafuku", "kimono", "*_kimono", "yukata",
                                               "*_sweater", "sweater", "hoodie", "*_hoodie", "cardigan", "*_cardigan", "vest", "*_vest", "cape",
                                               "*_cape", "cloak", "armor", "*_armor", "apron", "*_apron", "glasses", "*_glasses", "sunglasses",
                                               "jewelry", "earrings", "necklace", "bracelet", "ring", "choker", "*_choker", "collar", "*_collar",
                                               "belt", "*_belt", "bag", "backpack", "*_sleeves", "sleeveless", "hood", "hood_up", "hood_down",
                                               "mask", "*_mask", "headphones", "crown", "tiara", "helmet", "beret", "*_headwear", "sandals",
                                               "sneakers", "barefoot", "suit", "*_suit", "robe", "overalls", "leotard", "bodysuit", "swimsuit",
                                               "*_swimsuit", "frills", "lace", "*_trim", "buttons", "zipper", "pocket", "tattoo", "nail_polish"]},
            {"field": "appearance", "patterns": ["*_hair", "hair_*", "*_eyes", "*_eyebrows", "eyelashes", "*_skin", "*_ears", "animal_ears",
                                                 "*_tail", "tail", "*_horns", "horns", "*_wings", "wings", "bangs", "*_bangs", "ponytail",
                                                 "*_ponytail", "twintails", "*_twintails", "braid", "*_braid", "twin_braids", "ahoge", "hair_bun",
                                                 "double_bun", "sidelocks", "freckles", "mole", "mole_*", "beard", "mustache", "facial_hair",
                                                 "scar", "*_scar", "muscular", "*_nails", "*_lips", "makeup", "lipstick", "eyeshadow", "heterochromia",
                                                 "pointy_ears", "elf", "halo", "aged_*", "child", "old", "tall", "petite", "pale_skin", "tan", "dark_skin"]},
        ],
        # Booru color words that are not in the colors list under the same spelling.
        "color_aliases": {"blonde": "yellow", "grey": "gray", "silver": "gray", "aqua": "aqua", "light_brown": "brown",
                           "dark_blue": "blue", "light_blue": "blue", "dark_green": "green", "light_purple": "purple"},
        # Count tags are checked against number words in the Subjects field.
        "counts": {
            "solo": {"noun": "people", "count": 1},
            "1girl": {"noun": "girl", "count": 1}, "2girls": {"noun": "girl", "count": 2},
            "3girls": {"noun": "girl", "count": 3}, "4girls": {"noun": "girl", "count": 4},
            "1boy": {"noun": "boy", "count": 1}, "2boys": {"noun": "boy", "count": 2},
            "3boys": {"noun": "boy", "count": 3},
        },
        "count_field": "subjects",
        "count_nouns": {
            "girl": ["girl", "girls", "woman", "women", "female", "females", "lady", "ladies"],
            "boy": ["boy", "boys", "man", "men", "male", "males", "guy", "guys"],
            "people": ["people", "persons", "figures", "characters", "girls", "boys", "women", "men"],
        },
    },
}


def load_wordlists() -> dict[str, Any]:
    saved = load_json("wordlists.json", None)
    if not isinstance(saved, dict) or "categories" not in saved or "tag_map" not in saved:
        return copy.deepcopy(DEFAULT_WORDLISTS)
    # Lists saved before the app switched to American spelling.
    if "colours" in saved["categories"]:
        saved["categories"]["colors"] = saved["categories"].pop("colours")
    if "colour_aliases" in saved["tag_map"]:
        saved["tag_map"]["color_aliases"] = saved["tag_map"].pop("colour_aliases")
    # Lists saved before Flavor Clash was widened get the new parts. Entries already there are left as they are.
    default = DEFAULT_WORDLISTS["tag_map"]
    for key in ("opposites", "absence_skip", "people_tag", "tag_groups"):
        if key not in saved["tag_map"]:
            saved["tag_map"][key] = copy.deepcopy(default[key])
    # Lists saved before the Leave-Out Jars (leave-out presets) came over from the first design get them.
    if "leave_out" not in saved:
        saved["leave_out"] = copy.deepcopy(DEFAULT_WORDLISTS["leave_out"])
    if saved["tag_map"].get("attributes_version", 1) < 2:
        for name, spec in default["attributes"].items():
            saved["tag_map"].setdefault("attributes", {}).setdefault(name, copy.deepcopy(spec))
        saved["tag_map"]["attributes_version"] = 2
    return saved


def save_wordlists(wordlists: dict[str, Any]) -> None:
    save_json("wordlists.json", wordlists)


def word_index(wordlists: dict[str, Any]) -> dict[str, tuple[str, int]]:
    """word -> (category, group number)."""
    index: dict[str, tuple[str, int]] = {}
    for category, groups in (wordlists.get("categories") or {}).items():
        for number, group in enumerate(groups):
            for word in group:
                index.setdefault(str(word).lower(), (category, number))
    return index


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
    groups = (wordlists.get("tag_map") or {}).get("tag_groups") or []
    patterns: list[str] = []
    for preset in presets_for(wordlists, ds):
        if not preset["active"]:
            continue
        patterns += list(preset.get("tags") or [])
        for field in preset.get("tag_groups") or []:
            patterns += [p for group in groups if group.get("field") == field for p in group.get("patterns") or []]
    return list(dict.fromkeys(patterns))


def leave_out_phrases(wordlists: dict[str, Any], ds: dict[str, Any]) -> list[str]:
    """Words the ticked presets, and the dataset's own list, keep out of the descriptions."""
    phrases = [p for preset in presets_for(wordlists, ds) if preset["active"] for p in preset.get("phrases") or []]
    own = [p.strip() for p in str(ds.get("caption_never") or "").replace("\n", ",").split(",") if p.strip()]
    return list(dict.fromkeys(phrases + own))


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
