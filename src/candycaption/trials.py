"""Recipe tests: run recipes side by side over the same images, tags and seeds.

A test has arms. Each arm is one recipe, and every arm sees the same images with the same tags, the same
hints (or none) and the same seeds, so only the recipe differs. The work is done as a batch, a few requests
at a time (the Candy Shop's "Requests at once"), and nothing is written into the dataset folder. Each request
is still one image on its own.

Scoring is not done here. A finished test is exported as one file (Markdown to read, JSON for a model)
with every caption and what the model was shown.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Any, Callable

from .backends import effective_caps, profile
from .capstep import DEFAULT_LIMIT, build_request, build_sheet_request, write_caption
from .client import ModelClient, ModelServerError, redact
from .config import load_settings, model_settings, requests_at_once
from .dataset import Project
from .imaging import prepare_data_url
from .recipes import SHEET_KEYS, RecipeError, get_recipe, named, ready, sheet_text, split_tags, style_tags_in, styled, two_step, user_text
from . import apples, checks, owntags, multitag, tagcheck, tagsystems, tagtests
from .store import natural_key

logger = logging.getLogger(__name__)

HINT_MODES = {"without": [False], "with": [True], "both": [False, True]}


class TrialError(Exception):
    """A test cannot be started. The message says why, in plain words."""


# What two arms can differ in, in plain words. A fair test changes one of them (design doc 4, section 9).
ARM_PARTS = {"system": "the system prompt", "request": "the request", "tags_line": "the tags line",
             "facts_line": "the dataset hint line", "note_line": "the hint line"}


def arm_differences(arms: list[dict[str, Any]]) -> list[str]:
    """A warning for each two arms that differ in more than one thing: their prompt parts, and their thinking."""
    def parts(arm: dict[str, Any]) -> dict[str, Any]:
        out = {name: " ".join((arm.get(key) or "").split()) for key, name in ARM_PARTS.items()}
        thinking = arm.get("thinking") or {}
        if arm.get("step") == "tags":
            # Thinking for the check and for the notes count as one setting: on for both against off for both is
            # the thinking test itself (design doc 4, section 9).
            out["thinking"] = (bool(thinking.get("check")), bool(thinking.get("notes")))
        else:
            out["thinking"] = bool(thinking.get("caption"))
        return out

    warnings = []
    for n, one in enumerate(arms):
        for other in arms[n + 1:]:
            a, b = parts(one), parts(other)
            differ = [name for name in a if a[name] != b.get(name)]
            if len(differ) > 1:
                warnings.append(f"\"{one['name']}\" and \"{other['name']}\" differ in {len(differ)} things ({', '.join(differ)}), "
                                "so the test cannot say which of them made a difference.")
    return warnings


def warnings_for(body: dict[str, Any]) -> list[str]:
    """The one-change warnings for the arms picked so far, before a test is started."""
    arms = []
    if body.get("kind") == "tags":
        for n, wanted in enumerate(body.get("tag_arms") or [], start=1):
            try:
                recipe = get_recipe(str(wanted.get("recipe") or ""))
            except RecipeError:
                continue
            thinking = {"check": bool(wanted.get("check", True)), "notes": bool(wanted.get("notes", True))}
            arms.append({**tagcheck.recipe_part(recipe), "id": f"arm{n}", "step": "tags", "thinking": thinking,
                         "name": tagtests.arm_name(recipe["name"], thinking["check"], thinking["notes"])})
    else:
        for recipe_id in body.get("arms") or []:
            try:
                arms.append(get_recipe(str(recipe_id)))
            except RecipeError:
                continue
    return arm_differences(arms)


def plan(project: Project, body: dict[str, Any]) -> dict[str, Any]:
    """Check what was asked for and turn it into a test's fixed configuration."""
    if body.get("kind") == "tagging":
        try:
            return tagsystems.plan(project, body, load_settings())
        except tagsystems.TagSystemError as exc:
            raise TrialError(str(exc)) from None
    if body.get("kind") == "apples":
        try:
            return apples.plan(project, body, load_settings())
        except apples.AppleError as exc:
            raise TrialError(str(exc)) from None
    if body.get("kind") == "owntags":
        try:
            return owntags.plan(project, body, load_settings())
        except owntags.OwnTagError as exc:
            raise TrialError(str(exc)) from None
    if body.get("kind") == "tags":
        earlier = None
        if str(body.get("notes", "now")).isdigit():
            earlier = project.store.trial(int(body["notes"]))
            if earlier is None or (earlier["config"].get("kind") != "tags"):
                raise TrialError("The test whose notes were chosen is gone. Pick the notes again.")
            body = {**body, "notes": "test"}
        try:
            return tagtests.plan(project, body, earlier)
        except tagtests.TagTestError as exc:
            raise TrialError(str(exc)) from None
    arms = []
    for recipe_id in body.get("arms") or []:
        try:
            recipe = get_recipe(str(recipe_id))
        except RecipeError:
            raise TrialError("One of the chosen recipes is gone. Pick the recipes again.")
        if recipe.get("step", "caption") != "caption":
            raise TrialError(f"\"{recipe['name']}\" is a tag-check recipe. Taste Test (Test bench) compares caption recipes; "
                             "the tag check is run in Label Maker (Tags).")
        if (why := ready(recipe)):
            raise TrialError(why)
        # A dataset that writes the trigger word into its captions does so in a test too, so the test is of the real request.
        # The same goes for the style tags: an arm is told which tags are on the dataset's Styles list.
        arms.append(styled(named(copy.deepcopy(recipe), tagcheck.caption_name(project)), tagcheck.style_names(project)))
    if not arms:
        raise TrialError("Tick at least one recipe to test.")
    if len({arm["id"] for arm in arms}) != len(arms):
        raise TrialError("The same recipe is ticked twice.")
    hints = body.get("hints", "without")
    if hints not in HINT_MODES:
        raise TrialError("Hints must be without, with or both.")
    try:
        seeds = [int(s) for s in (body.get("seeds") or [1, 2])]
    except (TypeError, ValueError):
        raise TrialError("Seeds are whole numbers, such as 1, 2.")
    if not seeds or len(seeds) > 5 or len(set(seeds)) != len(seeds):
        raise TrialError("Give one to five different seeds, such as 1, 2.")
    usable = [i for i in project.store.images() if not (i.get("health") or {}).get("unreadable")]
    if body.get("images") == "pins":
        pinned = set(project.store.testset())
        images = [i for i in usable if i["id"] in pinned]
        if not images:
            raise TrialError("The Sampler Box is empty. Pin a few images, or choose every image in the folder.")
    else:
        images = usable
        if not images:
            raise TrialError("This folder has no images to test on.")
    images.sort(key=lambda image: natural_key(image["rel"]))
    try:
        limit = max(30, min(3600, int(body.get("limit") or DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        raise TrialError("The time limit is a number of seconds.")
    # Where each image's tags come from: its tag file, or the list reviewed in Label Maker (Tags).
    tags_from = body.get("tags", "files")
    if tags_from not in ("files", "reviewed"):
        raise TrialError("Tags come from the tag files or from the review in Label Maker (Tags).")
    # The dataset's known facts go to every arm the same way, whatever the hints setting.
    return {"kind": "caption", "arms": arms, "hints": hints, "seeds": seeds, "limit": limit, "tags": tags_from,
            "facts": tagcheck.known_facts(project),
            "image_ids": [image["id"] for image in images], "images": "pins" if body.get("images") == "pins" else "all"}


TEXT_TAIL = 2000          # characters of a request's live text and thinking sent to the page at a time


def image_tags(project: Project, image: dict[str, Any], source: str) -> tuple[str, str]:
    """(the tags to send, where they came from). With "reviewed", an image whose tags were checked in Label Maker
    (Tags) sends its reviewed list; one that was not checked sends its tag file, and says so.

    The trigger word is never sent: it is a made-up word that tells the model nothing about the picture."""
    held = tagcheck.held_tags(project)
    if source == "reviewed":
        record = image.get("tagcheck") or {}
        if record.get("check"):
            stale = tagcheck.out_of_date(record, split_tags(project.read_tags(image)), image.get("note") or "", tagcheck.known_facts(project))
            final = tagcheck.final_tags(record, tagcheck.first_tags(project), held)
            return ", ".join(tagcheck.for_model(final, held)), "reviewed" + (f" (out of date: {stale})" if stale else "")
        return ", ".join(tagcheck.for_model(split_tags(project.read_tags(image)), held)), "tag file (not reviewed)"
    return ", ".join(tagcheck.for_model(split_tags(project.read_tags(image)), held)), "tag file"


class TrialJob:
    """One test in flight. Only one runs at a time, and it keeps a few requests in flight at once."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient, image_base_url: str | None = None,
                 tagger_loader: Callable[[str, dict[str, Any]], Any] = multitag.load_tagger):
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.image_base_url = client_factory, image_base_url
        self.tagger_loader = tagger_loader
        self.state, self.message, self.step = "idle", "", ""
        self.trial_id: int | None = None
        self.kind = "caption"
        self.done = self.total = self.failed = 0
        self.at_once = requests_at_once(app_settings)
        # The requests being written right now, by their place in the test's order.
        self.in_flight: dict[int, dict[str, Any]] = {}
        self._stop = False
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    @staticmethod
    def _card(card: dict[str, Any]) -> dict[str, Any]:
        """What the page is told about one request in flight."""
        return {"order": card["order"], "rel": card["rel"], "image_id": card["image_id"], "arm": card["arm"],
                "seed": card["seed"], "hints": card["hints"], "text": card["text"][-TEXT_TAIL:],
                "thinking": card["thinking"][-TEXT_TAIL:], "seconds": round(time.monotonic() - card["started"], 1)}

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "message": self.message, "trial_id": self.trial_id, "kind": self.kind, "step": self.step, "done": self.done,
                "total": self.total, "failed": self.failed, "at_once": self.at_once,
                "in_flight": [self._card(card) for _, card in sorted(self.in_flight.items())],
                "stopping": self._stop and self.busy}

    def _tell(self) -> None:
        self.publish({"type": "trial_progress", **self.status()})

    def start(self, label: str, config: dict[str, Any]) -> int:
        if self.busy:
            raise TrialError("A test is already running.")
        model = self.app.get("model") or config.get("critic_model") or ""
        if not model and not (config.get("kind") == "apples" and not config.get("critic_model")):
            raise TrialError("No model is chosen. Pick one in the Candy Shop tab first.")
        self.at_once = requests_at_once(self.app)
        # The Candy Shop's model settings as they are now: every arm of this test runs with this copy.
        if config.get("kind") == "apples":
            model = config.get("critic_model") or ""        # the model this test asks, if it asks one at all
        config = {**config, "model": model, "backend": self.app.get("backend"), "at_once": self.at_once,
                  "model_settings": model_settings(self.app),
                  "thinking_control": effective_caps(self.app).get("thinking_control"),
                  # Settings a recipe may hold that this kind of server is never sent, so the export can say so.
                  "not_sent": [key for key in ("temperature", "top_k", "top_p", "min_p", "repeat_penalty")
                               if key not in profile(self.app.get("backend") or "other")["sampling"]]}
        self.trial_id = self.project.store.add_trial(label, config)
        self.kind = config.get("kind") or "caption"
        self.state, self._stop, self.message = "running", False, ""
        self.done = self.failed = 0
        self.in_flight = {}
        self.total = len(config["arms"]) * len(config["image_ids"]) * len(config["seeds"]) * len(HINT_MODES[config["hints"]])
        self._task = asyncio.create_task(self._run(config))
        return self.trial_id

    def stop(self) -> None:
        """Start no new request. The ones in flight finish, and everything finished is kept."""
        self._stop = True
        self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    @staticmethod
    def order_of_work(config: dict[str, Any]) -> list[tuple[bool, dict[str, Any], int, int]]:
        """Every request of the test, in the order they start and are saved:
        hints off before hints on, then one arm over every image before the next arm, then the seeds."""
        return [(with_hints, arm, image_id, seed)
                for with_hints in HINT_MODES[config["hints"]]
                for arm in config["arms"]
                for image_id in config["image_ids"]
                for seed in config["seeds"]]

    async def _run(self, config: dict[str, Any]) -> None:
        project, store = self.project, self.project.store
        background = store.settings().get("background", "#ffffff")
        work = list(enumerate(self.order_of_work(config)))
        finished: dict[int, dict[str, Any]] = {}
        client = self.client_factory(self.app)
        trouble: list[BaseException] = []        # what stopped the test early, if anything did
        noun = {"tags": "tag checks", "tagging": "tag lists", "apples": "caption checks", "owntags": "answers"}.get(config.get("kind"), "captions")
        vocab: dict[str, set[str]] = {}

        # The picture sent with each request is made once and shared by the requests that use it (the seeds
        # and arms of one image), then let go once the last of them has started.
        uses: dict[tuple[int, int], int] = {}
        settings = config.get("model_settings") or model_settings(self.app)
        long_side = int(settings["long_side"])
        for _, (_, arm, image_id, _) in work:
            key = (image_id, long_side)
            uses[key] = uses.get(key, 0) + 1
        pictures: dict[tuple[int, int], asyncio.Task] = {}

        async def picture(image: dict[str, Any], long_side: int) -> str:
            key = (image["id"], long_side)
            if key not in pictures:
                pictures[key] = asyncio.ensure_future(asyncio.to_thread(prepare_data_url, project.path(image), long_side, background))
            task = pictures[key]
            uses[key] -= 1
            if uses[key] <= 0:
                pictures.pop(key, None)
            return await task

        def keep() -> list[dict[str, Any]]:
            return [finished[n] for n in sorted(finished)]

        async def one(order: int, with_hints: bool, arm: dict[str, Any], image_id: int, seed: int) -> None:
            image = store.image(image_id)
            if not image or image.get("missing"):
                self.done += 1
                return
            card = {"order": order, "rel": image["rel"], "image_id": image_id, "arm": arm["name"], "seed": seed,
                    "hints": with_hints, "text": "", "thinking": "", "started": time.monotonic(), "sent": 0.0}
            self.in_flight[order] = card
            self._tell()

            async def live(kind: str, text: str) -> None:
                card[kind] = text
                if time.monotonic() - card["sent"] >= 0.2:        # a few updates a second is plenty for the eye
                    card["sent"] = time.monotonic()
                    self.publish({"type": "trial_text", **self._card(card)})

            try:
                if config.get("kind") == "apples" and arm["method"] == "code":
                    url = ""                    # the cross-checks ask no model, so no picture is made for them
                    uses[(image_id, long_side)] -= 1
                    if uses[(image_id, long_side)] <= 0:
                        pictures.pop((image_id, long_side), None)
                else:
                    url = await picture(image, long_side)
                http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                if config.get("kind") == "apples":
                    result = await apples.run_one(client, config, arm, image, url, http_url, with_hints, seed, settings, live)
                    self.done += 1
                    if result is not None:
                        finished[order] = result
                        self.failed += 1 if result["error"] else 0
                        store.update_trial(self.trial_id, results=keep())
                    self._tell()
                    return
                if config.get("kind") == "owntags":
                    result = await owntags.run_one(client, config["model"], config, arm, image, url, http_url, seed, settings, live)
                    self.done += 1
                    finished[order] = result
                    self.failed += 1 if result["error"] else 0
                    store.update_trial(self.trial_id, results=keep())
                    self._tell()
                    return
                if config.get("kind") in ("tags", "tagging"):
                    if config["kind"] == "tagging":
                        result = await tagsystems.run_one(client, config["model"], config, arm, project, image, url, http_url,
                                                          with_hints, seed, self.app, settings, live, vocab)
                    else:
                        result = await tagtests.run_one(client, config["model"], config, arm, project, image, url, http_url,
                                                        with_hints, seed, settings, live)
                    finished[order] = result
                    self.done += 1
                    self.failed += 1 if result["error"] else 0
                    store.update_trial(self.trial_id, results=keep())
                    self._tell()
                    return
                tags, tags_from = image_tags(project, image, config.get("tags", "files"))
                note = (image.get("note") or "") if with_hints else ""
                result = await write_caption(
                    client, config["model"], arm, url, tags, note, seed, http_url=http_url,
                    on_text=lambda text: live("text", text), on_think=lambda text: live("thinking", text),
                    limit=config["limit"], settings=settings, facts=config.get("facts") or "")
            finally:
                self.in_flight.pop(order, None)
            finished[order] = {"image_id": image_id, "rel": image["rel"], "arm": arm["id"], "seed": seed,
                               "hints": with_hints, "tags": ", ".join(split_tags(tags)), "tags_from": tags_from, "note": note.strip(),
                               "styles": style_tags_in(arm, tags),
                               "message": user_text(arm, tags, note, config.get("facts") or "", ((result.get("sheet") or {}).get("text") or "")),
                               **result}
            self.done += 1
            self.failed += 1 if result["error"] else 0
            store.update_trial(self.trial_id, results=keep())
            self._tell()

        try:
            if config.get("kind") == "tagging" and any(arm["system"] != "classic" for arm in config["arms"]):
                # The hybrid arms share one run of the three taggers, before any model request.
                def progress(step: str, number: int, done: int, total: int) -> None:
                    self.step = f"Step {number} of 3 before the test: {step}" + (f", {done} of {total}" if total else "")
                    self._tell()

                images = [i for i in (store.image(n) for n in config["image_ids"]) if i and not i.get("missing")]
                await multitag.ensure_scores(project, images, self.app, self.tagger_loader, progress, lambda: self._stop)
                self.step = ""
                vocab.update(multitag.vocabularies())
                self._tell()
            # Hints off and hints on are kept apart: every hints-off request finishes before the first hints-on one starts.
            for with_hints in HINT_MODES[config["hints"]]:
                queue = [item for item in work if item[1][0] == with_hints]

                async def worker() -> None:
                    while queue and not self._stop and not trouble:
                        order, (hints_on, arm, image_id, seed) = queue.pop(0)
                        try:
                            await one(order, hints_on, arm, image_id, seed)
                        except Exception as exc:  # noqa: BLE001 - the others finish what they hold, then the test ends
                            trouble.append(exc)

                await asyncio.gather(*(worker() for _ in range(min(self.at_once, len(queue)))))
                if self._stop or trouble:
                    break
            if trouble:
                raise trouble[0]
            if self._stop and self.done < self.total:
                self.state, self.message = "stopped", f"Stopped. {len(finished)} of {self.total} {noun} were done and kept."
            else:
                self.state, self.message = "done", f"Test done: {len(finished)} {noun}" + (f", {self.failed} need a look." if self.failed else ".")
        except multitag.MultiTagError as exc:
            self.state, self.message = "failed", str(exc)
        except ModelServerError as exc:
            self.state, self.message = "failed", f"{exc} {len(finished)} {noun} were done before that and kept."
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, what was written is kept
            logger.error("Recipe test failed", exc_info=exc)
            self.state, self.message = "failed", f"Unexpected error ({type(exc).__name__}: {exc}). {len(finished)} {noun} were kept."
        finally:
            await client.close()
            store.update_trial(self.trial_id, state=self.state, results=keep())
            self.in_flight = {}
            self._tell()


async def preview(project: Project, app_settings: dict[str, Any], image: dict[str, Any], recipe: dict[str, Any],
                  with_hints: bool, seed: int = 1, tags_source: str = "files") -> dict[str, Any]:
    """The exact request for one image, with the image itself shown as a marker."""
    client = ModelClient(app_settings)
    try:
        tags, _ = image_tags(project, image, tags_source)
        note = (image.get("note") or "") if with_hints else ""
        settings = model_settings(app_settings)
        url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]),
                                      project.store.settings().get("background", "#ffffff"))
        facts = tagcheck.known_facts(project)
        if two_step(recipe):
            # Two requests: the fact sheet (shown here: the image and the hints, no tags), then the caption from it.
            _, body = build_sheet_request(client, app_settings.get("model") or "", recipe, url, note, seed, settings=settings, facts=facts)
            return {"endpoint": "/v1/chat/completions", "body": redact(body), "two_step": True,
                    "message": sheet_text(recipe, note, facts), "then": user_text(recipe, tags, note, facts),
                    "thinking_control": client.caps.get("thinking_control")}
        _, body = build_request(client, app_settings.get("model") or "", recipe, url, tags, note, seed, settings=settings, facts=facts)
        return {"endpoint": "/v1/chat/completions", "body": redact(body), "message": user_text(recipe, tags, note, facts),
                "thinking_control": client.caps.get("thinking_control")}
    finally:
        await client.close()


# -- reading a finished test -----------------------------------------------

def detail(trial: dict[str, Any], banned: list[str] | None = None) -> dict[str, Any]:
    """A test laid out for the page: one block per image, with every arm's captions, the plain warnings and the
    code checks' flags (`banned` is the dataset's leave-out words). The flags are worked out when the test is
    read, so a test saved before the checks existed gets them too."""
    config = trial["config"]
    if config.get("kind") == "apples":
        return apples.detail(trial)
    if config.get("kind") == "owntags":
        return owntags.detail(trial)
    if config.get("kind") == "tagging":
        return tagsystems.detail(trial)
    if config.get("kind") == "tags":
        return tagtests.detail(trial, arm_differences(config["arms"]))
    arms = [{"id": arm["id"], "name": arm["name"], "thinking": bool((arm.get("thinking") or {}).get("caption")),
             "two_step": two_step(arm)} for arm in config["arms"]]
    by_image: dict[int, dict[str, Any]] = {}
    for result in trial["results"]:
        block = by_image.setdefault(result["image_id"], {"image_id": result["image_id"], "rel": result["rel"],
                                                          "tags": result["tags"], "tags_from": result.get("tags_from") or "tag file",
                                                          "note": "", "cells": {}})
        if result["note"]:
            block["note"] = result["note"]
        key = f"{'with' if result['hints'] else 'without'}|{result['arm']}"
        block["cells"].setdefault(key, []).append({k: result[k] for k in (
            "seed", "caption", "words", "seconds", "thought", "thinking", "error", "shown") if k in result} | {
            "partial": result.get("partial", ""), "request": result.get("request"), "message": result.get("message", ""),
            "sheet": {k: (result.get("sheet") or {}).get(k) for k in ("text", "seconds", "thinking", "error", "request")} if result.get("sheet") else None,
            "flags": checks.check(result.get("caption") or "", banned, result.get("note") or "", "", result.get("styles") or [])})
        cell = block["cells"][key][-1]
        cell["flag_line"] = checks.summary(cell["flags"]) if cell["flags"] else ""
    same_text = 0
    for block in by_image.values():
        for cell in block["cells"].values():
            texts = [r["caption"] for r in cell if r["caption"]]
            # Two seeds, word for word the same: either the seed did not reach the model or the answer is very settled.
            if len(texts) > 1 and len(set(texts)) == 1:
                for r in cell:
                    r["same_text"] = True
                same_text += 1
    done = [r for r in trial["results"] if r["caption"]]
    summary = []
    for with_hints in HINT_MODES[config["hints"]]:
        for arm in arms:
            mine = [r for r in done if r["arm"] == arm["id"] and r["hints"] == with_hints]
            asked = [r for r in trial["results"] if r["arm"] == arm["id"] and r["hints"] == with_hints]
            summary.append({
                "arm": arm["id"], "name": arm["name"], "hints": with_hints, "captions": len(mine),
                "failed": len(asked) - len(mine),
                "words_low": min((r["words"] for r in mine), default=0), "words_high": max((r["words"] for r in mine), default=0),
                "seconds": round(sum(r["seconds"] for r in asked) / len(asked), 1) if asked else 0,
                "thought": sum(1 for r in asked if r["thought"]),
                "flagged": sum(1 for r in mine if checks.check(r["caption"], banned, r.get("note") or "", "", r.get("styles") or [])),
            })
    return {"kind": "caption", "id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
            "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"], "arms": arms,
            "warnings": arm_differences(config["arms"]),
            "thinking_control": config.get("thinking_control"),
            "hint_modes": ["with" if h else "without" for h in HINT_MODES[config["hints"]]],
            "images": sorted(by_image.values(), key=lambda block: natural_key(block["rel"])),
            "summary": summary, "same_text": same_text, "count": len(trial["results"]), "banned": list(banned or [])}


def export_json(trial: dict[str, Any], banned: list[str] | None = None) -> dict[str, Any]:
    """Everything about a test, for a model or a script to read, with the code checks' flags."""
    config = trial["config"]
    if config.get("kind") == "apples":
        return apples.export_json(trial)
    if config.get("kind") == "owntags":
        return owntags.export_json(trial)
    if config.get("kind") == "tagging":
        return tagsystems.export_json(trial)
    if config.get("kind") == "tags":
        return tagtests.export_json(trial, arm_differences(config["arms"]))
    return {
        "test": trial["label"], "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trial["created"])),
        "state": trial["state"], "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"],
        "settings_not_sent_to_this_server": config.get("not_sent") or [],
        "note": "Each result is one image, one recipe (arm), one seed. A one-request recipe sends the image with the tags "
                "and hints. A two-step recipe sends two requests: \"fact_sheet\" is what the model wrote from the image and "
                "the hints alone (no tags), and the caption was then written from the image again, that fact sheet, the tags and the "
                "hints (\"step2_image\" false in \"shown\": without the image). \"shown\" says what the caption request was given. Nothing was scored by the app.",
        # Tests run before the model settings moved to Candy Shop (Connect) kept them with each arm instead.
        "model_settings": config.get("model_settings"),
        "dataset_hint": config.get("facts") or "",
        "one_change_warnings": arm_differences(config["arms"]),
        "arms": [{k: arm.get(k) for k in ("id", "name", "system", "request", "tags_line", "facts_line", "note_line", *SHEET_KEYS,
                                           "step2_image", "thinking", "sampling", "max_tokens") if k in arm} for arm in config["arms"]],
        "tags_from": config.get("tags", "files"),
        "code_checks": {"what": "Flags only; no caption was changed. Banned words (the dataset's Leave-Out Jars), hedges, "
                                "and a body part's own left or right. Text in quotation marks is skipped.",
                        "banned_words": list(banned or [])},
        "results": [{k: r.get(k) for k in ("rel", "arm", "seed", "hints", "tags", "tags_from", "note", "message", "caption", "words",
                                            "seconds", "thought", "thinking", "error", "shown", "request")}
                    | ({"fact_sheet": {k: r["sheet"].get(k) for k in ("text", "seconds", "thinking", "error", "request")}} if r.get("sheet") else {})
                    | {"flags": checks.check(r.get("caption") or "", banned, r.get("note") or "", "", r.get("styles") or [])}
                    for r in trial["results"]],
    }


def settings_line(settings: dict[str, Any]) -> str:
    names = {"temperature": "temperature", "top_k": "top k", "top_p": "top p", "min_p": "min p", "repeat_penalty": "repeat penalty",
             "max_tokens": "longest answer", "max_tokens_thinking": "thinking room", "long_side": "image long side"}
    return ", ".join(f"{names.get(k, k)} {v}" for k, v in settings.items() if v is not None)


def export_markdown(trial: dict[str, Any], banned: list[str] | None = None) -> str:
    """The same test as one page a person or a model can read top to bottom."""
    config = trial["config"]
    if config.get("kind") == "apples":
        return apples.export_markdown(trial, settings_line)
    if config.get("kind") == "owntags":
        return owntags.export_markdown(trial, settings_line)
    if config.get("kind") == "tagging":
        return tagsystems.export_markdown(trial, settings_line)
    if config.get("kind") == "tags":
        return tagtests.export_markdown(trial, arm_differences(config["arms"]), settings_line)
    arms = {arm["id"]: arm for arm in config["arms"]}
    lines = [f"# CandyCaption test: {trial['label']}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M', time.localtime(trial['created']))}",
             f"- Model: {config.get('model')}",
             f"- Seeds: {', '.join(str(s) for s in config['seeds'])}",
             f"- Hints: {config['hints']}",
             f"- Tags from: {'the review in Label Maker (Tags)' if config.get('tags') == 'reviewed' else 'the tag files'}",
             f"- Dataset hint: {config.get('facts') or '(none)'}",
             f"- State: {trial['state']}",
             *[f"- Warning: {w}" for w in arm_differences(config["arms"])],
             *([f"- Not sent to this model server, so the server's own value applied: "
                f"{', '.join(k.replace('_', ' ') for k in config['not_sent'])}"] if config.get("not_sent") else []),
             *([f"- Model settings (Candy Shop): {settings_line(config['model_settings'])}"] if config.get("model_settings") else []),
             "- A one-request recipe writes each caption with the image in front of the model. A two-step recipe first has the "
             "model fill in a fact sheet from the image and the hints alone (no tags), then write the caption from the image again, the fact "
             "sheet, the tags and the hints (a recipe can switch the image off in step 2; each arm below says); its fact sheet is shown under each caption. Nothing here was scored by the app.",
             "- Code checks (flags only, no caption was changed): banned words, hedges, and a body part's own left or right. "
             "Text in quotation marks is skipped.",
             f"- Banned words checked: {', '.join(banned) if banned else '(none)'}", "",
             "## The recipes (arms)", ""]
    for arm in config["arms"]:
        lines += [f"### {arm['name']}", "",
                  f"- Thinking: {'on' if (arm.get('thinking') or {}).get('caption') else 'off'}",
                  *([f"- Settings: {settings_line({**(arm.get('sampling') or {}), 'max_tokens': arm.get('max_tokens')})}"]
                    if "sampling" in arm else []),
                  *(["- Two-step: yes. Step 1 (fact sheet) thinking: " + ("on" if (arm.get("thinking") or {}).get("sheet") else "off")
                     + ". Step 2 sees the image: " + ("yes" if arm.get("step2_image") is not False else "no"),
                     f"- Step 1 request: {arm.get('sheet_request')}", f"- Fact sheet line in step 2: {arm.get('sheet_line')}"] if two_step(arm) else []),
                  f"- Request: {arm['request']}",
                  f"- Tags line: {arm.get('tags_line') or '(tags are not sent)'}",
                  f"- Dataset hint line: {arm.get('facts_line') or '(the dataset hint is not sent)'}",
                  f"- Hint line: {arm.get('note_line') or '(hints are not sent)'}", "",
                  *(["Fact sheet prompt (step 1):", "", "```text", arm["sheet_system"], "```", ""] if two_step(arm) else []),
                  "System prompt:", "", "```text", arm.get("system") or "(none)", "```", ""]
    lines += ["## The captions", ""]
    blocks: dict[str, list[dict[str, Any]]] = {}
    for result in trial["results"]:
        blocks.setdefault(result["rel"], []).append(result)
    for rel in sorted(blocks, key=natural_key):
        mine = blocks[rel]
        note = next((r["note"] for r in mine if r["note"]), "")
        lines += [f"### {rel}", "", f"- Tags ({mine[0].get('tags_from') or 'tag file'}): {mine[0]['tags'] or '(none)'}",
                  f"- Hint: {note or '(none)'}", ""]
        for r in mine:
            arm = arms.get(r["arm"], {"name": r["arm"]})
            head = (f"**{arm['name']}**, {'with' if r['hints'] else 'without'} hint, seed {r['seed']} "
                    f"({r['words']} words, {r['seconds']} s, thinking {'seen' if r['thought'] else 'not seen'}; "
                    f"shown: {r['shown']['tags']} tags, hint {'yes' if r['shown']['hint'] else 'no'})")
            body = r["caption"] or f"(no caption: {r['error']})"
            if r["caption"] and r["error"]:
                body += f"\n\n(Warning: {r['error']})"
            lines += [head, "", body, ""]
            if r.get("sheet"):
                lines += [f"<details><summary>Fact sheet (step 1, {r['sheet'].get('seconds')} s)</summary>", "", "```text",
                          r["sheet"].get("text") or f"(failed: {r['sheet'].get('error')})", "```", "", "</details>", ""]
            flags = checks.check(r["caption"] or "", banned, r.get("note") or "", "", r.get("styles") or [])
            if flags:
                lines += [f"Code checks: {checks.summary(flags)}", *[f"- \"{f['sentence']}\"" for f in flags], ""]
    return "\n".join(lines).rstrip() + "\n"
