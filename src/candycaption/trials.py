"""Recipe tests: run recipes side by side over the same images, tags and seeds.

A test has arms. Each arm is one recipe, and every arm sees the same images with the same tags, the same
hints (or none) and the same seeds, so only the recipe differs. The work is done as a batch, one request
at a time, and nothing is written into the dataset folder.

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
from .capstep import DEFAULT_LIMIT, build_request, write_caption
from .client import ModelClient, ModelServerError, redact
from .dataset import Project
from .imaging import prepare_data_url
from .recipes import RecipeError, get_recipe, ready, split_tags, user_text
from .store import natural_key

logger = logging.getLogger(__name__)

HINT_MODES = {"without": [False], "with": [True], "both": [False, True]}


class TrialError(Exception):
    """A test cannot be started. The message says why, in plain words."""


def plan(project: Project, body: dict[str, Any]) -> dict[str, Any]:
    """Check what was asked for and turn it into a test's fixed configuration."""
    arms = []
    for recipe_id in body.get("arms") or []:
        try:
            recipe = get_recipe(str(recipe_id))
        except RecipeError:
            raise TrialError("One of the chosen recipes is gone. Pick the recipes again.")
        if (why := ready(recipe)):
            raise TrialError(why)
        arms.append(copy.deepcopy(recipe))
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
    return {"arms": arms, "hints": hints, "seeds": seeds, "limit": limit,
            "image_ids": [image["id"] for image in images], "images": "pins" if body.get("images") == "pins" else "all"}


class TrialJob:
    """One test in flight. Only one runs at a time."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient, image_base_url: str | None = None):
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.image_base_url = client_factory, image_base_url
        self.state, self.message = "idle", ""
        self.trial_id: int | None = None
        self.done = self.total = self.failed = 0
        self.now: dict[str, Any] = {}
        self._stop = False
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "message": self.message, "trial_id": self.trial_id, "done": self.done,
                "total": self.total, "failed": self.failed, "now": self.now, "stopping": self._stop and self.busy}

    def _tell(self) -> None:
        self.publish({"type": "trial_progress", **self.status()})

    def start(self, label: str, config: dict[str, Any]) -> int:
        if self.busy:
            raise TrialError("A test is already running.")
        model = self.app.get("model") or ""
        if not model:
            raise TrialError("No model is chosen. Pick one in the Candy Shop tab first.")
        config = {**config, "model": model, "backend": self.app.get("backend"),
                  "thinking_control": effective_caps(self.app).get("thinking_control"),
                  # Settings a recipe may hold that this kind of server is never sent, so the export can say so.
                  "not_sent": [key for key in ("temperature", "top_k", "top_p", "min_p", "repeat_penalty")
                               if key not in profile(self.app.get("backend") or "other")["sampling"]]}
        self.trial_id = self.project.store.add_trial(label, config)
        self.state, self._stop, self.message = "running", False, ""
        self.done = self.failed = 0
        self.total = len(config["arms"]) * len(config["image_ids"]) * len(config["seeds"]) * len(HINT_MODES[config["hints"]])
        self._task = asyncio.create_task(self._run(config))
        return self.trial_id

    def stop(self) -> None:
        """Stop after the request in flight. What is finished is kept."""
        self._stop = True
        self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    async def _run(self, config: dict[str, Any]) -> None:
        project, store = self.project, self.project.store
        background = store.settings().get("background", "#ffffff")
        results: list[dict[str, Any]] = []
        client = self.client_factory(self.app)
        last_sent = 0.0

        async def live(kind: str, text: str) -> None:
            nonlocal last_sent
            self.now[kind] = text
            if time.monotonic() - last_sent >= 0.2:       # a few updates a second is plenty for the eye
                last_sent = time.monotonic()
                self.publish({"type": "trial_text", "text": self.now.get("text", ""), "thinking": self.now.get("thinking", ""),
                              "seconds": round(time.monotonic() - self.now.get("started", time.monotonic()), 1)})

        try:
            # Batch style: hints off before hints on, then one arm over every image before the next arm.
            for with_hints in HINT_MODES[config["hints"]]:
                for arm in config["arms"]:
                    for image_id in config["image_ids"]:
                        image = store.image(image_id)
                        if not image or image.get("missing"):
                            self.done += len(config["seeds"])
                            continue
                        tags = project.read_tags(image)
                        note = (image.get("note") or "") if with_hints else ""
                        url = await asyncio.to_thread(prepare_data_url, project.path(image), int(arm.get("long_side") or 1536), background)
                        http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                        for seed in config["seeds"]:
                            if self._stop:
                                raise asyncio.CancelledError
                            self.now = {"rel": image["rel"], "image_id": image_id, "arm": arm["name"], "seed": seed,
                                        "hints": with_hints, "text": "", "thinking": "", "started": time.monotonic()}
                            self._tell()
                            result = await write_caption(
                                client, config["model"], arm, url, tags, note, seed, http_url=http_url,
                                on_text=lambda text: live("text", text), on_think=lambda text: live("thinking", text),
                                limit=config["limit"])
                            results.append({"image_id": image_id, "rel": image["rel"], "arm": arm["id"], "seed": seed,
                                            "hints": with_hints, "tags": ", ".join(split_tags(tags)), "note": note.strip(),
                                            "message": user_text(arm, tags, note), **result})
                            self.done += 1
                            self.failed += 1 if result["error"] else 0
                            store.update_trial(self.trial_id, results=results)
            self.state, self.message = "done", f"Test done: {len(results)} captions" + (f", {self.failed} failed." if self.failed else ".")
        except asyncio.CancelledError:
            self.state, self.message = "stopped", f"Stopped. {len(results)} of {self.total} captions were written and kept."
        except ModelServerError as exc:
            self.state, self.message = "failed", f"{exc} {len(results)} captions were written before that and kept."
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, what was written is kept
            logger.exception("Recipe test failed")
            self.state, self.message = "failed", f"Unexpected error ({type(exc).__name__}: {exc}). {len(results)} captions were kept."
        finally:
            await client.close()
            store.update_trial(self.trial_id, state=self.state, results=results)
            self.now = {}
            self._tell()


async def preview(project: Project, app_settings: dict[str, Any], image: dict[str, Any], recipe: dict[str, Any],
                  with_hints: bool, seed: int = 1) -> dict[str, Any]:
    """The exact request for one image, with the image itself shown as a marker."""
    client = ModelClient(app_settings)
    try:
        tags = project.read_tags(image)
        note = (image.get("note") or "") if with_hints else ""
        url = await asyncio.to_thread(prepare_data_url, project.path(image), int(recipe.get("long_side") or 1536),
                                      project.store.settings().get("background", "#ffffff"))
        _, body = build_request(client, app_settings.get("model") or "", recipe, url, tags, note, seed)
        return {"endpoint": "/v1/chat/completions", "body": redact(body), "message": user_text(recipe, tags, note),
                "thinking_control": client.caps.get("thinking_control")}
    finally:
        await client.close()


# -- reading a finished test -----------------------------------------------

def detail(trial: dict[str, Any]) -> dict[str, Any]:
    """A test laid out for the page: one block per image, with every arm's captions and the plain warnings."""
    config = trial["config"]
    arms = [{"id": arm["id"], "name": arm["name"], "thinking": bool((arm.get("thinking") or {}).get("caption"))}
            for arm in config["arms"]]
    by_image: dict[int, dict[str, Any]] = {}
    for result in trial["results"]:
        block = by_image.setdefault(result["image_id"], {"image_id": result["image_id"], "rel": result["rel"],
                                                          "tags": result["tags"], "note": "", "cells": {}})
        if result["note"]:
            block["note"] = result["note"]
        key = f"{'with' if result['hints'] else 'without'}|{result['arm']}"
        block["cells"].setdefault(key, []).append({k: result[k] for k in (
            "seed", "caption", "words", "seconds", "thought", "thinking", "error", "shown") if k in result} | {
            "partial": result.get("partial", ""), "request": result.get("request"), "message": result.get("message", "")})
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
            })
    return {"id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
            "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"], "arms": arms,
            "thinking_control": config.get("thinking_control"),
            "hint_modes": ["with" if h else "without" for h in HINT_MODES[config["hints"]]],
            "images": sorted(by_image.values(), key=lambda block: natural_key(block["rel"])),
            "summary": summary, "same_text": same_text, "count": len(trial["results"])}


def export_json(trial: dict[str, Any]) -> dict[str, Any]:
    """Everything about a test, for a model or a script to read."""
    config = trial["config"]
    return {
        "test": trial["label"], "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trial["created"])),
        "state": trial["state"], "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"],
        "settings_not_sent_to_this_server": config.get("not_sent") or [],
        "note": "Each result is one request: one image, one recipe (arm), one seed. \"shown\" says what the model was "
                "given besides the image. Nothing was scored by the app.",
        "arms": [{k: arm.get(k) for k in ("id", "name", "system", "request", "tags_line", "note_line", "sampling",
                                           "thinking", "max_tokens")} for arm in config["arms"]],
        "results": [{k: r.get(k) for k in ("rel", "arm", "seed", "hints", "tags", "note", "message", "caption", "words",
                                            "seconds", "thought", "thinking", "error", "shown", "request")}
                    for r in trial["results"]],
    }


def export_markdown(trial: dict[str, Any]) -> str:
    """The same test as one page a person or a model can read top to bottom."""
    config = trial["config"]
    arms = {arm["id"]: arm for arm in config["arms"]}
    lines = [f"# CandyCaption test: {trial['label']}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M', time.localtime(trial['created']))}",
             f"- Model: {config.get('model')}",
             f"- Seeds: {', '.join(str(s) for s in config['seeds'])}",
             f"- Hints: {config['hints']}",
             f"- State: {trial['state']}",
             *([f"- Not sent to this model server, so the server's own value applied: "
                f"{', '.join(k.replace('_', ' ') for k in config['not_sent'])}"] if config.get("not_sent") else []),
             "- Each caption below is one request with one image. Nothing here was scored by the app.", "",
             "## The recipes (arms)", ""]
    for arm in config["arms"]:
        s = arm.get("sampling") or {}
        settings = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in s.items() if v is not None)
        lines += [f"### {arm['name']}", "",
                  f"- Thinking: {'on' if (arm.get('thinking') or {}).get('caption') else 'off'}",
                  f"- Settings: {settings}",
                  f"- Request: {arm['request']}",
                  f"- Tags line: {arm.get('tags_line') or '(tags are not sent)'}",
                  f"- Hint line: {arm.get('note_line') or '(hints are not sent)'}", "",
                  "System prompt:", "", "```text", arm.get("system") or "(none)", "```", ""]
    lines += ["## The captions", ""]
    blocks: dict[str, list[dict[str, Any]]] = {}
    for result in trial["results"]:
        blocks.setdefault(result["rel"], []).append(result)
    for rel in sorted(blocks, key=natural_key):
        mine = blocks[rel]
        note = next((r["note"] for r in mine if r["note"]), "")
        lines += [f"### {rel}", "", f"- Tags: {mine[0]['tags'] or '(none)'}", f"- Hint: {note or '(none)'}", ""]
        for r in mine:
            arm = arms.get(r["arm"], {"name": r["arm"]})
            head = (f"**{arm['name']}**, {'with' if r['hints'] else 'without'} hint, seed {r['seed']} "
                    f"({r['words']} words, {r['seconds']} s, thinking {'seen' if r['thought'] else 'not seen'}; "
                    f"shown: {r['shown']['tags']} tags, hint {'yes' if r['shown']['hint'] else 'no'})")
            body = r["caption"] or f"(no caption: {r['error']})"
            if r["caption"] and r["error"]:
                body += f"\n\n(Warning: {r['error']})"
            lines += [head, "", body, ""]
    return "\n".join(lines).rstrip() + "\n"
