"""Candy Factory (Run), build piece 5: the real batch run over a folder, step after step.

The steps are design doc 4's, section 7: the owner's hints, the tagger, the tag check, the owner's review with
tag notes, the caption, the code checks and the export. The tagger, the tag check and the review live in Label
Maker (Tags); Candy Factory shows where each stands, starts the tag check, and then stops: the captions are
written only when the owner clicks, after the review.

The caption step is this module: every image, a few at a time, one request each, with its reviewed tags (or its
tag file, when the tags were not checked or the check is out of date) and its hint. The recipe is the one chosen
here, or the default for the dataset's kind. A caption is kept in the app, with exactly what was sent; writing
`picture_nl.txt` is build piece 4. The code checks flag; they never change a caption.

A caption whose tags or hint changed after it was written is marked out of date, and the owner chooses when to
write it again. A failed image is marked; nothing is retried by itself. The run can be paused, resumed or
cancelled; captions in flight finish either way.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Any, Callable

from . import checks, tagcheck
from .capstep import DEFAULT_LIMIT, write_caption
from .client import ModelClient, ModelServerError
from .config import model_settings, requests_at_once
from .dataset import Project
from .imaging import prepare_data_url
from .recipes import KINDS, default_id, load_recipes, ready, user_text
from .store import natural_key
from .tagger import split_tags

logger = logging.getLogger(__name__)
TEXT_TAIL = 2000


class FactoryError(Exception):
    """The run cannot start. The message says why, in plain words."""


# -- which recipe, which tags -----------------------------------------------------

def dataset_kind(settings: dict[str, Any]) -> str:
    """Style, Character or Concept, as the dataset is set ("prefill_id" is the setting's old name)."""
    kind = str(settings.get("prefill_id") or "")
    return kind if kind in KINDS and kind else "style"


def caption_recipe(settings: dict[str, Any]) -> dict[str, Any]:
    """The caption recipe this dataset's run uses: the one picked in Candy Factory, or its kind's default."""
    recipes = [r for r in load_recipes() if r["step"] == "caption"]
    picked = str(settings.get("caption_recipe") or "")
    for recipe in recipes:
        if recipe["id"] == picked:
            return recipe
    wanted = default_id(dataset_kind(settings))
    return next(r for r in recipes if r["id"] == wanted)


def image_input(project: Project, image: dict[str, Any]) -> tuple[str, str, str]:
    """(tags to send, where they came from, hint) for one image's caption, as things stand now.

    The reviewed list from Label Maker (Tags) when the image's tags were checked and the check still matches its
    tag file and hint; otherwise the tag file as it is. Never the trigger word."""
    held = tagcheck.held_tags(project)
    hint = " ".join((image.get("note") or "").split())
    now = split_tags(project.read_tags(image))
    record = image.get("tagcheck") or {}
    if record.get("check"):
        stale = tagcheck.out_of_date(record, now, image.get("note") or "")
        if not stale:
            final = tagcheck.final_tags(record, tagcheck.first_tags(project), held)
            return ", ".join(tagcheck.for_model(final, held)), "reviewed", hint
        return ", ".join(tagcheck.for_model(now, held)), f"tag file (the tag check is out of date: {stale})", hint
    return ", ".join(tagcheck.for_model(now, held)), "tag file (not checked)" if now else "none", hint


def out_of_date(project: Project, image: dict[str, Any]) -> str:
    """Why this image's caption no longer matches its tags or hint, or "" when it still does."""
    record = image.get("captionrun") or {}
    if not record.get("at"):
        return ""
    tags, _, hint = image_input(project, image)
    reasons = []
    if split_tags(tags) != split_tags(record.get("tags") or ""):
        reasons.append("the tags changed")
    if hint != (record.get("hint") or ""):
        reasons.append("the hint changed")
    return " and ".join(reasons)


def written(record: dict[str, Any] | None) -> bool:
    return bool(record and record.get("caption"))


# -- what the page shows -------------------------------------------------------------

def rows(project: Project, banned: list[str]) -> list[dict[str, Any]]:
    """Every image with its caption, if it has one, laid out for the page. Thinking and the request are fetched
    one image at a time."""
    out = []
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable") or image.get("missing"):
            continue
        record = image.get("captionrun") or {}
        caption = record.get("caption") or ""
        flags = checks.check(caption, banned)
        out.append({
            "id": image["id"], "rel": image["rel"], "hint": bool((image.get("note") or "").strip()),
            "done": bool(record.get("at")), "caption": caption, "words": record.get("words") or 0,
            "error": record.get("error") or "", "partial": record.get("partial") or "",
            "recipe": (record.get("recipe") or {}).get("name") or "", "tags_from": record.get("tags_from") or "",
            "shown": record.get("shown"), "seconds": record.get("seconds"), "thinking": record.get("thinking_asked"),
            "thought": record.get("thought"), "at": record.get("at"),
            "flags": flags, "flag_line": checks.summary(flags) if flags else "",
            "stale": out_of_date(project, image),
        })
    out.sort(key=lambda row: natural_key(row["rel"]))
    return out


def todo(project: Project, scope: str) -> list[dict[str, Any]]:
    """The images a run takes. scope "new": no caption yet, a failed one, or an out-of-date one. "all": every image."""
    images = []
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable") or image.get("missing"):
            continue
        record = image.get("captionrun") or {}
        if scope == "all" or not written(record) or record.get("error") or out_of_date(project, image):
            images.append(image)
    images.sort(key=lambda image: natural_key(image["rel"]))
    return images


# -- the run ---------------------------------------------------------------------------

class CaptionRun:
    """The caption step over many images, a few at a time. Only one runs at a time."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient, image_base_url: str | None = None):
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.image_base_url = client_factory, image_base_url
        self.state, self.message = "idle", ""
        self.done = self.total = self.failed = 0
        self.at_once = requests_at_once(app_settings)
        self.recipe: dict[str, Any] = {}
        self.in_flight: dict[int, dict[str, Any]] = {}
        self._stop = False
        self._go = asyncio.Event()
        self._go.set()
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state in ("running", "paused")

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    @staticmethod
    def _card(card: dict[str, Any]) -> dict[str, Any]:
        return {"id": card["id"], "rel": card["rel"], "text": card["text"][-TEXT_TAIL:], "thinking": card["thinking"][-TEXT_TAIL:],
                "seconds": round(time.monotonic() - card["started"], 1)}

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "message": self.message, "done": self.done, "total": self.total, "failed": self.failed,
                "at_once": self.at_once, "recipe": self.recipe.get("name"), "pausing": self.paused and self.state == "running",
                "stopping": self._stop and self.busy,
                "in_flight": [self._card(c) for _, c in sorted(self.in_flight.items(), key=lambda item: item[1]["order"])]}

    def _tell(self) -> None:
        self.publish({"type": "factory_progress", **self.status()})

    def start(self, images: list[dict[str, Any]], recipe: dict[str, Any]) -> None:
        if self.busy:
            raise FactoryError("The captions are already being written.")
        if not self.app.get("model"):
            raise FactoryError("No model is chosen. Pick one in the Candy Shop (Connect) tab first.")
        if (why := ready(recipe)):
            raise FactoryError(why)
        if not images:
            raise FactoryError("Every image already has a caption that is up to date. Choose \"Every image\" to write them all again.")
        self.recipe = copy.deepcopy(recipe)
        self.state, self.message, self._stop = "running", "", False
        self._go.set()
        self.done = self.failed = 0
        self.total = len(images)
        self.at_once = requests_at_once(self.app)
        self.in_flight = {}
        self._task = asyncio.create_task(self._run([image["id"] for image in images]))

    def pause(self) -> None:
        """Start no new caption until resumed. The ones in flight finish."""
        if self.state == "running":
            self._go.clear()
            self._settle()

    def resume(self) -> None:
        if self.busy and self.paused:
            self._go.set()
            self.state = "running"
            self._tell()

    def stop(self) -> None:
        """Start no new caption. The ones in flight finish, and everything finished is kept."""
        self._stop = True
        self._go.set()
        self._tell()

    def _settle(self) -> None:
        """Once a pause has let the captions in flight finish, the run says it is paused."""
        if self.paused and not self.in_flight and self.state == "running" and not self._stop:
            self.state = "paused"
            self.message = f"Paused. {self.done} of {self.total} captions written; click Resume to go on."
        self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    async def _run(self, image_ids: list[int]) -> None:
        project, store = self.project, self.project.store
        background = store.settings().get("background", "#ffffff")
        settings = model_settings(self.app)
        model = self.app.get("model") or ""
        recipe = self.recipe
        client = self.client_factory(self.app)
        queue = list(enumerate(image_ids))
        trouble: list[BaseException] = []

        async def one(order: int, image_id: int) -> None:
            image = store.image(image_id)
            if not image or image.get("missing"):
                self.done += 1
                return
            card = {"order": order, "id": image_id, "rel": image["rel"], "text": "", "thinking": "", "started": time.monotonic(), "sent": 0.0}
            self.in_flight[image_id] = card
            self._tell()

            async def live(key: str, text: str) -> None:
                card[key] = text
                if time.monotonic() - card["sent"] >= 0.2:
                    card["sent"] = time.monotonic()
                    self.publish({"type": "factory_text", **self._card(card)})

            try:
                tags, tags_from, hint = image_input(project, image)
                url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]), background)
                http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                result = await write_caption(client, model, recipe, url, tags, hint, None, http_url=http_url,
                                             on_text=lambda t: live("text", t), on_think=lambda t: live("thinking", t),
                                             limit=DEFAULT_LIMIT, settings=settings)
                record = {
                    "at": time.time(), "model": model, "settings": settings,
                    "recipe": {k: recipe.get(k) for k in ("id", "name", "kind", "system", "request", "tags_line", "note_line", "thinking")},
                    "tags": tags, "tags_from": tags_from, "hint": hint, "message": user_text(recipe, tags, hint),
                    "thinking_asked": bool((recipe.get("thinking") or {}).get("caption")),
                    **{k: result.get(k) for k in ("caption", "thinking", "thought", "seconds", "words", "error", "request", "shown", "partial")},
                }
                store.update_image(image_id, captionrun=record)
            finally:
                self.in_flight.pop(image_id, None)
            self.done += 1
            self.failed += 1 if result["error"] else 0
            self._settle()

        async def worker() -> None:
            while queue and not self._stop and not trouble:
                if not self._go.is_set():
                    await self._go.wait()
                    continue                      # check again: the run may have been stopped while paused
                order, image_id = queue.pop(0)
                try:
                    await one(order, image_id)
                except Exception as exc:  # noqa: BLE001 - the others finish what they hold, then the run ends
                    trouble.append(exc)

        try:
            await asyncio.gather(*(worker() for _ in range(min(self.at_once, len(queue)))))
            if trouble:
                raise trouble[0]
            if self._stop and self.done < self.total:
                self.state, self.message = "stopped", f"Cancelled. {self.done} of {self.total} captions were written and kept."
            else:
                self.state = "done"
                self.message = f"{self.done} caption{'s' if self.done != 1 else ''} written"
                self.message += f", {self.failed} failed and marked." if self.failed else "."
        except ModelServerError as exc:
            self.state, self.message = "failed", f"{exc} {self.done} captions were written before that and kept."
        except Exception as exc:  # noqa: BLE001
            logger.error("Caption run failed", exc_info=exc)
            self.state, self.message = "failed", f"Unexpected error ({type(exc).__name__}: {exc}). {self.done} captions were kept."
        finally:
            await client.close()
            self.in_flight = {}
            self._go.set()
            self._tell()
