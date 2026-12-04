"""Label Maker: tag files written from the image, then checked by the model.

Two separate readers, on purpose. A tagger (WD EVA02 by default) is a small
classifier that looks at the image and gives Danbooru-style tags with a
confidence each. It runs inside this app, not on the model server. The model
on the server can then look at the same image and strike or correct tags that
are clearly wrong. Every change it makes is recorded with the image, so it can
be seen and undone.
"""

from __future__ import annotations

import asyncio
import csv
import fnmatch
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

from .client import ModelClient, ModelServerError, image_part, text_part
from .config import data_dir
from .dataset import Project
from .imaging import prepare_data_url, upright_filled
from .autopilot import auto_settings
from .pipeline import build_snapshot, refresh_tag_signals
from .signals import yes_probability
from .prefills import KNOWN_FACTS
from .wordlists import leave_out_tags, load_wordlists

logger = logging.getLogger(__name__)

DEFAULT_REPO = "SmilingWolf/wd-eva02-large-tagger-v3"
MODEL_FILE, TAGS_FILE = "model.onnx", "selected_tags.csv"
GENERAL, CHARACTER, RATING = 0, 4, 9          # the categories in a WD tagger's tag list
# Faces drawn with punctuation keep their underscores; every other tag is written with spaces.
KEEP_UNDERSCORES = {"0_0", "(o)_(o)", "+_+", "+_-", "._.", "<o>_<o>", "<|>_<|>", "=_=", ">_<", "3_3", "6_9", ">_o",
                    "@_@", "^_^", "o_o", "u_u", "x_x", "|_|", "||_||"}


class TaggerError(Exception):
    """The tagger cannot be used. The message says why, in plain words."""


def tidy(name: str) -> str:
    return name if name in KEEP_UNDERSCORES else name.replace("_", " ")


def split_tags(text: str) -> list[str]:
    return [t.strip() for t in text.replace("\n", ",").split(",") if t.strip()]


def _same(tag: str) -> str:
    """How a tag is compared: "Red_Hair" and "red hair" are the same tag."""
    return " ".join(tag.lower().replace("_", " ").split())


def tag_rules(ds: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(tags that always lead the file, patterns for tags that are never written) for this dataset."""
    first = split_tags(ds.get("trigger") or "") if ds.get("tags_trigger_first", True) else []
    first += [t for t in split_tags(ds.get("tags_first") or "") if _same(t) not in {_same(f) for f in first}]
    never = split_tags(ds.get("tags_never") or "")
    never += [p for p in leave_out_tags(load_wordlists(), ds) if _same(p) not in {_same(n) for n in never}]
    # Carried in the same list so every place that applies the lists applies this too.
    return first, never + ([DROP_GENERAL] if ds.get("tags_drop_general") else [])


DROP_GENERAL = "<drop the general tag when a specific one is there>"


def drop_general(tags: list[str], keep: set[str]) -> list[str]:
    """Take out a plain tag when a more specific tag that ends in it is in the list too.

    "dress" goes when "blue dress" is there, "hair" when "long hair" is. Only whole words at the end
    count, so "hair" stays next to "hair ornament" and "bow" stays next to "rainbow".
    """
    names = [_same(t) for t in tags]
    out = []
    for tag, name in zip(tags, names):
        covered = name not in keep and any(other != name and other.endswith(" " + name) for other in names)
        if not covered:
            out.append(tag)
    return out


# One of each of these can be true of a thing at a time. The tagger sometimes writes two, a size above its bar and
# the next size up or down as well. Only general size and length words are listed: no list here names a body part.
TIERS = [
    ["flat", "tiny", "small", "medium", "large", "huge", "gigantic", "enormous"],
    ["very short", "short", "medium", "long", "very long", "absurdly long"],
]
LAYERED = {"sleeves"}          # short sleeves over long ones are both there
SEVERAL = re.compile(r"^(?:[2-9]|6\+)(?:girls|boys|others)$|^multiple ")


def drop_conflicts(tags: list[str], keep: set[str], scores: dict[str, float] | None = None) -> list[str]:
    """Where two tags give the same thing two sizes or two lengths ("short hair" and "long hair"), keep one.

    The one the tagger was surer of stays; without scores, the one that comes first in the file, which is
    the tagger's own order. Nothing is dropped when the tags show several people, since each may differ.
    """
    names = [_same(t) for t in tags]
    if any(SEVERAL.match(name) for name in names):
        return tags
    known = {_same(t): float(s) for t, s in (scores or {}).items()}
    best: dict[tuple[int, str], str] = {}
    for name in names:
        for number, tier in enumerate(TIERS):
            # The longest word of the tier that starts the tag, so "very long hair" is not read as "very" + ...
            word = max((w for w in tier if name.startswith(w + " ")), key=len, default=None)
            if word is None or name[len(word) + 1:] in LAYERED:
                continue
            key = (number, name[len(word) + 1:])
            holder = best.get(key)
            if holder is None or (name in keep and holder not in keep) or (
                    holder not in keep and known.get(name, -1.0) > known.get(holder, -1.0)):
                best[key] = name
    losers = set()
    for name in names:
        for number, tier in enumerate(TIERS):
            word = max((w for w in tier if name.startswith(w + " ")), key=len, default=None)
            if word and name[len(word) + 1:] not in LAYERED and best.get((number, name[len(word) + 1:])) != name and name not in keep:
                losers.add(name)
    return [tag for tag, name in zip(tags, names) if name not in losers]


def arrange(tags: list[str], first: list[str], never: list[str], scores: dict[str, float] | None = None) -> list[str]:
    """Apply the dataset's lists: drop the never tags, then put the first tags in front.

    A never entry may use * for "anything", so "* hair" drops every hair tag. A first tag is always
    kept, even when a never pattern would match it.
    """
    lead = {_same(t) for t in first}
    tags = drop_conflicts(tags, lead, scores)
    if DROP_GENERAL in never:
        tags, never = drop_general(tags, lead), [p for p in never if p != DROP_GENERAL]
    patterns = [_same(p) for p in never]
    out, seen = list(first), set(lead)
    for tag in tags:
        key = _same(tag)
        if key in seen or any(fnmatch.fnmatchcase(key, pattern) for pattern in patterns):
            continue
        seen.add(key)
        out.append(tag)
    return out


def apply_rules(project: Project, only: set[int] | None = None) -> int:
    """Bring tag files in line with the dataset's lists. Returns how many files changed.

    `only` limits it to those images. With the dataset's tag files locked, that is the images the Label
    Maker has just tagged, so a file that was already there is left exactly as it was.
    """
    first, never = tag_rules(project.store.settings())
    changed = 0
    for image in project.store.images():
        if not project.tags_path(image).exists() or (only is not None and image["id"] not in only):
            continue
        old = split_tags(project.read_tags(image))
        new = arrange(old, first, never, (image.get("tagging") or {}).get("scores"))
        if new != old:
            project.write_tags(image, ", ".join(new), "the dataset's tag lists were applied")
            changed += 1
    return changed


class Tagger:
    """One loaded tagger: an ONNX model and the list of tags it knows."""

    def __init__(self, folder: Path, source: str, device: str = "auto"):
        try:
            import onnxruntime as ort
        except ImportError as exc:  # pragma: no cover - the dependency is installed with the app
            raise TaggerError("The tagger needs the onnxruntime package. Run `uv sync` in the app folder.") from exc
        model, tags = folder / MODEL_FILE, folder / TAGS_FILE
        if not model.is_file() or not tags.is_file():
            raise TaggerError(f"{folder} needs both {MODEL_FILE} and {TAGS_FILE}.")
        with open(tags, newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.names = [tidy(row["name"]) for row in rows]
        self.categories = [int(row["category"]) for row in rows]
        self.vocabulary = {name.lower() for name in self.names}
        wanted = ("CPUExecutionProvider",) if device == "cpu" else ("CUDAExecutionProvider", "CPUExecutionProvider")
        providers = [p for p in wanted if p in ort.get_available_providers()]
        if "CUDAExecutionProvider" in providers and hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()     # finds the CUDA libraries that were installed beside onnxruntime
            except Exception as exc:  # noqa: BLE001 - the card is then simply not used
                logger.warning("Could not load the CUDA libraries, so the tagger will use the CPU: %s", exc)
        try:
            # If the graphics card cannot be used, onnxruntime falls back to the next provider by itself.
            self.session = ort.InferenceSession(str(model), providers=providers)
        except Exception as exc:  # noqa: BLE001 - a damaged or half-downloaded file
            raise TaggerError(f"The tagger model in {folder} could not be loaded ({type(exc).__name__}). "
                              "Delete that folder and download it again.") from exc
        entry = self.session.get_inputs()[0]
        self.input_name = entry.name
        # WD taggers take a square picture, height x width x color, in blue-green-red order.
        self.size = int(entry.shape[1]) if isinstance(entry.shape[1], int) else 448
        self.source = source
        self.device = "GPU" if self.session.get_providers()[0].startswith("CUDA") else "CPU"
        self.wanted_gpu = device != "cpu"
        self._lock = threading.Lock()

    def _prepare(self, path: Path, background: str) -> np.ndarray:
        with Image.open(path) as opened:
            image = upright_filled(opened, background).convert("RGB")
        side = max(image.size)
        square = Image.new("RGB", (side, side), (255, 255, 255))
        square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        if side != self.size:
            square = square.resize((self.size, self.size), Image.BICUBIC)
        return np.asarray(square, dtype=np.float32)[:, :, ::-1][None]

    def tag(self, path: Path, general: float = 0.35, character: float = 0.85, background: str = "#ffffff") -> dict[str, Any]:
        """{"tags": [...], "scores": {tag: confidence}, "rating": "..."} with characters first, then by confidence."""
        with self._lock:
            scores = self.session.run(None, {self.input_name: self._prepare(path, background)})[0][0]
        found: list[tuple[int, float, str]] = []
        rating, rating_score = "", -1.0
        seen: dict[str, float] = {}       # every tag the tagger gave any real weight, kept and not
        for name, category, score in zip(self.names, self.categories, scores):
            score = float(score)
            if category != RATING and score >= 0.05:
                seen[name] = round(score, 3)
            if category == RATING:
                if score > rating_score:
                    rating, rating_score = name, score
            elif category == CHARACTER and score >= character:
                found.append((0, -score, name))
            elif category == GENERAL and score >= general:
                found.append((1, -score, name))
        found.sort()
        # "seen" is capped: it is kept with the image so a tag's confidence can be shown later, even for
        # tag files that were written before, or by, something else.
        top = dict(sorted(seen.items(), key=lambda item: -item[1])[:200])
        return {"tags": [name for _, _, name in found], "scores": {name: round(-s, 3) for _, s, name in found},
                "seen": top, "rating": rating}


_loaded: dict[tuple[str, str, str], Tagger] = {}
_load_lock = threading.Lock()


def tagger_folder(settings: dict[str, Any]) -> tuple[Path, str]:
    """(folder the files are or will be in, where they come from)."""
    local = (settings.get("tagger_path") or "").strip()
    if local:
        return Path(local), f"local folder {local}"
    repo = (settings.get("tagger_repo") or DEFAULT_REPO).strip()
    return data_dir() / "tagger" / repo.replace("/", "--"), repo


def status(settings: dict[str, Any]) -> dict[str, Any]:
    """Whether the tagger is on disk, without loading or downloading anything."""
    folder, source = tagger_folder(settings)
    ready = (folder / MODEL_FILE).is_file() and (folder / TAGS_FILE).is_file()
    device = "cpu" if settings.get("tagger_device") == "cpu" else "auto"
    loaded = _loaded.get((str(folder), source, device))
    return {"ready": ready, "device_setting": device,
            # Known only once the tagger has been loaded: which of the two it is really running on.
            "device": loaded.device if loaded else None, "source": source, "folder": str(folder), "local": bool((settings.get("tagger_path") or "").strip()),
            "general": float(settings.get("tagger_general", 0.35)), "character": float(settings.get("tagger_character", 0.85))}


def known_tags(settings: dict[str, Any]) -> set[str] | None:
    """Every tag the tagger knows, read from its tag list without loading the model. None if it is not on disk."""
    folder, _ = tagger_folder(settings)
    try:
        with open(folder / TAGS_FILE, newline="", encoding="utf-8") as handle:
            return {tidy(row["name"]).lower() for row in csv.DictReader(handle) if int(row["category"]) != RATING}
    except (OSError, KeyError, ValueError):
        return None


def get_tagger(settings: dict[str, Any]) -> Tagger:
    """Load the tagger, downloading it the first time. Slow the first time, instant after."""
    folder, source = tagger_folder(settings)
    device = "cpu" if settings.get("tagger_device") == "cpu" else "auto"
    key = (str(folder), source, device)
    with _load_lock:
        if key in _loaded:
            return _loaded[key]
        if not ((folder / MODEL_FILE).is_file() and (folder / TAGS_FILE).is_file()):
            if (settings.get("tagger_path") or "").strip():
                raise TaggerError(f"The tagger folder {folder} needs both {MODEL_FILE} and {TAGS_FILE}.")
            try:
                from huggingface_hub import hf_hub_download

                folder.mkdir(parents=True, exist_ok=True)
                for name in (TAGS_FILE, MODEL_FILE):
                    hf_hub_download(source, name, local_dir=str(folder))
            except Exception as exc:  # noqa: BLE001 - offline, blocked, or the repository moved
                logger.warning("Tagger download from %s failed: %s", source, exc)
                raise TaggerError(
                    f"The tagger could not be downloaded from {source} ({type(exc).__name__}). Check the internet "
                    f"connection, or download {MODEL_FILE} and {TAGS_FILE} yourself and set their folder as the "
                    "tagger folder in the Candy Shop tab.") from exc
        _loaded[key] = Tagger(folder, source, device)
        return _loaded[key]


# -- the model's check -----------------------------------------------------

CHECK_SYSTEM = (
    "You are checking a list of automatic tags against one image. The tags came from an image tagger, which is "
    "usually right and sometimes wrong.\n"
    "- Put a tag in \"remove\" only when the image clearly shows it is wrong: the thing is not there, or it is "
    "plainly a different color, number or kind.\n"
    "- When a wrong tag has an obvious right one of the same sort (red hair that is clearly orange hair, 1girl "
    "that is clearly 2girls), put the pair in \"replace\" instead of \"remove\". Write the new tag in the same "
    "short tag style as the others.\n"
    "- If you are not sure, keep the tag. A tag for something small, partly hidden or hard to see stays.\n"
    "- Never judge a tag by taste or wording. Do not add tags for things the list misses; that is not the job.\n"
    "Reply with one JSON object: {\"remove\": [...], \"replace\": [{\"from\": ..., \"to\": ...}]}. "
    "Both lists are empty when every tag is acceptable."
)


def check_schema(tags: list[str]) -> dict[str, Any]:
    """The reply may only name tags that are in the list, which is enforced where the server supports it."""
    one = {"type": "string", "enum": tags}
    return {
        "type": "object",
        "properties": {
            "remove": {"type": "array", "items": one},
            "replace": {"type": "array", "items": {
                "type": "object", "properties": {"from": one, "to": {"type": "string"}},
                "required": ["from", "to"], "additionalProperties": False}},
        },
        "required": ["remove", "replace"], "additionalProperties": False,
    }


def check_messages(tags: list[str], image_url: str, note: str = "", scores: dict[str, float] | None = None) -> list[dict[str, Any]]:
    text = "Tags to check: " + ", ".join(tags)
    # Where the tagger itself was unsure is where its mistakes are, so the model is pointed there.
    doubtful = sorted(((float(scores[t]), t) for t in tags if scores and t in scores and float(scores[t]) < 0.6))[:12]
    if doubtful:
        text += "\nThe tagger was least sure about: " + ", ".join(f"{t} ({round(s * 100)}%)" for s, t in doubtful) + "."
    if note.strip():
        text += "\n\n" + KNOWN_FACTS.format(note=note.strip())
    return [{"role": "system", "content": CHECK_SYSTEM},
            {"role": "user", "content": [text_part(text), image_part(image_url)]}]


def apply_check(tags: list[str], reply: str, protected: set[str], vocabulary: set[str] | None) -> dict[str, Any]:
    """Turn the model's reply into changes, keeping only the ones that are safe to make.

    Returns {"tags", "removed", "replaced", "refused"}. A reply that would strip more than half the
    tags is refused whole: that is a model misreading the image or the task, not a tagger that bad.
    """
    out = {"tags": list(tags), "removed": [], "replaced": [], "refused": ""}
    try:
        start, end = reply.find("{"), reply.rfind("}")
        data = json.loads(reply[start:end + 1])
        remove = [str(t).strip() for t in (data.get("remove") or [])]
        replace = [(str(p.get("from", "")).strip(), tidy(str(p.get("to", "")).strip().lower()))
                   for p in (data.get("replace") or []) if isinstance(p, dict)]
    except (ValueError, AttributeError, TypeError):
        out["refused"] = "The model's reply could not be read, so no tag was changed."
        return out
    have = {t.lower(): t for t in tags}
    guarded = {t.lower() for t in protected}
    swaps: dict[str, str] = {}
    for old, new in replace:
        key = old.lower()
        if key not in have or key in guarded or not new or new == key:
            continue
        if new in have:
            remove.append(old)                    # the right tag is already there: just drop the wrong one
        elif (vocabulary is None and len(new.split()) <= 4) or (vocabulary is not None and new in vocabulary):
            swaps[key] = new                      # only real tags may come in
        else:
            remove.append(old)
    drop = {t.lower() for t in remove if t.lower() in have and t.lower() not in guarded} - set(swaps)
    if len(drop) + len(swaps) > max(1, len(tags) // 2):
        out["refused"] = (f"The model wanted to change {len(drop) + len(swaps)} of {len(tags)} tags. That is more "
                          "than half, so nothing was changed. Check this image by hand.")
        return out
    kept: list[str] = []
    for tag in tags:
        key = tag.lower()
        if key in drop:
            out["removed"].append(tag)
        elif key in swaps:
            out["replaced"].append([tag, swaps[key]])
            kept.append(swaps[key])
        else:
            kept.append(tag)
    out["tags"] = kept
    return out


async def check_tags(client: ModelClient, snapshot: dict[str, Any], image_url: str, tags: list[str], note: str,
                     protected: set[str], vocabulary: set[str] | None, scores: dict[str, float] | None = None) -> dict[str, Any]:
    """One request with one image: which of these tags are clearly wrong?"""
    # Judging is the Taste Tester's job, here as everywhere: it is the model chosen for saying yes or no about an
    # image. It does not think first, so a long tag list cannot use up the reply before the answer starts.
    reply = await client.complete(
        snapshot["verifier_model"], check_messages(tags, image_url, note, scores),
        sampling={**snapshot["sampling"], "temperature": 0.0}, max_tokens=120 + 12 * len(tags),
        schema=("tag_check", check_schema(tags)))
    if not reply.text:
        raise ModelServerError("reply", reply.why_empty() or "The model gave no answer about the tags.")
    return apply_check(tags, reply.text, protected, vocabulary)


CONFIRM_SYSTEM = ("You answer one question about one image with a single word: yes or no. Say yes only when the "
                  "image clearly shows it.")
CONFIRM_LOW, CONFIRM_HIGH = 0.20, 0.50     # the tagger's doubtful band: below its bar but close, or only just over it
CONFIRM_MOST = 12                          # questions per image, the ones nearest the bar first
# How much "yes" adds a near-miss, and how little drops a written tag. Adding takes a very sure yes: the Captioner
# treats a tag as a hint, so a tag added in error ("looking at viewer" on a sideways glance) becomes a wrong caption.
ADD_AT, DROP_AT = 0.9, 0.25


def doubtful_tags(tags: list[str], scores: dict[str, float], bar: float, never: list[str]) -> tuple[list[str], list[str]]:
    """(tags written although the tagger was unsure, tags left out although it nearly wrote them)."""
    have = {_same(t) for t in tags}
    blocked = [_same(p) for p in never if p != DROP_GENERAL]
    shaky = sorted((abs(float(scores[t]) - bar), t) for t in tags if t in scores and float(scores[t]) < CONFIRM_HIGH)
    missed = sorted((bar - float(s), t) for t, s in scores.items()
                    if CONFIRM_LOW <= float(s) < bar and _same(t) not in have
                    and not any(fnmatch.fnmatchcase(_same(t), pattern) for pattern in blocked))
    picked = sorted([(d, "w", t) for d, t in shaky] + [(d, "m", t) for d, t in missed])[:CONFIRM_MOST]
    return [t for _, kind, t in picked if kind == "w"], [t for _, kind, t in picked if kind == "m"]


async def confirm_tags(client: ModelClient, snapshot: dict[str, Any], image_url: str, tags: list[str],
                       scores: dict[str, float], bar: float, protected: set[str], never: list[str]) -> dict[str, Any]:
    """Ask yes or no about each doubtful tag. Returns {"tags", "added", "removed"}.

    The model can only confirm a real tag the tagger already half saw, or reject one it only just wrote;
    it never comes up with a tag of its own.
    """
    shaky, missed = doubtful_tags(tags, scores, bar, never)
    guarded = {_same(t) for t in protected}

    async def ask(tag: str) -> float:
        question = f"Does the tag \"{tag}\" correctly describe something visible in this image? Answer yes or no."
        reply = await client.complete(
            snapshot["verifier_model"],
            [{"role": "system", "content": CONFIRM_SYSTEM}, {"role": "user", "content": [image_part(image_url), text_part(question)]}],
            sampling={**snapshot["sampling"], "temperature": 0.0}, max_tokens=4, want_logprobs=True, top_logprobs=10)
        return yes_probability(reply.text, reply.tokens)[0]

    asked = [t for t in shaky if _same(t) not in guarded] + missed
    answers = dict(zip(asked, await asyncio.gather(*(ask(t) for t in asked)))) if asked else {}
    removed = [t for t in shaky if t in answers and answers[t] <= DROP_AT]
    added = [t for t in missed if answers[t] >= ADD_AT]
    kept = [t for t in tags if t not in removed] + added
    return {"tags": kept, "added": added, "removed": removed}


def undo_change(project: Project, image: dict[str, Any], tag: str) -> None:
    """Put back a tag the model removed, the original of one it replaced, or take out one it added."""
    record = dict(image.get("tagging") or {})
    tags = split_tags(project.read_tags(image))
    if tag in (record.get("added") or []):
        project.write_tags(image, ", ".join(t for t in tags if t != tag), "removed a tag the model had added")
        project.store.update_image(image["id"], tagging={**record, "added": [t for t in record["added"] if t != tag]})
        return
    removed = [t for t in record.get("removed") or [] if t != tag]
    replaced = []
    for old, new in record.get("replaced") or []:
        if old == tag:
            tags = [old if t == new else t for t in tags]
        else:
            replaced.append([old, new])
    if len(removed) != len(record.get("removed") or []) and tag not in tags:
        tags.append(tag)
    project.write_tags(image, ", ".join(tags), "restored a tag the model had changed")
    project.store.update_image(image["id"], tagging={**record, "removed": removed, "replaced": replaced})


class TagJob:
    """Tag the images, then let the model check the tags. Either half can run alone."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient,
                 tagger_factory: Callable[[dict[str, Any]], Any] = get_tagger):
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.tagger_factory = client_factory, tagger_factory
        self.state, self.message, self.step = "idle", "", ""
        self.steps = self.step_number = self.step_done = self.step_total = 0
        self.written = self.changed = self.failed = 0
        self.note = ""
        self._stop = False
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "message": self.message, "step": self.step, "steps": self.steps,
                "step_number": self.step_number, "step_done": self.step_done, "step_total": self.step_total,
                "written": self.written, "changed": self.changed, "failed": self.failed, "note": self.note}

    def _tell(self) -> None:
        self.publish({"type": "tag_progress", **self.status()})

    def start(self, scope: str = "missing", check: bool = True) -> None:
        if self.busy:
            raise RuntimeError("Tagging is already running.")
        self.state, self._stop = "running", False
        self._task = asyncio.create_task(self._run(scope, check))

    def stop(self) -> None:
        self._stop = True

    async def wait(self) -> None:
        if self._task:
            await self._task

    def _images(self) -> list[dict[str, Any]]:
        return [i for i in self.project.store.images() if not (i.get("health") or {}).get("unreadable")]

    async def _run(self, scope: str, check: bool) -> None:
        """scope: "missing" tags images with no tag file, "all" tags every image again, "none" only checks,
        "scores" changes no tag file and only records how sure the tagger is about each tag."""
        project, store = self.project, self.project.store
        ds = store.settings()
        background = ds.get("background", "#ffffff")
        general, character = float(self.app.get("tagger_general", 0.35)), float(self.app.get("tagger_character", 0.85))
        first, never = tag_rules(ds)
        images = self._images()
        # "missing" also takes an image whose picture was replaced after it was tagged: those tags describe the old one.
        measure_only = scope == "scores"
        locked = bool(ds.get("tags_locked"))
        if locked and scope == "all":
            scope = "missing"          # "tag every image again" would replace the very files the lock protects
            self.note = "Your tag files are locked, so only images with no tag file were tagged."
        if measure_only:
            # Tag files that are already there, whoever wrote them, and that have no confidence on record yet.
            to_tag, check = [i for i in images if project.tags_path(i).exists() and not (i.get("tagging") or {}).get("scores")], False
        else:
            # A locked tag file is never replaced, not even one whose picture has since been swapped.
            to_tag = [] if scope == "none" else [i for i in images if scope == "all" or not project.tags_path(i).exists()
                                                 or (not locked and (i.get("tagging") or {}).get("stale"))]
        confirm = bool(check and not measure_only and auto_settings(ds)["confirm_tags"])
        self.steps = (1 if to_tag else 0) + (1 if check else 0)
        self.step_number = 0
        vocabulary: set[str] | None = None
        try:
            if to_tag:
                self.step, self.step_done, self.step_total, self.step_number = "Loading the tagger", 0, len(to_tag), 1
                self._tell()
                tagger = await asyncio.to_thread(self.tagger_factory, self.app)
                vocabulary = getattr(tagger, "vocabulary", None)
                self.step = f"{'Measuring' if measure_only else 'Tagging'} each image (on the {getattr(tagger, 'device', 'CPU')})"
                if getattr(tagger, "wanted_gpu", False) and getattr(tagger, "device", "CPU") == "CPU":
                    self.note = ("The tagger is running on the CPU because the graphics card could not be used. It still "
                                 "works, only slower. An up-to-date NVIDIA driver is what it usually needs.")
                for image in to_tag:
                    if self._stop:
                        break
                    try:
                        result = await asyncio.to_thread(tagger.tag, project.path(image), general, character, background)
                        if measure_only:
                            record = dict(store.image(image["id"]).get("tagging") or {})
                            record.pop("stale", None)
                            record["scores"] = result.get("seen") or result.get("scores") or {}
                            store.update_image(image["id"], tagging=record)
                            self.written += 1
                            self.step_done += 1
                            self._tell()
                            continue
                        project.write_tags(image, ", ".join(arrange(result["tags"], first, never, result.get("seen") or result.get("scores"))), "tagged again by the tagger")
                        store.update_image(image["id"], tagging={
                            "by": getattr(tagger, "source", "tagger"), "at": time.time(), "count": len(result["tags"]),
                            "scores": result.get("seen") or result.get("scores") or {}, "by_hand": [],
                            "removed": [], "replaced": [], "checked_by": "", "refused": ""})
                        self.written += 1
                    except (OSError, ValueError) as exc:
                        self.failed += 1
                        logger.warning("Tagging %s failed: %s", image["rel"], exc)
                    self.step_done += 1
                    self._tell()
            # Tag files from elsewhere follow the dataset's lists too, before the model looks at them.
            fresh = {i["id"] for i in to_tag}
            if not measure_only:
                await asyncio.to_thread(apply_rules, project, fresh if locked else None)
            if check and not self._stop:
                await self._check(scope, fresh, vocabulary, background, confirm, general, only_fresh=locked)
            parts = []
            if measure_only:
                parts.append(f"confidence recorded for {self.written} image{'s' if self.written != 1 else ''}; no tag file was changed")
            elif to_tag:
                parts.append(f"{self.written} tag file{'s' if self.written != 1 else ''} written")
            if check:
                parts.append(f"{self.changed} image{'s' if self.changed != 1 else ''} had a tag struck or corrected")
            if self.failed:
                parts.append(f"{self.failed} could not be done")
            self.state = "stopped" if self._stop else "done"
            self.message = ("Stopped: " if self._stop else "Labels on: ") + (", ".join(parts) if parts else "nothing needed doing") + "."
        except TaggerError as exc:
            self.state, self.message = "failed", str(exc)
        except ModelServerError as exc:
            self.state, self.message = "failed", str(exc)
        except Exception as exc:  # noqa: BLE001
            self.state, self.message = "failed", f"Unexpected error ({type(exc).__name__}: {exc})."
        finally:
            try:
                # Captions written before the tags changed are compared with the new tags.
                from .wordlists import load_wordlists
                await asyncio.to_thread(refresh_tag_signals, project, self.app, load_wordlists())
            except Exception as exc:  # noqa: BLE001 - scoring must never hide how the job itself ended
                logger.warning("Could not refresh Flavor Clash after tagging: %s", exc)
            self._tell()

    async def _check(self, scope: str, just_tagged: set[int], vocabulary: set[str] | None, background: str,
                     confirm: bool = False, bar: float = 0.35, only_fresh: bool = False) -> None:
        project, store = self.project, self.project.store
        snapshot = build_snapshot(project, self.app)
        if not snapshot["model"]:
            raise ModelServerError("reply", "Pick a Captioner model in the Candy Shop tab before checking tags.")
        if vocabulary is None:
            # Checking tags that came from elsewhere: use the tagger's list of real tags if it is already on disk.
            try:
                vocabulary = (await asyncio.to_thread(self.tagger_factory, self.app)).vocabulary if status(self.app)["ready"] else None
            except TaggerError:
                vocabulary = None
        todo = []
        for image in self._images():
            if not project.tags_path(image).exists():
                continue
            # Everything just tagged, and every tag file the model has not looked at yet (yours included).
            # With the tag files locked, only the ones written in this run are the model's to change.
            if image["id"] in just_tagged or (not only_fresh and not (image.get("tagging") or {}).get("checked_by")):
                todo.append(image)
        self.step, self.step_done, self.step_total = "The model is checking the tags", 0, len(todo)
        self.step_number += 1
        self._tell()
        if not todo:
            return
        first, never = tag_rules(store.settings())
        protected = set(first) | set(split_tags(snapshot.get("trigger") or ""))
        long_side = int(snapshot["sampling"].get("long_side", 1536))
        gate = asyncio.Semaphore(max(1, min(8, int(store.settings().get("parallel", 4)))))
        client = self.client_factory(self.app)

        async def one(image: dict[str, Any]) -> None:
            async with gate:
                if self._stop:
                    return
                tags = split_tags(project.read_tags(image))
                if tags:
                    try:
                        url = await asyncio.to_thread(prepare_data_url, project.path(image), long_side, background)
                        scores = (image.get("tagging") or {}).get("scores") or {}
                        settled = {"added": [], "removed": []}
                        if confirm and scores:
                            # First the tagger's own doubts, one yes or no each; then the model reads the whole list.
                            settled = await confirm_tags(client, snapshot, url, tags, scores, bar, protected, never)
                            tags = settled["tags"]
                        result = await check_tags(client, snapshot, url, tags, image.get("note") or "", protected, vocabulary, scores)
                        result["removed"] = settled["removed"] + result["removed"]
                        result["added"] = [t for t in settled["added"] if t in result["tags"]]
                    except ModelServerError as exc:
                        if exc.kind == "connect":
                            self._stop = True       # the server is gone: let the other images finish quickly
                            raise
                        result = {"tags": tags, "removed": [], "replaced": [], "added": [], "refused": str(exc)}
                        self.failed += 1
                    if result["removed"] or result["replaced"] or result.get("added"):
                        project.write_tags(image, ", ".join(result["tags"]), "tags checked by the model")
                        self.changed += 1
                    record = dict(store.image(image["id"]).get("tagging") or {})
                    record.update(removed=result["removed"], replaced=result["replaced"], added=result.get("added") or [], refused=result["refused"],
                                  checked_by=snapshot["verifier_model"], checked_at=time.time())
                    store.update_image(image["id"], tagging=record)
                self.step_done += 1
                self._tell()

        try:
            # Every image is allowed to finish before the client is closed, even when one of them failed.
            results = await asyncio.gather(*(one(image) for image in todo), return_exceptions=True)
        finally:
            await client.close()
        for result in results:
            if isinstance(result, BaseException):
                self._stop = False
                raise result
