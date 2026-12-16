"""Candy Factory (Run), build piece 5: the real batch run over a folder, step after step.

The steps are design doc 4's, section 7: the owner's hints, the tagger, the tag check, the owner's review with
tag notes, the caption, the code checks and the export. The tagger, the tag check and the review live in Label
Maker (Tags); Candy Factory shows where each stands, starts the tag check, and then stops: the captions are
written only when the owner clicks, after the review.

The caption step is this module: every image, a few at a time, one request each, with its reviewed tags (or its
tag file, when the tags were not checked or the check is out of date) and its hint. The recipe is the one chosen
here, or the default for the dataset's kind. A caption is kept in the app, with exactly what was sent, until the
owner saves it (build piece 4, `save_files`): then it goes into `picture_nl.txt`, and the reviewed tags into
`picture.txt`, with the old files kept in each image's history. The code checks flag; they never change a caption.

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

from . import apples, checks, tagcheck
from .capstep import DEFAULT_LIMIT, write_caption, write_sheet
from .client import ModelClient, ModelServerError
from .config import model_settings, requests_at_once
from .dataset import Project
from .imaging import prepare_data_url
from .recipes import KINDS, RECIPE_KEYS, default_id, load_recipes, named, ready, sheet_key, sheet_text, style_tags_in, styled, two_step, user_text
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


def run_recipe(project: Project) -> dict[str, Any]:
    """The recipe a run uses, with the character's name to write when the dataset asks for it, and the dataset's
    style tag names, so the caption is told which of an image's tags are style tags."""
    return styled(named(caption_recipe(project.store.settings()), tagcheck.caption_name(project)), tagcheck.style_names(project))


def image_input(project: Project, image: dict[str, Any]) -> tuple[str, str, str]:
    """(tags to send, where they came from, hint) for one image's caption, as things stand now.

    The reviewed list from Label Maker (Tags) when the image's tags were checked and the check still matches its
    tag file and hint; otherwise the tag file as it is. Never the trigger word."""
    held = tagcheck.held_tags(project)
    hint = " ".join((image.get("note") or "").split())
    now = split_tags(project.read_tags(image))
    record = image.get("tagcheck") or {}
    if record.get("check"):
        stale = tagcheck.out_of_date(record, now, image.get("note") or "", tagcheck.known_facts(project))
        if not stale:
            final = tagcheck.final_tags(record, tagcheck.first_tags(project), held)
            return ", ".join(tagcheck.for_model(final, held)), "reviewed", hint
        return ", ".join(tagcheck.for_model(now, held)), f"tag file (the tag check is out of date: {stale})", hint
    return ", ".join(tagcheck.for_model(now, held)), "tag file (not checked)" if now else "none", hint


def sheet_stale(image: dict[str, Any], recipe: dict[str, Any], hint: str, facts: str) -> str:
    """Why this image's fact sheet cannot be used by this recipe's step 2, or "" when it can. A fact sheet goes out
    of date only with what step 1 was given: the image (a replaced picture clears it), the image's hint, the dataset
    hint, and the wording of step 1 itself. A changed tag or caption prompt leaves it good."""
    sheet = image.get("factsheet") or {}
    if not sheet.get("at"):
        return "no fact sheet yet"
    if sheet.get("error") or not (sheet.get("text") or "").strip():
        return "the fact sheet failed"
    if sheet.get("hint") != hint:
        return "the hint changed"
    if sheet.get("facts") != facts:
        return "the dataset hint changed"
    if sheet.get("key") != sheet_key(recipe):
        return "the fact sheet prompt changed"
    return ""


def out_of_date(project: Project, image: dict[str, Any]) -> str:
    """Why this image's caption no longer matches its tags or hint, or "" when it still does."""
    record = image.get("captionrun") or {}
    if not record.get("at"):
        return ""
    tags, _, hint = image_input(project, image)
    reasons = []
    wrote = record.get("recipe") or {}
    if two_step(wrote):
        # The caption was written from a fact sheet: it is out of date when that fact sheet has been replaced.
        if (record.get("sheet") or {}).get("at") != (image.get("factsheet") or {}).get("at"):
            reasons.append("the fact sheet changed")
    # The recipe that wrote it, edited since. (Another recipe being picked now does not make a caption out of date.)
    now = next((r for r in load_recipes() if r["id"] == wrote.get("id")), None) if wrote.get("id") else None
    if now and any((now.get(key) or "") != (wrote.get(key) or "") for key in RECIPE_KEYS if key not in ("id", "name", "kind", "thinking")):
        reasons.append("the recipe's prompts changed")
    if tagcheck.caption_name(project) != (record.get("character_name") or ""):
        reasons.append("the name to write in captions changed")
    if split_tags(tags) != split_tags(record.get("tags") or ""):
        reasons.append("the tags changed")
    elif style_tags_in(run_recipe(project), tags) != list(record.get("styles") or []) and (wrote.get("kind") != "style"):
        # Written before the caption step was told which tags are style tags, or with another Styles list.
        reasons.append("the style tags to name changed")
    if hint != (record.get("hint") or ""):
        reasons.append("the hint changed")
    if tagcheck.known_facts(project) != (record.get("facts") or ""):
        reasons.append("the dataset hint changed")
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
        flags = checks.check(caption, banned, image.get("note") or "", (record.get("character_name") or "") if caption else "",
                             record.get("styles") or [])
        in_file = project.read_caption(image)
        out.append({
            "file": "same" if caption and in_file == caption.strip() else "other" if in_file else "none",
            "saved_at": (record.get("saved") or {}).get("at"),
            "id": image["id"], "rel": image["rel"], "hint": bool((image.get("note") or "").strip()),
            "done": bool(record.get("at")), "caption": caption, "words": record.get("words") or 0,
            "error": record.get("error") or "", "partial": record.get("partial") or "",
            "recipe": (record.get("recipe") or {}).get("name") or "", "tags_from": record.get("tags_from") or "",
            "shown": record.get("shown"), "seconds": record.get("seconds"), "thinking": record.get("thinking_asked"),
            "thought": record.get("thought"), "at": record.get("at"),
            "two_step": two_step(record.get("recipe") or {}), "sheet": (image.get("factsheet") or {}).get("text") or "",
            "sheet_seconds": (record.get("sheet") or {}).get("seconds"),
            "flags": flags, "flag_line": checks.summary(flags) if flags else "",
            "stale": out_of_date(project, image),
            # The caption check (Bad Apples): what it found on this caption, and whether the caption changed since.
            "critique": apples.critique(project, image) if caption or in_file else None,
        })
    out.sort(key=lambda row: natural_key(row["rel"]))
    return out


def todo(project: Project, scope: str, ids: list[int] | None = None) -> list[dict[str, Any]]:
    """The images a run takes. scope "new": no caption yet, a failed one, or an out-of-date one. "all": every image.
    "failed": only the images whose last try failed (most often the model used all its thinking room).
    With `ids`, only those images, whatever their state (the Sorting Table's "Write it again")."""
    images = []
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable") or image.get("missing"):
            continue
        if ids is not None:
            if image["id"] in ids:
                images.append(image)
            continue
        record = image.get("captionrun") or {}
        if scope == "failed":
            if record.get("error"):
                images.append(image)
        elif scope == "all" or not written(record) or record.get("error") or out_of_date(project, image):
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
        self.step, self.step_number, self.steps, self.step_done, self.step_total = "", 1, 1, 0, 0
        self.fresh_sheets = False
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
                "step": self.step, "step_number": self.step_number, "steps": self.steps, "step_done": self.done if self.steps == 2 and self.step_number == 2 else self.step_done, "step_total": self.step_total,
                "stopping": self._stop and self.busy,
                "in_flight": [self._card(c) for _, c in sorted(self.in_flight.items(), key=lambda item: item[1]["order"])]}

    def _tell(self) -> None:
        self.publish({"type": "factory_progress", **self.status()})

    def start(self, images: list[dict[str, Any]], recipe: dict[str, Any], fresh_sheets: bool = False) -> None:
        """`fresh_sheets`: for a two-step recipe, make every fact sheet again, even one that is still good."""
        if self.busy:
            raise FactoryError("The captions are already being written.")
        if not self.app.get("model"):
            raise FactoryError("No model is chosen. Pick one in the Candy Shop (Connect) tab first.")
        if (why := ready(recipe)):
            raise FactoryError(why)
        if not images:
            raise FactoryError("Every image already has a caption that is up to date. Choose \"Every image\" to write them all again.")
        self.recipe = copy.deepcopy(recipe)
        self.fresh_sheets = bool(fresh_sheets)
        self.steps = 2 if two_step(recipe) else 1
        self.step, self.step_number, self.step_done, self.step_total = "", 1, 0, 0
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
        facts = tagcheck.known_facts(project)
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
                sheet = None
                if two_step(recipe):
                    # Step 2 uses the fact sheet step 1 left for this image. One that is missing or no longer fits
                    # (the hint changed while the run was going) fails here; it is never made on the side.
                    sheet = image.get("factsheet") or {}
                    why = sheet_stale(image, recipe, hint, facts)
                    if why:
                        sheet = {"at": sheet.get("at"), "text": "", "seconds": 0.0, "request": sheet.get("request"),
                                 "error": sheet.get("error") or f"it could not be used: {why}."}
                result = await write_caption(client, model, recipe, url, tags, hint, None, http_url=http_url,
                                             on_text=lambda t: live("text", t), on_think=lambda t: live("thinking", t),
                                             limit=DEFAULT_LIMIT, settings=settings, facts=facts, sheet=sheet)
                record = {
                    "at": time.time(), "model": model, "settings": settings,
                    "recipe": {k: recipe.get(k) for k in RECIPE_KEYS}, "character_name": recipe.get("character_name") or "",
                    "sheet": {k: (sheet or {}).get(k) for k in ("at", "text", "seconds")} if sheet is not None else None,
                    "tags": tags, "tags_from": tags_from, "hint": hint, "facts": facts, "styles": style_tags_in(recipe, tags),
                    "message": user_text(recipe, tags, hint, facts, (sheet or {}).get("text") or ""),
                    "thinking_asked": bool((recipe.get("thinking") or {}).get("caption")),
                    **{k: result.get(k) for k in ("caption", "thinking", "thought", "seconds", "words", "error", "request", "shown", "partial")},
                }
                store.update_image(image_id, captionrun=record)
            finally:
                self.in_flight.pop(image_id, None)
            self.done += 1
            self.failed += 1 if result["error"] else 0
            self._settle()

        async def look(order: int, image_id: int) -> None:
            """Step 1 for one image: the model sees the image and the hints, no tags, and fills in the fact sheet."""
            image = store.image(image_id)
            if not image or image.get("missing"):
                self.step_done += 1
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
                hint = " ".join((image.get("note") or "").split())
                url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]), background)
                http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                result = await write_sheet(client, model, recipe, url, hint, None, http_url=http_url,
                                           on_text=lambda t: live("text", t), on_think=lambda t: live("thinking", t),
                                           limit=DEFAULT_LIMIT, settings=settings, facts=facts)
                store.update_image(image_id, factsheet={
                    "at": time.time(), "model": model, "settings": settings, "hint": hint, "facts": facts, "key": sheet_key(recipe),
                    "recipe": recipe.get("name"), "message": sheet_text(recipe, hint, facts),
                    "thinking_asked": bool((recipe.get("thinking") or {}).get("sheet")),
                    **{k: result.get(k) for k in ("text", "thinking", "thought", "seconds", "error", "request", "partial")}})
            finally:
                self.in_flight.pop(image_id, None)
            self.step_done += 1
            self._settle()

        async def worker(todo: list[tuple[int, int]], each: Callable[[int, int], Any]) -> None:
            while todo and not self._stop and not trouble:
                if not self._go.is_set():
                    await self._go.wait()
                    continue                      # check again: the run may have been stopped while paused
                order, image_id = todo.pop(0)
                try:
                    await each(order, image_id)
                except Exception as exc:  # noqa: BLE001 - the others finish what they hold, then the run ends
                    trouble.append(exc)

        try:
            if two_step(recipe):
                # Step 1 over every image before step 2 starts on any. A fact sheet that is still good is kept.
                need = []
                for order, image_id in queue:
                    image = store.image(image_id)
                    if image and not image.get("missing") and (self.fresh_sheets or sheet_stale(
                            image, recipe, " ".join((image.get("note") or "").split()), facts)):
                        need.append((order, image_id))
                kept = len(queue) - len(need)
                self.step, self.step_number = "looking at each image and filling in its fact sheet", 1
                self.step_done, self.step_total = 0, len(need)
                self._tell()
                if need:
                    await asyncio.gather(*(worker(need, look) for _ in range(min(self.at_once, len(need)))))
                if trouble:
                    raise trouble[0]
                self.step, self.step_number = "writing the captions from the fact sheets" + (
                    f" ({kept} fact sheet{'s' if kept != 1 else ''} still good and reused)" if kept else ""), 2
                self.step_done, self.step_total = 0, len(queue)
                self._tell()
            await asyncio.gather(*(worker(queue, one) for _ in range(min(self.at_once, len(queue)))))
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


# -- piece 4: saving to the files, and the step-by-step export ------------------------------

def to_save(project: Project, image: dict[str, Any]) -> str:
    """Why an image's caption cannot be saved now ("" when it can): not written, failed, cut off or out of date."""
    record = image.get("captionrun") or {}
    if not record.get("caption"):
        return "failed" if record.get("at") else "not written"
    if record.get("error"):
        return "cut off"
    if out_of_date(project, image):
        return "out of date"
    return ""


def save_plan(project: Project) -> dict[str, Any]:
    """What "Save to the files" would do now, for the page to show before it asks."""
    plan = {"new": 0, "replace": 0, "same": 0, "skipped": {"failed": [], "cut off": [], "out of date": []}}
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable") or image.get("missing"):
            continue
        why = to_save(project, image)
        if why in plan["skipped"]:
            plan["skipped"][why].append(image["rel"])
        if why:
            continue
        now = project.read_caption(image)
        caption = image["captionrun"]["caption"].strip()
        plan["same" if now == caption else "replace" if now else "new"] += 1
    for names in plan["skipped"].values():
        names.sort(key=natural_key)
    tags = [r for r in tagcheck.review_rows(project) if r["checked"] and not r.get("stale") and not r.get("in_file")]
    plan["tags"] = len(tags)
    return plan


def save_files(project: Project, image_ids: list[int] | None = None) -> dict[str, Any]:
    """Write each saved-ready caption into its picture_nl.txt, and the reviewed tags into the tag files.

    The owner's own step after the run. The old files are kept in each image's history. A caption that failed,
    was cut off, or is out of date is left alone and named. Returns the counts and the names skipped."""
    plan = save_plan(project)
    written = replaced = same = 0
    for image in project.store.images():
        if image_ids is not None and image["id"] not in image_ids:
            continue
        if (image.get("health") or {}).get("unreadable") or image.get("missing") or to_save(project, image):
            continue
        record = image["captionrun"]
        caption = record["caption"].strip()
        now = project.read_caption(image)
        if now == caption:
            same += 1
        else:
            project.write_caption(image, caption, "the caption from Candy Factory (Run) was saved")
            replaced += 1 if now else 0
            written += 1
        project.store.update_image(image["id"], captionrun={**record, "saved": {"at": time.time(), "text": caption}})
    tags = tagcheck.save_tags(project, image_ids)
    return {"captions": written, "replaced": replaced, "unchanged": same, "tags": tags, "skipped": plan["skipped"]}


def export_json(project: Project, app_settings: dict[str, Any], banned: list[str]) -> dict[str, Any]:
    """Every image's way through the steps, in order: hint, tags, tag check, tag notes, hand edits, the reviewed
    list, the caption with what was sent, the code checks, and whether it is in the files."""
    tags_by_rel = {image["rel"]: image for image in tagcheck.export_json(project, app_settings)["images"]}
    images = []
    for row in rows(project, banned):
        image = project.store.image(row["id"]) or {}
        record = image.get("captionrun") or {}
        tag_part = tags_by_rel.get(row["rel"])
        images.append({
            "rel": row["rel"], "hint": image.get("note") or "",
            "tag_file_now": project.read_tags(image),
            "tags": tag_part and {k: tag_part.get(k) for k in ("prompt", "original_tags", "held_back", "tags_sent", "tag_check",
                                                                 "tag_notes", "tag_notes_reply", "what_the_tag_notes_changed",
                                                                 "hand_edits", "final_tags", "out_of_date")},
            "caption": record.get("at") and {
                "recipe": (record.get("recipe") or {}).get("name"), "model": record.get("model"), "settings": record.get("settings"),
                "tags_sent": record.get("tags"), "tags_from": record.get("tags_from"), "hint_sent": record.get("hint"),
                "thinking_asked": record.get("thinking_asked"), "thinking_seen": record.get("thought"),
                "seconds": record.get("seconds"), "words": record.get("words"), "text": record.get("caption"),
                "error": record.get("error"), "request": record.get("request")},
            "code_checks": row["flags"], "out_of_date": row["stale"],
            "caption_file": {"same": "holds this caption", "other": "holds other text", "none": "none yet"}[row["file"]],
        })
    return {"dataset": str(project.folder), "exported": time.strftime("%Y-%m-%d %H:%M:%S"),
            "note": "Each image's steps in order. Every model request held one image. The trigger word is never sent. "
                    "The code checks only flag. Nothing was scored.", "banned_words": banned, "images": images}


def export_markdown(project: Project, app_settings: dict[str, Any], banned: list[str]) -> str:
    """The same, as one page to read top to bottom."""
    data = export_json(project, app_settings, banned)
    join = lambda items: ", ".join(items or []) or "(none)"      # noqa: E731
    lines = ["# CandyCaption: every image, step by step", "", f"- Dataset: {data['dataset']}", f"- Exported: {data['exported']}",
             f"- {data['note']}", f"- Banned words checked: {join(banned)}", ""]
    for image in data["images"]:
        lines += [f"## {image['rel']}", "", f"- Hint: {image['hint'] or '(none)'}", f"- Tag file now: {image['tag_file_now'] or '(none)'}"]
        tags = image["tags"]
        if tags:
            check = tags["tag_check"] or {}
            lines += [f"- Tag check ({tags['prompt']}), tags sent: {join(tags['tags_sent'])}"]
            if tags["held_back"]:
                lines.append(f"- Held back (the trigger word): {join(tags['held_back'])}")
            lines += ["", "```text", check.get("reply") or "(no reply)", "```", ""]
            if tags["tag_notes"]:
                lines += [f"- Tag notes: {tags['tag_notes']}", "", "```text", (tags["tag_notes_reply"] or {}).get("reply") or "(no reply)", "```", ""]
            hand = tags["hand_edits"] or {}
            if any(hand.values()):
                lines.append(f"- By hand: took out {join(hand.get('drop'))}; put back {join(hand.get('keep'))}; added {join(hand.get('add'))}")
            lines.append(f"- Reviewed tags: {join(tags['final_tags'])}" + (f" (out of date: {tags['out_of_date']})" if tags["out_of_date"] else ""))
        else:
            lines.append("- Tag check: not run")
        caption = image["caption"]
        if caption:
            lines += [f"- Caption: {caption['recipe']}, {caption['model']}, thinking asked {'on' if caption['thinking_asked'] else 'off'}, "
                      f"seen {'yes' if caption['thinking_seen'] else 'no'}, {caption['words']} words, {caption['seconds']} s",
                      f"- Tags sent ({caption['tags_from']}): {caption['tags_sent'] or '(none)'}", f"- Hint sent: {caption['hint_sent'] or '(none)'}",
                      "", caption["text"] or f"(no caption: {caption['error']})", ""]
            if caption["text"] and caption["error"]:
                lines.append(f"- Warning: {caption['error']}")
            if image["code_checks"]:
                lines += [f"- Code checks: {checks.summary(image['code_checks'])}", *[f"  - \"{f['sentence']}\"" for f in image["code_checks"]]]
            if image["out_of_date"]:
                lines.append(f"- Out of date: {image['out_of_date']} since it was written")
        else:
            lines.append("- Caption: not written yet")
        lines += [f"- Caption file: {image['caption_file']}", ""]
    return "\n".join(lines).rstrip() + "\n"
