"""The hybrid tagging system, beside the tagger and the tag check (owner, 8 December 2026).

Three taggers of different families read each image: PixAI Tagger v1.0 (the anchor), WD EVA02 2026 Canary (recall)
and AnimeTimm ConvNeXtV2 Huge (the counterweight, a different backbone). Code sorts their tags by how many
taggers agree, and the model on the model server audits only the ones that are not agreed on.

Two versions were tried. Version A ("hybrid-a": balanced thresholds, no weak-tag rule) was retired on 9 December
after three rounds of tests; reviews and tests made with it still open. What is left is version B:

- **Hybrid B** ("hybrid-b"): loose thresholds; weak lone tags are dropped by code; tags that cannot all be true
  go to the model as a pick-the-right-one question; one audit request with sections; the camera viewpoint and
  the shot framing are picked from fixed menus; tags that depended on a removed thing go with it.

What stays as everywhere in the app:

- Each tagger records how sure it was of every tag once (from 5% up), so both versions, and any change of
  thresholds, are worked out from one run of the taggers.
- One model request per image, with only that image's tags, its hint and the dataset hint. The hints are true:
  a tag they state is never sent for removal.
- The trigger word is never sent, and stays. The dataset's never list and Leave-Out Jars apply.
- The result is stored as a tag review like the tag check's (KEEP, REMOVE, ADD), so Label Maker's review, tag
  notes, hand edits and "Save to the tag files" work on it unchanged. Nothing reaches a tag file until the owner
  saves. A tag dropped as weak is listed with the review and can be added back by hand.
- No request is retried. A reply that is not the JSON asked for keeps every tag and marks the image.

The taggers are PyTorch models, so they need the optional install: `uv sync --extra taggers`.
"""

from __future__ import annotations

import asyncio
import csv
import fnmatch
import importlib.util
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from PIL import Image

from .client import ModelClient, ModelServerError, image_part, text_part
from .config import data_dir, model_settings, requests_at_once
from .dataset import Project
from .imaging import prepare_data_url, upright_filled
from .recipes import audit_recipe
from .tagger import tag_rules, tidy
from . import tagcheck
from .tagcheck import same

logger = logging.getLogger(__name__)
PROMPTS = Path(__file__).parent / "prompts"
AUDIT_B = (PROMPTS / "audit_b.txt").read_text(encoding="utf-8").strip()

SYSTEMS = {"hybrid-b": "Hybrid B (three taggers vote; weak lone tags dropped by code; the model audits the rest)"}
RETIRED = {"hybrid-a": "Hybrid A (retired)"}          # reviews and tests made with it still open and say so
MODELS = ("pixai", "canary", "convnext")
NAMES = {"pixai": "PixAI", "canary": "Canary", "convnext": "ConvNeXtV2"}
REPOS = {"pixai": "pixai-labs/pixai-tagger-v1.0", "canary": "ashen-sensored/wd-eva02-tagger-2026-canary",
         "convnext": "animetimm/convnextv2_huge.dbv4-full"}
ABOUT = {"pixai": "the anchor, 1008 pixels; also gives artists, series and characters",
         "canary": "the deepest recall on hands, clothing and poses",
         "convnext": "a different backbone from the other two, so its agreement counts for more"}
STORE_FLOOR = 0.05           # every tag a tagger gave this much or more is recorded
STORE_MOST = 400             # per tagger and image
META = ("character", "copyright", "style", "meta", "rating")

# The thresholds, from the owner's specification: the middle of each range it gives. Every one can be changed
# in Label Maker (Tags), and each run keeps a copy of the values it used.
# The Canary's character thresholds are not in the specification (it took characters from PixAI and ConvNeXtV2
# only); the owner asked for them on 8 December. A starts at the Canary's own published threshold.
DEFAULTS: dict[str, float] = {
    # The character and series thresholds were raised after round 2: every wrong name PixAI gave was at 0.47 or
    # under, every right one at 0.69 or over.
    # Version B's general thresholds were moved halfway toward A's after round 1 (were 0.13, 0.28, 0.18).
    "b.pixai.general": 0.15, "b.pixai.character": 0.55, "b.canary.general": 0.34, "b.canary.character": 0.80,
    "b.convnext.general": 0.22, "b.convnext.character": 0.50,
    # A character or series name is kept by code when two taggers name it, or one is at least this sure.
    "sure.character": 0.80, "sure.copyright": 0.80,
    # v4: a tag is kept without the model only when all three taggers vote for it and each is at least this sure.
    # Two votes with ConvNeXtV2, and three modest ones, are sent to the model under "keep unless contradicted".
    "keep_floor": 0.45,
    # PixAI's own thresholds for the tags that are kept without a vote.
    "pixai.style": 0.15, "pixai.copyright": 0.55, "pixai.meta": 0.17, "pixai.rating": 0.41,
    # Version B: all three taggers at or above this agree, even below their own thresholds.
    "b.consensus": 0.20,
    # Version B: a tag only one tagger voted for is dropped when it scored below this there, and the other two
    # gave it less than "b.others".
    # Raised after round 2, when the general thresholds had caught up with them and the rule dropped almost nothing.
    "b.weak.pixai": 0.22, "b.weak.canary": 0.44, "b.weak.convnext": 0.30, "b.others": 0.05,
}
# The audit's own model settings (round 2: at 0.4 and 4096 the model went over the same tags two or three times
# and sometimes talked itself out of a right answer). They apply to the hybrid audit only; captions, the Classic
# tag check and tag notes keep the Candy Shop's settings.
# v4 (speed set aside): the audit is asked three times and the majority decides, so the temperature is a little
# higher to make the three differ, and the thinking room is back at 4096 because the candidate lists are longer.
# Thinking room 8192 and temperature 0.3 since 9 December: on images with 60 to 85 candidates the audit used all
# 4096 tokens thinking and lost one or two of its three votes, and 0.3 breaks the loops low temperatures fall into.
AUDIT_DEFAULTS = {"audit_temperature": 0.3, "audit_thinking": 8192, "audit_votes": 3}
AUDIT_RANGE = {"audit_temperature": (0.0, 2.0, "The audit's temperature"), "audit_thinking": (256, 32000, "The audit's thinking room"),
               "audit_votes": (1, 5, "How many times the audit is asked")}
# Switches. gate: the tighter keep rule above. rescue: a tag your hint states that no tagger was sure of is sent
# to the model as a candidate. gaze_menu: gaze tags are picked from a menu, like the viewpoint and the framing.
FLAGS = {"gate": True, "rescue": True, "gaze_menu": True, "collapse": True}
# Parent and child tags (9 December). The taggers give whole chains: sweater, grey sweater, vest, grey vest, sweater
# vest, grey sweater vest. After the audit, code drops a shorter tag that a kept longer tag covers. The rule sees
# only tags that end in the same word; this list holds the pairs where the specific tag uses another word.
COLLAPSE_LIST = """sweater vest -> sweater
miniskirt -> skirt
fox ears / cat ears / rabbit ears -> animal ears
mary janes / loafers / sneakers / boots -> shoes
tabi -> socks
hakama skirt -> hakama
game boy -> handheld game console
hood up / hood down -> hood
jacket on shoulders -> jacket
coat on shoulders -> coat
sleeves rolled up / sleeves pushed up / sleeves past wrists / sleeves past fingers -> sleeves"""
# A tag with one of these words says what is done with a thing or where it is, so it never stands in for the thing:
# "holding wand" does not drop "wand", "arms behind back" does not drop "back".
ACTION_WORDS = frozenset("holding on in behind over under wearing between against around at with from to into through above "
                         "below beside near removing adjusting grabbing pulling lifting carrying covering touching".split())


def collapse_pairs(text: str) -> list[tuple[list[str], list[str]]]:
    """The owner's list as (specific tag's words, general tag's words). A line reads "sweater vest -> sweater";
    several specific tags share a line with " / "."""
    out = []
    for line in (text or "").splitlines():
        left, arrow, right = line.partition("->")
        general = same(right).split()
        if not arrow or not general:
            continue
        out += [(words, general) for words in (same(part).split() for part in left.split("/")) if words]
    return out


def collapse(tags: list[str], pairs: list[tuple[list[str], list[str]]] | None = None) -> dict[str, str]:
    """{a tag to drop: the kept tag that covers it}. A shorter tag is covered when a longer one ends in the same
    word and holds every other word of the shorter one, anywhere ("grey vest" by "grey sweater vest"); or, through
    the owner's list, when the longer one ends in a listed specific tag and the shorter one ends in its general tag
    ("grey sweater" by "grey sweater vest", "animal ears" by "fox ears"). Names with brackets are left alone."""
    words = {tag: same(tag).split() for tag in tags if "(" not in tag}
    out: dict[str, str] = {}
    for short, ws in words.items():
        if not ws:
            continue
        best = ""
        for long, wl in words.items():
            if long == short:
                continue
            # The automatic rule never lets a tag with an action or place word stand in for the thing. A pair on
            # the owner's list is a deliberate choice, so it applies all the same ("jacket on shoulders -> jacket").
            covers = not (ACTION_WORDS & set(wl)) and len(wl) > len(ws) and wl[-1] == ws[-1] and set(ws[:-1]) <= set(wl)
            for specific, general in pairs or ():
                if covers:
                    break
                if wl[-len(specific):] == specific and ws[-len(general):] == general and wl != ws \
                        and set(ws[:-len(general)]) <= set(wl):
                    covers = True
            if covers and (not best or len(wl) > len(words[best])):
                best = long
        if best:
            out[short] = best
    # A tag that is itself dropped still covers what it covered; what matters is that something kept covers each.
    return out


def collapse_again(record: dict[str, Any], pairs: list[tuple[list[str], list[str]]], held: list[str] | tuple[str, ...] = ()) -> tuple[dict[str, Any], dict[str, str]]:
    """The collapse run once more on a reviewed list, after the owner's edits, mass adds and replacements brought in
    tags that cover others ("hood up" beside "hood"). Asked for by the owner, on the images shown; it is the same
    rule the audit's collapse uses and it goes round once. A dropped tag is taken out the way a click would take it
    out, and remembered in the record's `collapsed` part, so the review lists it with the collapsed tags and one
    click puts it back. A tag the owner put back after a collapse, here or earlier, is left alone.
    Returns the record and {dropped tag: the tag that covers it}."""
    keys = {same(t) for t in held} | {same(t) for t in record.get("held") or []}
    hand = record.get("hand") or {}
    stays = {same(t) for t in hand.get("keep") or []} | set(record.get("collapsed") or {}) | keys
    final = tagcheck.final_tags(record, (), held)
    dropped = {short: long for short, long in collapse(final, pairs).items() if same(short) not in stays}
    if not dropped:
        return record, {}
    record = dict(record)
    for short in dropped:
        record = tagcheck.hand_edit(record, "out", short, held)
        if same(short) not in {same(t) for t in (record.get("hand") or {}).get("drop") or []}:
            # A mass tag or one typed by hand simply went; keep it findable in the collapsed row all the same.
            record["hand"] = {**record["hand"], "drop": list(record["hand"].get("drop") or []) + [short]}
    record["collapsed"] = {**(record.get("collapsed") or {}), **{same(short): long for short, long in dropped.items()}}
    return record, dropped


GAZE_MENU = ["looking at viewer", "looking ahead", "looking away", "looking to the side", "looking back", "looking down",
             "looking up", "looking at another", "looking at object"]
# Gaze tags are wrong often enough that two taggers agreeing is not enough: they go to the model unless all three vote.
GAZE = ("looking at viewer", "looking away", "looking to the side", "looking back", "looking down", "looking up",
        "looking ahead", "looking afar", "looking at another", "eye contact")
_GAZE_WORDS = re.compile(r"\b(?:viewer|look|looks|looking|gaze|gazes|gazing|stare|stares|staring|glance|glances|eye contact)\b", re.I)
# Names and metadata kept without a vote. Artists ("style") and the rating are left out since 9 December: neither is
# something to train on. A saved choice stands.
KEEP_META_DEFAULT = ["character", "copyright", "meta"]
# A saved value that is still an old starting value moves to the new one. (Only changed values are saved now;
# settings saved before 9 December hold every value.)
MOVED_DEFAULTS = {"b.pixai.general": (0.13,), "b.canary.general": (0.28,), "b.convnext.general": (0.18,),
                  "b.pixai.character": (0.25,), "b.canary.character": (0.50,), "b.convnext.character": (0.35,),
                  "pixai.copyright": (0.24,), "b.consensus": (0.15,),
                  "b.weak.pixai": (0.20,), "b.weak.canary": (0.35,), "b.weak.convnext": (0.25,)}

# Version B's menus: the model picks from these and nothing else.
VIEWPOINTS = ["straight-on", "from above", "from below", "from side", "from behind", "dutch angle", "pov",
              "bird's-eye view", "worm's-eye view"]
FRAMINGS = ["close-up", "portrait", "upper body", "cowboy shot", "feet out of frame", "full body", "wide shot"]

# Version B: lone weak tags of these kinds are still sent to the model, because taggers are weakest on them
# (hands, what is held, the camera, props and scenes). * stands for anything. A starting list.
PROTECTED = ["holding *", "hand on *", "hands on *", "hand in *", "hands in *", "hand up", "hands up", "arm up", "arms up",
             "arm *", "arms *", "* pose", "pointing*", "reaching*", "waving", "v", "peace sign", "thumbs up", "clenched hand*",
             "own hands *", "finger *", "fingers *", "index finger raised", "from *", "pov*", "dutch angle", "straight-on",
             "* view", "close-up", "portrait", "upper body", "cowboy shot", "full body", "wide shot", "* out of frame",
             "sitting*", "standing*", "kneeling", "lying", "on back", "on side", "on stomach", "squatting", "leaning *",
             "looking *", "indoors", "outdoors", "* background", "night", "day", "sunset", "underwater", "* (object)"]

COLORS = ("aqua", "black", "blonde", "blue", "brown", "green", "grey", "gray", "orange", "pink", "purple", "red", "silver",
          "white", "yellow", "light blue", "light brown", "light green", "light purple", "dark blue", "dark green",
          "platinum blonde", "amber", "violet")
HAIR_LENGTHS = ("very short hair", "short hair", "medium hair", "long hair", "very long hair", "absurdly long hair")
_EYES = re.compile(rf"^(?:{'|'.join(COLORS)}) eyes$")
_HAIR = re.compile(rf"^(?:{'|'.join(COLORS)}) hair$")


class MultiTagError(Exception):
    """The hybrid taggers cannot run. The message says why, in plain words."""


# -- settings ------------------------------------------------------------------------------------

def config(app_settings: dict[str, Any]) -> dict[str, Any]:
    """The thresholds in force: the defaults with the owner's changes over them, and which metadata is kept."""
    saved = app_settings.get("hybrid") or {}
    moved = {} if saved.get("_v") else MOVED_DEFAULTS          # "_v" marks settings saved as changes only
    values: dict[str, Any] = {key: float(saved[key]) if isinstance(saved.get(key), (int, float)) and saved[key] not in moved.get(key, ()) else default
                              for key, default in DEFAULTS.items()}
    for key, default in AUDIT_DEFAULTS.items():
        low, high, _ = AUDIT_RANGE[key]
        value = saved.get(key)
        values[key] = type(default)(min(high, max(low, value))) if isinstance(value, (int, float)) and not isinstance(value, bool) else default
    for key, default in FLAGS.items():
        values[key] = saved[key] if isinstance(saved.get(key), bool) else default
    values["collapse_list"] = saved["collapse_list"] if isinstance(saved.get("collapse_list"), str) else COLLAPSE_LIST
    keep = saved.get("keep_meta")
    values["keep_meta"] = [k for k in keep if k in META] if isinstance(keep, list) else list(KEEP_META_DEFAULT)
    return values


def check_config(change: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    """The owner's change to the thresholds, each number checked. Returns the whole saved setting."""
    out = {key: now[key] for key in (*DEFAULTS, *AUDIT_DEFAULTS, *FLAGS, "collapse_list")} | {"keep_meta": list(now["keep_meta"])}
    for key, value in (change or {}).items():
        if key == "keep_meta":
            out[key] = [k for k in value if k in META] if isinstance(value, list) else out[key]
        elif key in FLAGS:
            out[key] = bool(value)
        elif key == "collapse_list":
            lines = [" ".join(line.split()) for line in str(value or "").replace("\r\n", "\n").splitlines() if line.strip()]
            wrong = [line for line in lines if "->" not in line or not same(line.partition("->")[0]) or not same(line.partition("->")[2])]
            if wrong:
                raise MultiTagError(f"Each line of the collapse list reads \"specific tag -> general tag\". This one does not: {wrong[0]}")
            out[key] = "\n".join(lines)
        elif key in AUDIT_DEFAULTS:
            low, high, what = AUDIT_RANGE[key]
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise MultiTagError(f"{what} must be a number from {low} to {high}.")
            if not low <= number <= high:
                raise MultiTagError(f"{what} must be a number from {low} to {high}.")
            out[key] = int(number) if key in ("audit_thinking", "audit_votes") else round(number, 2)
        elif key in DEFAULTS:
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise MultiTagError(f"{key} must be a number from 0.01 to 0.99.")
            if not 0.01 <= number <= 0.99:
                raise MultiTagError(f"{key} must be a number from 0.01 to 0.99.")
            out[key] = round(number, 3)
    return out


# -- the taggers ---------------------------------------------------------------------------------

def _need(package: str) -> None:
    if importlib.util.find_spec(package) is None:
        raise MultiTagError("The hybrid taggers need PyTorch, which is an extra install. Close the app, run "
                            "install-taggers.bat in the app folder (on Linux or a Mac: `uv sync --extra taggers`), and start it again.")


def _folder(key: str) -> Path:
    return data_dir() / "taggers" / REPOS[key].replace("/", "--")


def _fetch(key: str, files: list[str] | None, token: str) -> Path:
    """Download one tagger the first time. `files` None takes the whole repository."""
    folder = _folder(key)
    try:
        from huggingface_hub import hf_hub_download, snapshot_download

        folder.mkdir(parents=True, exist_ok=True)
        if files is None:
            if not (folder / "config.json").is_file():
                snapshot_download(REPOS[key], local_dir=str(folder), token=token or None)
        else:
            for name in files:
                if not (folder / name).is_file():
                    hf_hub_download(REPOS[key], name, local_dir=str(folder), token=token or None)
    except Exception as exc:  # noqa: BLE001 - offline, blocked, gated, or the repository moved
        logger.warning("Download of %s failed: %s", REPOS[key], exc)
        gated = type(exc).__name__ in ("GatedRepoError", "RepositoryNotFoundError") or "401" in str(exc) or "403" in str(exc)
        if gated:
            raise MultiTagError(
                f"Hugging Face would not hand over {REPOS[key]}. It asks you to log in and accept its terms: open "
                f"https://huggingface.co/{REPOS[key]} in a browser, log in, click the button to agree, then make an access "
                "token (Settings, Access Tokens, type Read) and paste it into Candy Shop (Connect), Advanced, "
                "\"Hugging Face token\".") from exc
        raise MultiTagError(f"{NAMES[key]} could not be downloaded from {REPOS[key]} ({type(exc).__name__}). Check the "
                            "internet connection and try again.") from exc
    return folder


# Set when a tagger loads: True when a graphics card was wanted but this PyTorch cannot use one.
no_card = {"seen": False}


def _device(settings: dict[str, Any]) -> str:
    import torch
    no_card["seen"] = settings.get("tagger_device") != "cpu" and not torch.cuda.is_available()

    return "cuda" if settings.get("tagger_device") != "cpu" and torch.cuda.is_available() else "cpu"


WD_CATEGORIES = {0: "general", 1: "style", 3: "copyright", 4: "character", 5: "meta", 9: "rating"}


class TimmTagger:
    """A timm model with a WD-style tag list: the 2026 Canary and AnimeTimm's ConvNeXtV2 Huge.

    Both take the whole picture, scaled to fit and centered on white. The Canary follows the WD taggers it was
    trained from and reads the colors in blue-green-red order; the AnimeTimm model reads red-green-blue."""

    def __init__(self, key: str, settings: dict[str, Any]):
        for package in ("torch", "timm", "safetensors"):
            _need(package)
        import timm
        import torch
        from safetensors.torch import load_file

        folder = _fetch(key, ["config.json", "selected_tags.csv", "model.safetensors"], settings.get("hf_token") or "")
        cfg = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        pre = cfg.get("pretrained_cfg") or {}
        fallback = [0.5, 0.5, 0.5] if key == "canary" else None
        self.mean = list(pre.get("mean") or fallback or [0.485, 0.456, 0.406])
        self.std = list(pre.get("std") or fallback or [0.229, 0.224, 0.225])
        self.size = int((pre.get("input_size") or [3, 448 if key == "canary" else 512, 448 if key == "canary" else 512])[-1])
        self.bgr = key == "canary"
        with open(folder / "selected_tags.csv", newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.names = [tidy(row["name"]) for row in rows]
        self.cats = [WD_CATEGORIES.get(int(row.get("category") or 0), "general") for row in rows]
        self.device = _device(settings)
        try:
            model = timm.create_model(cfg["architecture"], pretrained=False, num_classes=int(cfg.get("num_classes") or len(rows)))
            model.load_state_dict(load_file(str(folder / "model.safetensors")), strict=True)
        except Exception as exc:  # noqa: BLE001 - a damaged or half-downloaded file, or a timm too old for the model
            raise MultiTagError(f"{NAMES[key]} could not be loaded from {folder} ({type(exc).__name__}: {exc}). "
                                "Delete that folder to download it again.") from exc
        self.model = model.to(self.device).eval()
        self.torch = torch
        self.key = key
        self._lock = threading.Lock()

    def vocabulary(self) -> list[str]:
        return [same(name) for name, cat in zip(self.names, self.cats) if cat == "general"]

    def scores(self, image: Image.Image) -> dict[str, tuple[float, str]]:
        import numpy as np

        torch, s = self.torch, self.size
        scale = s / max(image.size)
        small = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.BICUBIC)
        canvas = Image.new("RGB", (s, s), (255, 255, 255))
        canvas.paste(small, ((s - small.width) // 2, (s - small.height) // 2))
        pixels = np.asarray(canvas, dtype=np.float32) / 255.0
        if self.bgr:
            pixels = pixels[:, :, ::-1]
        pixels = (pixels - np.asarray(self.mean, dtype=np.float32)) / np.asarray(self.std, dtype=np.float32)
        batch = torch.from_numpy(np.ascontiguousarray(pixels.transpose(2, 0, 1))).unsqueeze(0).to(self.device)
        with self._lock, torch.inference_mode():
            out = self.model(batch).sigmoid()[0].float().cpu().numpy()
        return {name: (float(score), cat) for name, cat, score in zip(self.names, self.cats, out) if score >= STORE_FLOOR}


class PixAITagger:
    """PixAI Tagger v1.0, run the way its own page shows: through its `tagger` pipeline, which hands back each
    category's tags with their scores."""

    key = "pixai"

    def __init__(self, settings: dict[str, Any]):
        for package in ("torch", "transformers", "timm"):
            _need(package)
        from transformers import AutoImageProcessor, AutoModel, pipeline

        folder = _fetch("pixai", None, settings.get("hf_token") or "")
        self.device = _device(settings)
        try:
            model = AutoModel.from_pretrained(str(folder), trust_remote_code=True)
            processor = AutoImageProcessor.from_pretrained(str(folder), trust_remote_code=True)
            self.pipe = pipeline(task="tagger", model=model, image_processor=processor, trust_remote_code=True,
                                 device=0 if self.device == "cuda" else -1)
        except Exception as exc:  # noqa: BLE001
            raise MultiTagError(f"PixAI could not be loaded from {folder} ({type(exc).__name__}: {exc}). "
                                "Delete that folder to download it again.") from exc
        labels = getattr(getattr(model, "config", None), "id2label", None) or {}
        self._vocabulary = [same(tidy(str(name))) for name in labels.values()] if len(labels) > 1000 else []
        self._lock = threading.Lock()

    def vocabulary(self) -> list[str]:
        return self._vocabulary

    def scores(self, image: Image.Image) -> dict[str, tuple[float, str]]:
        with self._lock:
            results = self.pipe(image)["results"]
        out: dict[str, tuple[float, str]] = {}
        for category, tags in results.items():
            cat = {"ip": "copyright", "artist": "style"}.get(category, category)
            for name, score in (tags or {}).items():
                if float(score) >= STORE_FLOOR:
                    out[tidy(str(name))] = (float(score), cat if cat in META else "general")
        return out


_loaded: dict[tuple[str, str], Any] = {}
_load_lock = threading.Lock()


def load_tagger(key: str, settings: dict[str, Any]) -> Any:
    """One of the three taggers, loaded and kept loaded. Slow the first time (a download), quick after."""
    slot = (key, "cpu" if settings.get("tagger_device") == "cpu" else "auto")
    with _load_lock:
        if slot not in _loaded:
            _loaded[slot] = PixAITagger(settings) if key == "pixai" else TimmTagger(key, settings)
        return _loaded[slot]


def status() -> dict[str, Any]:
    """What is installed and on disk, without loading or downloading anything."""
    installed = all(importlib.util.find_spec(p) is not None for p in ("torch", "timm", "transformers", "safetensors"))
    return {"installed": installed, "no_card": no_card["seen"],
            "models": [{"key": key, "name": NAMES[key], "repo": REPOS[key], "about": ABOUT[key],
                        "ready": (_folder(key) / "config.json").is_file() and any(_folder(key).glob("*.safetensors")),
                        "gated": key == "convnext"} for key in MODELS]}


def _vocab_path(key: str) -> Path:
    return data_dir() / "taggers" / f"{key}.vocabulary.json"


def vocabularies() -> dict[str, set[str]]:
    """The general tags each tagger knows, as saved the last time it was loaded. A tagger with no list saved is
    left out, and is then taken to know every tag."""
    out = {}
    for key in MODELS:
        try:
            names = json.loads(_vocab_path(key).read_text(encoding="utf-8"))
            if names:
                out[key] = set(names)
        except (OSError, ValueError):
            continue
    return out


def recorded(image: dict[str, Any]) -> bool:
    models = (image.get("multitag") or {}).get("models") or {}
    return all(key in models for key in MODELS)


async def ensure_scores(project: Project, images: list[dict[str, Any]], app_settings: dict[str, Any],
                        loader: Callable[[str, dict[str, Any]], Any] = load_tagger,
                        progress: Callable[[str, int, int, int], None] | None = None,
                        stopped: Callable[[], bool] = lambda: False, again: bool = False) -> int:
    """Run each tagger, one after the other, over the images that have no scores from it yet (or over all of them
    with `again`). One tagger finishes the whole batch before the next starts. Returns how many images failed."""
    store = project.store
    background = store.settings().get("background", "#ffffff")
    failed: set[int] = set()
    for number, key in enumerate(MODELS, start=1):
        todo = [i for i in images if again or key not in ((store.image(i["id"]) or i).get("multitag") or {}).get("models", {})]
        if not todo or stopped():
            continue
        if progress:
            progress(f"Loading {NAMES[key]}", number, 0, len(todo))
        tagger = await asyncio.to_thread(loader, key, app_settings)
        names = tagger.vocabulary() if hasattr(tagger, "vocabulary") else []
        if names:
            _vocab_path(key).parent.mkdir(parents=True, exist_ok=True)
            _vocab_path(key).write_text(json.dumps(sorted(set(names))), encoding="utf-8")
        for done, image in enumerate(todo, start=1):
            if stopped():
                break
            started = time.monotonic()
            try:
                def run(path: Path = project.path(image)) -> dict[str, tuple[float, str]]:
                    with Image.open(path) as opened:
                        return tagger.scores(upright_filled(opened, background).convert("RGB"))

                found = await asyncio.to_thread(run)
                top = sorted(found.items(), key=lambda item: -item[1][0])[:STORE_MOST]
                fresh = store.image(image["id"]) or image
                record = dict(fresh.get("multitag") or {})
                models = dict(record.get("models") or {})
                models[key] = {"seconds": round(time.monotonic() - started, 2), "on": getattr(tagger, "device", "cpu"),
                               "tags": {name: [round(score, 3), cat] for name, (score, cat) in top}}
                store.update_image(image["id"], multitag={**record, "at": time.time(), "models": models})
            except (OSError, ValueError, RuntimeError) as exc:
                failed.add(image["id"])
                logger.warning("%s failed on %s: %s", NAMES[key], image["rel"], exc)
            if progress:
                progress(f"{NAMES[key]} reads each image (on the {'graphics card' if getattr(tagger, 'device', 'cpu') == 'cuda' else 'CPU'})",
                         number, done, len(todo))
    return len(failed)


# -- sorting the pool: what is agreed on, what is audited ---------------------------------------------

def _mentioned(text: str) -> Callable[[str], bool]:
    """Whether the owner's hint or the dataset hint mentions a tag, as whole words. A mention is not a statement:
    "not wings" mentions wings. So a mentioned tag is never kept or dropped by code; the model decides it, with
    the hint in front of it."""
    plain = " " + same(re.sub(r"[^\w'()+-]+", " ", text or "")) + " "

    def test(key: str) -> bool:
        return len(key) > 2 and f" {key} " in plain
    return test


# What a negation rules out: from the "not" to the end of its clause. "A folded dark tail, not wings or pants."
_NEGATED = re.compile(r"\b(?:not|no|without|never|isn't|aren't|doesn't|don't|neither|nor)\b[^.;,:!?()\n\u2014\u2013]*", re.I)


def _stated(text: str) -> tuple[Callable[[str], bool], set[str]]:
    """What the hints state, with every negated clause left out: a test for a tag, and the phrases of two to four
    words in it (to look up in the taggers' tag lists)."""
    plain = same(re.sub(r"[^\w'()+|-]+", " ", re.sub(r"[.,;:!?\n\u2014\u2013]+", " | ", _NEGATED.sub(" | ", text or ""))))
    padded = " " + plain + " "
    words = plain.split()
    phrases = {" ".join(words[i:i + n]) for n in (2, 3, 4) for i in range(len(words) - n + 1) if "|" not in words[i:i + n]}

    def test(key: str) -> bool:
        return len(key) > 2 and f" {key} " in padded
    return test, phrases


GAZE_KEYS = {same(g) for g in GAZE_MENU}
VIEW_KEYS = {same(v) for v in VIEWPOINTS}
FRAME_KEYS = {same(f) for f in FRAMINGS}
# "straight-on" is the model's fallback pick. It is left out when the final list already has one of these.
TILTS = ("from above", "from below", "from behind", "from side", "dutch angle", "bird's-eye view", "worm's-eye view")


def sort_pool(models: dict[str, Any], system: str, cfg: dict[str, Any], never: list[str] | tuple[str, ...] = (),
              stated_text: str = "", vocab: dict[str, set[str]] | None = None) -> dict[str, Any]:
    """Sort one image's tags from the three taggers.

    Returns names (key -> the tag as written), order (keys, surest first), status (key -> "meta", "keep", "audit",
    "conflict", "framing" or "drop"), why (key -> a few words), route (key -> a short code for the exports),
    votes (key -> {tagger: score}), line (key -> the scored line sent in version B), conflicts ({group: [keys]}),
    filtered (tags a rule took out before the vote) and counts.
    """
    b, p = True, "b"          # one version is left; the names stay so the rules read as before
    patterns = [same(x) for x in never if not x.startswith("<")]
    mentioned = _mentioned(stated_text)
    gaze_hint = bool(_GAZE_WORDS.search(stated_text or ""))          # "not at viewer" does not spell out "looking at viewer"
    states, phrases = _stated(stated_text)
    gate, floor = bool(cfg.get("gate", True)), float(cfg.get("keep_floor", 0.45))
    label: dict[str, str] = {}             # what a tag's line says in place of its plain vote count
    vocab = vocab or {}
    raw: dict[str, dict[str, tuple[float, str]]] = {}
    names: dict[str, str] = {}
    filtered: dict[str, dict[str, Any]] = {}
    for model in MODELS:
        for tag, value in ((models.get(model) or {}).get("tags") or {}).items():
            key = same(tag)
            if not key:
                continue
            names.setdefault(key, tidy(tag))
            hit = next((pattern for pattern in patterns if fnmatch.fnmatchcase(key, pattern)), None)
            if hit is not None:
                entry = filtered.setdefault(key, {"tag": names[key], "why": f"your never-write list or a Leave-Out Jar ({hit})", "votes": {}})
                entry["votes"][model] = round(float(value[0]), 3)
                continue
            raw.setdefault(key, {})[model] = (float(value[0]), str(value[1]))
    status: dict[str, str] = {}
    why: dict[str, str] = {}
    route: dict[str, str] = {}
    votes: dict[str, dict[str, float]] = {}
    kinds: dict[str, str] = {}

    def put(key: str, state: str, reason: str, code: str, scores: dict[str, float]) -> None:
        status[key], why[key], route[key], votes[key] = state, reason, code, scores

    # Names and metadata. Artists, medium and rating come from PixAI and are kept without a vote. A character or
    # series name is kept by code only when two taggers name it or one is very sure; a name on one tagger's word
    # goes to the model, because a wrong name is the worst kind of wrong tag (round 1, 8 December).
    best_rating = max(((v["pixai"][0], k) for k, v in raw.items() if "pixai" in v and v["pixai"][1] == "rating"), default=None)
    for key, by in raw.items():
        kind = next((c for _, c in by.values() if c != "general"), "general")
        if kind == "general":
            continue
        kinds[key] = kind
        scores = {m: s for m, (s, c) in by.items() if c == kind}
        if kind not in cfg["keep_meta"]:
            if any(s >= (cfg[f"{p}.{m}.character"] if kind == "character" else cfg.get(f"pixai.{kind}", 1.0)) for m, s in scores.items()):
                filtered[key] = {"tag": names[key], "why": f"{kind} tags are switched off under \"Kept without a vote\"",
                                 "votes": {m: round(s, 3) for m, s in scores.items()}}
            continue
        if kind == "character":
            named = {m: s for m, s in scores.items() if s >= cfg[f"{p}.{m}.character"]}
            sure = max(scores.values(), default=0.0) >= cfg["sure.character"]
            if not named:
                continue
            if mentioned(key):
                put(key, "audit", "a character your hint mentions, so the model decides", "hint", named)
            elif sure:
                put(key, "meta", "character", "name sure", named)
            elif len(named) >= 2 and "convnext" in named:
                put(key, "meta", "character", f"name {len(named)}/3", named)
            elif len(named) >= 2:
                # PixAI and the Canary are the same family and share blind spots (round 2: komano aunn).
                put(key, "audit", "a character only PixAI and Canary named (the same family), and not surely", "name 2/3 eva", named)
            else:
                only = next(iter(named))
                put(key, "audit", f"a character only {NAMES[only]} named, and not surely", f"name 1/3:{only}", named)
        elif kind == "copyright":
            px = scores.get("pixai", 0.0)
            if px < cfg["pixai.copyright"]:
                continue
            if mentioned(key):
                put(key, "audit", "a series your hint mentions, so the model decides", "hint", scores)
            elif px >= cfg["sure.copyright"]:
                put(key, "meta", "copyright", "series sure", scores)
            else:
                put(key, "audit", "a series PixAI named, but not surely", "series unsure", scores)
        else:
            px = scores.get("pixai", 0.0)
            if px >= cfg.get(f"pixai.{kind}", 1.0) and (kind != "rating" or (best_rating is not None and best_rating[1] == key)):
                put(key, "meta", kind, f"meta:{kind}", scores)
    # Visual tags: the vote.
    for key, by in raw.items():
        if key in kinds:
            continue
        general = {m: s for m, (s, c) in by.items() if c == "general"}
        voted = {m: s for m, s in general.items() if s >= cfg[f"{p}.{m}.general"]}
        n = len(voted)
        if n == 0:
            # v4, the rescue: a tag the hint states (outside any "not ...") that no tagger was sure of becomes a
            # candidate. It is never kept by code; the model confirms it or removes it.
            if cfg.get("rescue", True) and general and states(key):
                put(key, "audit", "your hint states it, but no tagger was sure: the model decides", "hint-rescue", general)
                label[key] = "hint-rescue, 0/3"
            continue
        if cfg.get("gaze_menu", True) and key in GAZE_KEYS:
            put(key, "gaze", "a gaze tag: the model picks the gaze from the menu", "gaze menu", voted)
        elif mentioned(key):
            put(key, "audit", "your hint mentions it, so the model decides", "hint", voted)
        elif key in GAZE and (n < 3 or gaze_hint):
            put(key, "audit", "a gaze tag: your hint speaks of where she looks, so the model decides" if gaze_hint and n == 3
                else "a gaze tag: the model decides unless all three taggers agree", "gaze", voted)
        elif n == 3 and (not gate or all(s >= floor for s in voted.values())):
            put(key, "keep", "all three taggers agree" + (", each surely" if gate else ""), "3/3", voted)
        elif n == 3:
            put(key, "audit", "all three taggers agree, but not all surely: the model checks", "3/3", voted)
        elif n == 2 and "convnext" in voted:
            pair = f"{NAMES[next(m for m in voted if m != 'convnext')]} and ConvNeXtV2 agree"
            put(key, "audit" if gate else "keep", f"{pair}: the model checks" if gate else pair, "2/3+cn", voted)
        elif b and len(general) == 3 and all(s >= cfg["b.consensus"] for s in general.values()):
            put(key, "audit" if gate else "keep", "all three taggers lean the same way" + (": the model checks" if gate else ""), "3/3 lean", general)
            label[key] = "3/3 lean"
        elif n == 2:
            put(key, "audit", "PixAI and Canary only (the same family)", "2/3 eva", voted)
        else:
            only = next(iter(voted))
            put(key, "audit", f"{NAMES[only]} only", f"1/3:{only}", voted)
            if b:
                others = [m for m in MODELS if m != only]
                known = [m for m in others if m not in vocab or key in vocab[m]]
                quiet = all(general.get(m, 0.0) < cfg["b.others"] for m in others)
                if voted[only] < cfg[f"b.weak.{only}"] and quiet and known \
                        and not any(fnmatch.fnmatchcase(key, pattern) for pattern in PROTECTED):
                    status[key], why[key], route[key] = "drop", f"weak: {NAMES[only]} alone at {voted[only]:.2f}", f"weak 1/3:{only}"
                elif not known:
                    why[key] = f"{NAMES[only]} only (the other two do not know this tag)"
    # The rescue, second part: a phrase of two or more words in the hint that is a real tag in a tagger's list, though
    # no tagger gave it even 0.05. One word alone is too often an ordinary word, so those need a tagger's score above.
    if cfg.get("rescue", True) and vocab:
        known_tags = set().union(*vocab.values())
        for key in sorted(phrases & known_tags):
            if key in status or key in raw or key in filtered or any(fnmatch.fnmatchcase(key, pattern) for pattern in patterns):
                continue
            names.setdefault(key, key)
            put(key, "audit", "your hint states it, and it is a real tag, but no tagger gave it: the model decides", "hint-rescue", {})
            label[key] = "hint-rescue, 0/3"
    # Tags that cannot all be true. When a group has two or more members, none of them is kept by code, however
    # many taggers agreed: the model picks, and its pick replaces the others. (Version A used to put them in its
    # flat list; in round 2 the model answered with picks anyway and they were ignored.) Eye and hair groups are
    # only made for a solo image, where one answer is right.
    conflicts: dict[str, list[str]] = {}
    live = [k for k, state in status.items() if state in ("keep", "audit", "meta")]
    solo = status.get("solo") in ("keep", "audit")
    groups: dict[str, list[str]] = {"series": [k for k in live if kinds.get(k) == "copyright"]}
    if solo:
        groups["eye color"] = [k for k in live if _EYES.match(k)]
        groups["hair color"] = [k for k in live if _HAIR.match(k)]
        groups["hair length"] = [k for k in live if k in HAIR_LENGTHS]
    for name, members in groups.items():
        if len(members) < 2:
            continue
        conflicts[name] = members
        for k in members:
            status[k] = "conflict"
            why[k] = f"cannot all be true ({name}): {', '.join(names[m] for m in members)}"
            route[k] = f"conflict:{name}"
    # The framing is picked from the menu, so every framing tag from the taggers waits for that pick.
    for k in [k for k, state in status.items() if state in ("keep", "audit") and k in FRAME_KEYS]:
        status[k], route[k] = "framing", "framing"
        why[k] = "a framing tag: the model picks the framing from the menu"

    def top(key: str) -> float:
        return max((votes.get(key) or {}).values(), default=0.0)

    order = sorted(status, key=lambda k: (-top(k), k))
    line = {}
    for key in order:
        v = votes.get(key) or {}
        eva = "EVA02-only" if set(v) == {"pixai", "canary"} and key not in label else ""
        scores = ", ".join(f"{NAMES[m]} {v[m]:.2f}" for m in MODELS if m in v) or "no tagger above 0.05"
        what = {"character": "character name, ", "copyright": "series name, "}.get(kinds.get(key, ""), "")
        line[key] = f"{names[key]} [{what}{label.get(key) or f'{len(v)}/3'}{' ' + eva if eva else ''}: {scores}]"
    count = {state: sum(1 for v in status.values() if v == state) for state in ("meta", "keep", "audit", "conflict", "framing", "gaze", "drop")}
    return {"names": names, "order": order, "status": status, "why": why, "route": route, "votes": votes, "line": line,
            "conflicts": conflicts, "competing": conflicts, "kinds": kinds,
            "filtered": sorted(filtered.values(), key=lambda f: f["tag"]), "counts": count, "gaze_menu": bool(cfg.get("gaze_menu", True))}


# -- the audit request and its answer ----------------------------------------------------------------

def audit_text(system: str, pool: dict[str, Any], hint: str, facts: str, recipe: dict[str, Any] | None = None) -> str:
    """The message sent with the image: the candidates, the conflict groups (version B), the two menus, then the
    dataset hint and the image's hint on the recipe's own lines."""
    names, status = pool["names"], pool["status"]
    queue = [k for k in pool["order"] if status[k] == "audit"]
    parts = []
    parts.append("Candidate tags to audit:\n" + ("\n".join(pool["line"][k] for k in queue) if queue else "(none)"))
    if pool["conflicts"]:
        parts.append("Conflict groups (pick the correct one or ones in each):\n" + "\n".join(
            f"{name}: {', '.join(names[k] for k in members)}" for name, members in pool["conflicts"].items()))
    parts.append("Viewpoint menu (pick 0 to 2): " + json.dumps(VIEWPOINTS))
    waiting = [names[k] for k in pool["order"] if status[k] == "framing"]
    parts.append("Framing menu (pick exactly 1): " + json.dumps(FRAMINGS)
                 + (f"\nThe taggers suggested: {', '.join(waiting)}" if waiting else ""))
    if pool.get("gaze_menu", True):
        looks = [pool["line"][k] for k in pool["order"] if status[k] == "gaze"]
        parts.append("Gaze menu (pick 0 to 2): " + json.dumps(GAZE_MENU)
                     + ("\nThe taggers suggested:\n" + "\n".join(looks) if looks else ""))
    recipe = recipe or {"facts_line": "Facts about every image in this dataset, from the owner: {facts}", "note_line": "Note from the owner: {note}"}
    if tagcheck.tidy_hint(facts) and recipe.get("facts_line"):
        parts.append(recipe["facts_line"].replace("{facts}", tagcheck.tidy_hint(facts)))
    if tagcheck.tidy_hint(hint) and recipe.get("note_line"):
        parts.append(recipe["note_line"].replace("{note}", tagcheck.tidy_hint(hint)))
    return "\n\n".join(parts)


def audit_chat(system: str, image_url: str, pool: dict[str, Any], hint: str, facts: str, http_url: str | None = None,
               recipe: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    prompt = (recipe or {}).get("system") or AUDIT_B
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": [image_part(image_url, http_url), text_part(audit_text(system, pool, hint, facts, recipe))]}]


def read_json(reply: str) -> dict[str, Any] | None:
    """The JSON object in a reply, whether or not the model wrapped it in a code fence or a sentence."""
    text = reply.strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        found = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def _list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [str(v) for v in value if isinstance(v, (str, int, float)) and str(v).strip()] if isinstance(value, list) else []


def _removals(answer: dict[str, Any]) -> list[str]:
    """Every tag the reply asks to remove: the "remove" list, and any "remove" list inside a section (an older or
    a custom prompt may split the audit into sections)."""
    out = _list(answer.get("remove"))
    for name, part in answer.items():
        if isinstance(part, dict) and name != "conflicts":
            out += _list(part.get("remove"))
    return out


def majority(answers: list[dict[str, Any]]) -> dict[str, Any]:
    """One answer from several: what more than half of them say. A tag is removed, a conflict tag is picked, and a
    viewpoint, framing or gaze is chosen only when more than half of the replies say so."""
    if len(answers) == 1:
        return answers[0]
    need = len(answers) // 2 + 1

    def most(lists: list[list[str]]) -> list[str]:
        seen: dict[str, list[Any]] = {}
        for one in lists:
            for item in dict.fromkeys(same(x) for x in one):
                seen.setdefault(item, [0, next(x for x in one if same(x) == item)])[0] += 1
        return [text for count, text in seen.values() if count >= need]

    out: dict[str, Any] = {"remove": most([_removals(a) for a in answers]), "viewpoint": most([_list(a.get("viewpoint")) for a in answers])}
    groups: dict[str, list[list[str]]] = {}
    for a in answers:
        picks = a.get("conflicts") if isinstance(a.get("conflicts"), dict) else {}
        for name, value in picks.items():
            groups.setdefault(same(str(name)), []).append(_list(value))
    out["conflicts"] = {name: most(lists) for name, lists in groups.items()}
    framings = most([[str(a.get("framing"))] for a in answers if a.get("framing")])
    out["framing"] = framings[0] if framings else ""
    if sum(1 for a in answers if "gaze" in a) >= need:
        out["gaze"] = most([_list(a.get("gaze")) for a in answers])
    return out


def settle(system: str, pool: dict[str, Any], answer: dict[str, Any] | None, asked: bool = True) -> dict[str, Any]:
    """Turn the model's JSON into what happens to each tag. Without a readable answer every tag is kept.

    Returns the same shape as the tag check's settled answer (keep, remove, add, unsure, unplaced, notes, whole),
    in the pool's order, plus `by`: why each removed or added tag went or came.
    """
    names, status = pool["names"], pool["status"]
    live = [k for k in pool["order"] if status[k] != "drop"]
    notes: list[str] = []
    by: dict[str, str] = {}
    if asked and answer is None:
        return {"keep": [names[k] for k in live], "remove": [], "add": [], "unsure": [], "unplaced": [], "notes": [],
                "whole": False, "by": {}}
    answer = answer or {}
    queue = {k for k in live if status[k] == "audit"}
    removed: list[str] = []
    unknown = []
    for key in [same(t) for t in _removals(answer)]:
        if key in queue and key not in removed:
            removed.append(key)
            by[key] = "the model: contradicted by the image"
        elif key not in queue:
            unknown.append(names.get(key, key))
    if unknown:
        notes.append("The model asked to remove tags that were not up for audit (agreed on, or not in the list), so nothing "
                     f"happened: {', '.join(dict.fromkeys(unknown))}.")
    add: list[str] = []
    if pool["conflicts"]:
        picks = answer.get("conflicts") if isinstance(answer.get("conflicts"), dict) else {}
        picks = {same(str(name)): {same(t) for t in _list(value)} for name, value in picks.items()}
        for name, members in pool["conflicts"].items():
            chosen = picks.get(same(name), set()) & set(members)
            if not chosen:
                notes.append(f"The model picked nothing for \"{name}\", so every one of them was kept: "
                             f"{', '.join(names[k] for k in members)}.")
                continue
            for key in members:
                if key not in chosen and key not in removed:
                    removed.append(key)
                    by[key] = f"the model picked {', '.join(names[k] for k in members if k in chosen)} for {name}"
    menu = {same(f): f for f in FRAMINGS}
    framing = same(str(answer.get("framing") or ""))
    waiting = [k for k in live if status[k] == "framing"]
    if framing in menu:
        for key in waiting:
            if key != framing:
                removed.append(key)
                by[key] = f"the model picked \"{menu[framing]}\" for the framing"
        if framing not in status or status[framing] == "drop":
            add.append(menu[framing])
            by[framing] = "picked from the framing menu"
    elif answer.get("framing"):
        notes.append(f"The model's framing \"{answer.get('framing')}\" is not in the menu, so it was left out"
                     + (f" and the taggers' own were kept: {', '.join(names[k] for k in waiting)}." if waiting else "."))
    views = {same(v): v for v in VIEWPOINTS}
    seen = _list(answer.get("viewpoint"))
    outside = [v for v in seen if same(v) not in views]
    if outside:
        notes.append(f"Viewpoints that are not in the menu were left out: {', '.join(outside)}.")
    gone = set(removed)
    tilted = [names[k] for k in live if k in TILTS and k not in gone] + [views[same(v)] for v in seen if same(v) in TILTS]
    for view in [v for v in seen if same(v) in views][:2]:
        key = same(view)
        if key == "straight-on" and tilted:
            notes.append(f"The model picked \"straight-on\", which was left out because the list already has {', '.join(dict.fromkeys(tilted))}.")
            continue
        if (key not in status or status[key] == "drop") and views[key] not in add:
            add.append(views[key])
            by[key] = "picked from the viewpoint menu"
    # The gaze, from its menu: the picks replace the taggers' gaze tags. A reply with no "gaze" at all (a prompt
    # that does not ask for it) leaves the taggers' gaze tags as they are.
    looking = [k for k in live if status[k] == "gaze"]
    if "gaze" in answer:
        gazes = {same(g): g for g in GAZE_MENU}
        said = _list(answer.get("gaze"))
        strange = [g for g in said if same(g) not in gazes]
        if strange:
            notes.append(f"Gazes that are not in the menu were left out: {', '.join(strange)}.")
        picked = [same(g) for g in said if same(g) in gazes][:2]
        for key in looking:
            if key not in picked and key not in removed:
                removed.append(key)
                by[key] = f"the model picked {', '.join(gazes[k] for k in picked)} for the gaze" if picked else "the model picked no gaze"
        for key in picked:
            if (key not in status or status[key] == "drop") and gazes[key] not in add:
                add.append(gazes[key])
                by[key] = "picked from the gaze menu"
    elif looking:
        notes.append(f"The reply had no \"gaze\", so the taggers' gaze tags were kept unchecked: {', '.join(names[k] for k in looking)}. "
                     "The audit prompt has to ask for \"gaze\".")
    # A tag that only made sense with a removed thing goes with it, unless the taggers agreed on it.
    for root in [k for k in removed if status[k] == "audit"]:
        holds = re.compile(rf"^\w+ing (?:\w+ )*{re.escape(root)}$|^holding (?:.* )?{re.escape(root)}(?: .*)?$")
        for key in live:
            if key not in removed and status[key] in ("audit", "conflict", "framing", "gaze") and holds.match(key):
                removed.append(key)
                by[key] = f"went with \"{names[root]}\""
    gone = set(removed)
    return {"keep": [names[k] for k in live if k not in gone], "remove": [names[k] for k in live if k in gone], "add": add,
            "unsure": [], "unplaced": [], "notes": notes, "whole": True, "by": {names.get(k, k): v for k, v in by.items()}}


def four_lines(settled: dict[str, Any]) -> str:
    """The result written as the tag check's four lines. Tag notes continue from this, as they do after a tag check."""
    def row(tags: list[str]) -> str:
        return ", ".join(tags) if tags else "none"
    return f"KEEP: {row(settled['keep'])}\nREMOVE: {row(settled['remove'])}\nADD: {row(settled['add'])}\nUNSURE: none"


def detail(system: str, pool: dict[str, Any], settled: dict[str, Any], scores: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """What the review and the exports show about how the list was made."""
    names, status, why = pool["names"], pool["status"], pool["why"]
    order = pool["order"]
    return {
        "system": system, "counts": pool["counts"],
        "agreed": [names[k] for k in order if status[k] == "keep"],
        "metadata": [{"tag": names[k], "kind": why[k]} for k in order if status[k] == "meta"],
        "audited": [names[k] for k in order if status[k] in ("audit", "conflict", "framing", "gaze")],
        "dropped": [{"tag": names[k], "why": why[k]} for k in order if status[k] == "drop"],
        "conflicts": {name: [names[k] for k in members] for name, members in pool["conflicts"].items()},
        "why": {names[k]: why[k] for k in order}, "by": settled.get("by") or {},
        "route": {names[k]: pool["route"].get(k, "") for k in order},
        "competing": {name: [names[k] for k in members] for name, members in pool["competing"].items()},
        "filtered": pool["filtered"],
        "votes": {names[k]: pool["votes"].get(k) or {} for k in order},
        "tagger_seconds": {m: ((scores.get("models") or {}).get(m) or {}).get("seconds", 0) for m in MODELS},
        "thresholds": {k: v for k, v in cfg.items() if k in ("keep_meta", "keep_floor", "collapse_list", *FLAGS) or k.startswith(("pixai.", "sure.", "b."))},
        "audit_settings": {"temperature": cfg["audit_temperature"], "thinking_room": cfg["audit_thinking"], "votes": cfg["audit_votes"]},
    }


async def audit_one(client: ModelClient, model: str, project: Project, image: dict[str, Any], system: str, app_settings: dict[str, Any],
                    url: str, http_url: str | None, hint: str, facts: str, thinking: bool,
                    live: Callable[[str, str], Awaitable[None]] | None = None, seed: int | None = None,
                    limit: float = tagcheck.LIMIT, vocab: dict[str, set[str]] | None = None,
                    recipe: dict[str, Any] | None = None) -> dict[str, Any]:
    """One image through one hybrid system, from its recorded tagger scores: sort, ask the model, settle.
    Returns the parts of a tag review: original, held, check (with `hybrid`, the detail), and the pool's text."""
    cfg = config(app_settings)
    scores = image.get("multitag") or {}
    _, never = tag_rules(project.store.settings())
    held = tagcheck.held_tags(project)
    pool = sort_pool(scores.get("models") or {}, system, cfg, never, f"{hint} {facts}", vocab if vocab is not None else vocabularies())
    # The trigger word is not a tagger's tag; if a tagger happens to give it, it is held back like everywhere.
    for key in [k for k in pool["status"] if k in {same(h) for h in held}]:
        pool["status"].pop(key)
        pool["order"].remove(key)
    recipe = recipe or audit_recipe(project.store.settings(), system)
    asked = True          # both versions always ask: the viewpoint and the framing come from the model's menus
    if asked:
        async def on_text(text: str) -> None:
            if live:
                await live("text", text)

        async def on_think(text: str) -> None:
            if live:
                await live("thinking", text)

        # The audit is asked `audit_votes` times, one request after the other, and the majority decides. These are
        # separate votes on the same question, not retries: a reply that cannot be read is left out, never asked again.
        chat = audit_chat(system, url, pool, hint, facts, http_url, recipe)
        model_cfg = {**model_settings(app_settings), "temperature": cfg["audit_temperature"], "max_tokens_thinking": cfg["audit_thinking"]}
        rounds, answers = [], []
        for number in range(int(cfg["audit_votes"])):
            one = await tagcheck.ask(client, model, chat, thinking, settings=model_cfg, on_text=on_text, on_think=on_think, limit=limit,
                                     seed=None if seed is None else seed + number,
                                     cut_off="The reply was cut off at the token limit before the JSON was finished.")
            read = read_json(one["reply"]) if not one["error"] else None
            if read is None and not one["error"]:
                one["error"] = "The reply was not the JSON that was asked for."
            rounds.append(one)
            if read is not None:
                answers.append(read)
        sent = dict(rounds[0])
        sent["seconds"] = round(sum(r["seconds"] for r in rounds), 1)
        sent["thought"] = any(r.get("thought") for r in rounds)
        if len(rounds) > 1:
            sent["reply"] = "\n\n".join(f"Vote {n + 1}:\n{r['reply']}" for n, r in enumerate(rounds))
            sent["reasoning"] = "\n\n".join(f"Vote {n + 1}:\n{r['reasoning']}" for n, r in enumerate(rounds) if r.get("reasoning"))
            sent["votes"] = [{"seed": None if seed is None else seed + n, "seconds": r["seconds"], "reply": r["reply"], "error": r["error"]}
                             for n, r in enumerate(rounds)]
        answer = majority(answers) if answers else None
        failed = [f"vote {n + 1}: {r['error']}" for n, r in enumerate(rounds) if r["error"]]
        if answer is None:
            sent["error"] = (rounds[0]["error"] if len(rounds) == 1 else "None of the votes could be read (" + "; ".join(failed) + ")") \
                + " Every tag was kept. Look at this image, or run it again."
        else:
            sent["error"] = ""
    else:
        sent = {"at": time.time(), "model": "", "thinking": False, "thought": False, "seconds": 0.0, "reply": "", "reasoning": "",
                "error": "", "request": None}
        answer = {}
    settled = settle(system, pool, answer, asked)
    if cfg.get("collapse", True) and settled["whole"]:
        # After the audit, by code: a general tag that a kept, more specific tag covers is taken out. It is listed
        # with the removed tags, saying which tag covers it, and one click in the review puts it back.
        kinds = pool["kinds"]
        plain = [t for t in settled["keep"] + settled["add"] if same(t) not in kinds]
        for short, long in collapse(plain, collapse_pairs(cfg.get("collapse_list") or "")).items():
            (settled["keep"] if short in settled["keep"] else settled["add"]).remove(short)
            settled["remove"].append(short)
            settled["by"][short] = f"collapsed by code: covered by \"{long}\""
    if asked and answer is not None and len(rounds) > 1:
        settled["notes"].insert(0, f"Asked {len(rounds)} times; what more than half of the {len(answers)} readable replies said was applied."
                                + (f" Left out: {'; '.join(failed)}" if failed else ""))
    if not asked:
        settled["notes"].append("Every tag was agreed on, so the model was not asked.")
    pool_tags = [pool["names"][k] for k in pool["order"] if pool["status"][k] != "drop"]
    check = {**sent, "audit_reply": sent["reply"], "reply": four_lines(settled),
             "audit_recipe": {"id": recipe["id"], "name": recipe["name"], "system": recipe["system"]},
             "fields": {"KEEP": settled["keep"], "REMOVE": settled["remove"], "ADD": settled["add"], "UNSURE": []} if settled["whole"] else None,
             "settled": {k: v for k, v in settled.items() if k != "by"}, "hybrid": detail(system, pool, settled, scores, cfg)}
    return {"system": system, "original": list(held) + pool_tags, "held": list(held), "check": check, "asked": asked,
            "message": audit_text(system, pool, hint, facts, recipe) if asked else ""}


# -- the batch in Label Maker (Tags) ---------------------------------------------------------------------

class HybridJob:
    """A hybrid system over many images: the three taggers, one after the other over the whole batch, then the
    model's audit, a few images at a time."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient,
                 loader: Callable[[str, dict[str, Any]], Any] = load_tagger, image_base_url: str | None = None):
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.loader, self.image_base_url = client_factory, loader, image_base_url
        self.system = "hybrid-b"
        self.state, self.message, self.step = "idle", "", ""
        self.step_number = self.step_done = self.step_total = 0
        self.done = self.total = self.failed = 0
        self.at_once = requests_at_once(app_settings)
        self.in_flight: dict[int, dict[str, Any]] = {}
        self._stop = False
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    def status(self) -> dict[str, Any]:
        return {"system": self.system, "state": self.state, "message": self.message, "step": self.step,
                "step_number": self.step_number, "steps": 4, "step_done": self.step_done, "step_total": self.step_total,
                "done": self.done, "total": self.total, "failed": self.failed, "at_once": self.at_once,
                "stopping": self._stop and self.busy,
                "in_flight": [tagcheck.TagWorkJob._card(c) for _, c in sorted(self.in_flight.items(), key=lambda item: item[1]["order"])]}

    def _tell(self) -> None:
        self.publish({"type": "hybrid_progress", **self.status()})

    def stop(self) -> None:
        if self.busy:
            self._stop = True
            self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    def todo(self, scope: str, system: str) -> list[dict[str, Any]]:
        """scope "new": images with no review from this system, or whose review is out of date. "all": every image.
        "failed": images this system reviewed where the model gave no answer or lost a vote."""
        project = self.project
        facts = tagcheck.known_facts(project)
        out = []
        for image in project.store.images():
            if (image.get("health") or {}).get("unreadable"):
                continue
            record = image.get("tagcheck") or {}
            fresh = record.get("check") and record.get("system") == system and not tagcheck.out_of_date(
                record, tagcheck.split_tags(project.read_tags(image)), image.get("note") or "", facts)
            if scope == "failed":
                if record.get("system") == system and tagcheck.no_answer(record):
                    out.append(image)
            elif scope == "all" or not fresh:
                out.append(image)
        return out

    def start(self, system: str, images: list[dict[str, Any]], again: bool = False) -> None:
        if self.busy:
            raise MultiTagError("The hybrid tagging is already running.")
        if system not in SYSTEMS:
            raise MultiTagError("Hybrid A was retired. Pick Hybrid B.")
        if not self.app.get("model"):
            raise MultiTagError("No model is chosen. Pick one in the Candy Shop (Connect) tab first.")
        if not images:
            raise MultiTagError("Every image already has a review from this system, and none is out of date.")
        self.system, self.state, self.message, self._stop = system, "running", "", False
        self.done = self.failed = 0
        self.total = len(images)
        self.at_once = requests_at_once(self.app)
        self._task = asyncio.create_task(self._run([i["id"] for i in images], again))

    async def _run(self, image_ids: list[int], again: bool) -> None:
        project, store = self.project, self.project.store
        background = store.settings().get("background", "#ffffff")
        facts = tagcheck.known_facts(project)
        recipe = tagcheck.recipe_part(None)          # tag notes continue under Prompt C's rules
        model = self.app.get("model") or ""
        thinking = bool(self.app.get("tag_thinking_check", True))
        settings = model_settings(self.app)
        client = None
        trouble: list[BaseException] = []

        def progress(step: str, number: int, done: int, total: int) -> None:
            self.step, self.step_number, self.step_done, self.step_total = step, number, done, total
            self._tell()

        try:
            images = [i for i in (store.image(n) for n in image_ids) if i and not i.get("missing")]
            lost = await ensure_scores(project, images, self.app, self.loader, progress, lambda: self._stop, again)
            ready = [n for n in image_ids if recorded(store.image(n) or {})]
            self.failed += len(image_ids) - len(ready) if not self._stop else 0
            self.done = len(image_ids) - len(ready) if not self._stop else 0
            vocab = vocabularies()
            client = self.client_factory(self.app)
            queue = list(enumerate(ready))
            self.step, self.step_number, self.step_done, self.step_total = "The model audits what the taggers did not agree on", 4, 0, len(ready)
            self._tell()

            async def one(order: int, image_id: int) -> None:
                image = store.image(image_id)
                card = {"order": order, "id": image_id, "rel": image["rel"], "text": "", "thinking": "", "started": time.monotonic(), "sent": 0.0}
                self.in_flight[image_id] = card
                self._tell()

                async def live(key: str, text: str) -> None:
                    card[key] = text
                    if time.monotonic() - card["sent"] >= 0.2:
                        card["sent"] = time.monotonic()
                        self.publish({"type": "hybrid_text", **tagcheck.TagWorkJob._card(card)})

                try:
                    url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]), background)
                    http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                    hint = image.get("note") or ""
                    result = await audit_one(client, model, project, image, self.system, self.app, url, http_url, hint, facts,
                                             thinking, live, vocab=vocab)
                    earlier = (store.image(image_id) or image).get("tagcheck") or {}
                    # A new run replaces the old review. Your tag notes are kept, ready to send again.
                    store.update_image(image_id, tagcheck={
                        "system": self.system, "original": result["original"], "held": result["held"], "recipe": recipe,
                        "hint": tagcheck.tidy_hint(hint), "facts": facts, "check": result["check"],
                        "notes": earlier.get("notes") or "", "notes_round": None, "hand": {"keep": [], "drop": [], "add": []},
                        "mass": earlier.get("mass")})          # mass tags were decided for the image, so they stay
                finally:
                    self.in_flight.pop(image_id, None)
                self.done += 1
                self.step_done += 1
                self.failed += 1 if result["check"]["error"] else 0
                self._tell()

            async def worker() -> None:
                while queue and not self._stop and not trouble:
                    order, image_id = queue.pop(0)
                    try:
                        await one(order, image_id)
                    except Exception as exc:  # noqa: BLE001 - the others finish what they hold, then the job ends
                        trouble.append(exc)

            await asyncio.gather(*(worker() for _ in range(min(self.at_once, max(1, len(queue))))))
            if trouble:
                raise trouble[0]
            if self._stop and self.done < self.total:
                self.state, self.message = "stopped", f"Stopped. {self.done} of {self.total} images were done and kept."
            else:
                self.state = "done"
                self.message = f"{self.done} image{'s' if self.done != 1 else ''} tagged and audited"
                self.message += f", {self.failed} need{'s' if self.failed == 1 else ''} a look." if self.failed else "."
                if lost:
                    self.message += f" A tagger could not read {lost} image{'s' if lost != 1 else ''}."
        except MultiTagError as exc:
            self.state, self.message = "failed", str(exc)
        except ModelServerError as exc:
            self.state, self.message = "failed", f"{exc} {self.done} images were done before that and kept."
        except Exception as exc:  # noqa: BLE001
            logger.error("Hybrid tagging failed", exc_info=exc)
            self.state, self.message = "failed", f"Unexpected error ({type(exc).__name__}: {exc}). {self.done} images were kept."
        finally:
            if client is not None:
                await client.close()
            self.in_flight = {}
            self._tell()
