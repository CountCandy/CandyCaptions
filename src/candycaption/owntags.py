"""Your own tags: the model's part of Label Maker's mass stage, and its test in Taste Test.

The owner keeps a short list of tags of their own for a dataset, each with what it means ("horn eyebrows: small horns
or spikes where the eyebrows would be"). No tagger knows these words. After the tags are checked, the model is shown
each image with the list and says which of the tags the image shows; those are added to that image's review as mass
tags (`tagcheck.mass_add`, "model"), in the row FROM MASS ADD, where one click takes a wrong one off.

One request holds one image, the list, the dataset hint and that image's hint. It is asked `audit_votes` times (the
hybrid audit's setting) and a tag is added when more than half of the readable replies say it is present: votes on
one question, not retries. Nothing touches a tag file until the owner saves, as with every review.

Taste Test's "Your own tags" runs the same request on a few images without changing any review, so a meaning can be
tried and reworded: each seed is one request, which shows how steady the answer is.

Styles (owner, 12 December) is a second list that works the same way and is kept apart (`LISTS`): style tags the
taggers tend to skip, with their own prompt (recipe step "styletags"), their own run and their own row, STYLES.
The two lists are never in one request. A style the image's list already holds, from the taggers or anything else,
is not added a second time (`tagcheck.mass_add`); the run notes it under "already".
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from .client import ModelClient, image_part, text_part
from .config import model_settings, requests_at_once
from .dataset import Project
from .imaging import prepare_data_url
from .multitag import config as hybrid_config, read_json
from .recipes import RecipeError, get_recipe
from .store import natural_key
from . import tagcheck
from .tagcheck import same

LIST_LINE = "The owner's tags and what each means:\n{tags}"
REQUEST = "Decide which of these tags this image shows."
NOT_JSON = "The reply was not the JSON that was asked for."

# The two lists of the mass stage. Each has its dataset settings, its recipe step and built-in prompt, the part of
# the review's `mass` record its tags and its run are kept in, and the words its request uses.
LISTS: dict[str, dict[str, str]] = {
    "own": {"name": "Your own tags", "setting": "own_tags", "recipe": "own_recipe", "builtin": "own-tags", "step": "owntags",
            "by": "model", "run": "run", "request": REQUEST, "list_line": LIST_LINE,
            "empty": "Write your own tags first, one per line, as \"tag: what it means\"."},
    "style": {"name": "Styles", "setting": "style_tags", "recipe": "style_recipe", "builtin": "style-tags", "step": "styletags",
              "by": "style", "run": "style_run", "request": "Decide which of these style tags fit this image.",
              "list_line": "The style tags and what each means:\n{tags}",
              "empty": "Write the style tags first, one per line, as \"tag: what it means\"."},
}


def which_list(name: Any) -> str:
    return "style" if name == "style" else "own"


class OwnTagError(Exception):
    """The own-tags stage cannot run. The message says why, in plain words."""


def parse_list(text: str) -> list[dict[str, str]]:
    """The owner's list, one tag per line: "tag: what it means". A line with no meaning is a tag with none."""
    out, seen = [], set()
    for line in str(text or "").splitlines():
        name, _, meaning = line.strip().lstrip("-*• ").partition(":")
        tags = tagcheck.typed_tags(name)
        if len(tags) != 1 or same(tags[0]) in seen:
            continue
        seen.add(same(tags[0]))
        out.append({"tag": tags[0], "meaning": " ".join(meaning.split())})
    return out


def list_key(items: list[dict[str, str]]) -> str:
    """What a run depended on: the tags and their meanings. A run made with another list is out of date."""
    return "\n".join(f"{same(i['tag'])}: {i['meaning']}" for i in items)


def own_recipe(picked: str = "", which: str = "own") -> dict[str, Any]:
    kind = LISTS[which]
    try:
        recipe = get_recipe(picked or kind["builtin"])
    except RecipeError:
        recipe = get_recipe(kind["builtin"])
    if recipe.get("step") != kind["step"]:
        raise OwnTagError(f"\"{recipe['name']}\" is not a prompt for {'the style tags' if which == 'style' else 'your own tags'}.")
    return recipe


def user_text(recipe: dict[str, Any], items: list[dict[str, str]], note: str = "", facts: str = "") -> str:
    kind = LISTS["style" if recipe.get("step") == "styletags" else "own"]
    lines = "\n".join(f"- {i['tag']}: {i['meaning']}" if i["meaning"] else f"- {i['tag']}" for i in items)
    parts = [kind["request"], kind["list_line"].format(tags=lines)]
    if facts.strip() and recipe.get("facts_line"):
        parts.append(recipe["facts_line"].format(facts=facts.strip()))
    if note.strip() and recipe.get("note_line"):
        parts.append(recipe["note_line"].format(note=note.strip()))
    return "\n\n".join(parts)


def messages(recipe: dict[str, Any], image_url: str, items: list[dict[str, str]], note: str = "", facts: str = "",
             http_url: str | None = None) -> list[dict[str, Any]]:
    return [{"role": "system", "content": recipe["system"]},
            {"role": "user", "content": [image_part(image_url, http_url), text_part(user_text(recipe, items, note, facts))]}]


def read_reply(reply: str, items: list[dict[str, str]]) -> dict[str, list[str]] | None:
    """{"present": [...], "absent": [...]} in the owner's spelling, or None when the reply was not the JSON asked
    for. A tag that is not in the owner's list is dropped; one the reply leaves out counts as absent."""
    answer = read_json(reply or "")
    if answer is None or not isinstance(answer.get("present", []), list):
        return None
    mine = {same(i["tag"]): i["tag"] for i in items}
    present = [mine[k] for k in dict.fromkeys(same(str(t)) for t in answer.get("present") or []) if k in mine]
    return {"present": present, "absent": [i["tag"] for i in items if i["tag"] not in present]}


def decide(reads: list[dict[str, list[str]]], items: list[dict[str, str]]) -> list[str]:
    """The tags more than half of the readable replies call present."""
    if not reads:
        return []
    need = len(reads) // 2 + 1
    return [i["tag"] for i in items if sum(1 for r in reads if i["tag"] in r["present"]) >= need]


async def ask_once(client: ModelClient, model: str, chat: list[dict[str, Any]], items: list[dict[str, str]], thinking: bool,
                   settings: dict[str, Any], seed: int | None, limit: float,
                   live: Callable[[str, str], Awaitable[None]] | None = None) -> dict[str, Any]:
    async def on_text(text: str) -> None:
        if live:
            await live("text", text)

    async def on_think(text: str) -> None:
        if live:
            await live("thinking", text)

    one = await tagcheck.ask(client, model, chat, thinking, settings=settings, on_text=on_text, on_think=on_think, limit=limit, seed=seed,
                             cut_off="The reply was cut off at the token limit before the JSON was finished.")
    one["read"] = read_reply(one["reply"], items) if not one["error"] else None
    if one["read"] is None and not one["error"]:
        one["error"] = NOT_JSON
    return one


def _settings(app: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The model settings a run uses: Candy Shop's, with the hybrid audit's own temperature and thinking room,
    and the number of votes."""
    cfg = hybrid_config(app)
    return {**model_settings(app), "temperature": cfg["audit_temperature"], "max_tokens_thinking": cfg["audit_thinking"]}, int(cfg["audit_votes"])


def mass_thinking(app: dict[str, Any]) -> bool:
    """Whether the model thinks while it places your own tags and the styles. Its own switch since 14 December
    (`tag_thinking_mass`): a long list can use up the thinking room before any answer is written. Until the owner
    sets it, it follows the audit's switch, as it did before."""
    own = app.get("tag_thinking_mass")
    return bool(app.get("tag_thinking_check", True)) if own is None else bool(own)


def todo(project: Project, scope: str = "new", ids: list[int] | None = None, which: str = "own") -> list[dict[str, Any]]:
    """The images a run takes: checked ones, and for "new" only those with no run on the list as it is now."""
    kind = LISTS[which]
    key = list_key(parse_list(project.store.settings().get(kind["setting"]) or ""))
    out = []
    for image in project.store.images():
        record = image.get("tagcheck") or {}
        if (image.get("health") or {}).get("unreadable") or image.get("missing") or not record.get("check"):
            continue
        if ids is not None and image["id"] not in ids:
            continue
        run = (record.get("mass") or {}).get(kind["run"]) or {}
        if scope == "all" or run.get("key") != key or run.get("error"):
            out.append(image)
    out.sort(key=lambda image: natural_key(image["rel"]))
    return out


class OwnTagsJob:
    """The model over the checked images, a few at a time, one step, once over each image."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient, image_base_url: str | None = None,
                 which: str = "own"):
        self.project, self.app, self.publish = project, app_settings, publish
        self.which, self.kind = which, LISTS[which]
        self.client_factory, self.image_base_url = client_factory, image_base_url
        self.state, self.message = "idle", ""
        self.done = self.total = self.failed = self.added = 0
        self.at_once = requests_at_once(app_settings)
        self.now: dict[int, str] = {}
        self._stop = False
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    def status(self) -> dict[str, Any]:
        return {"which": self.which, "state": self.state, "message": self.message, "done": self.done, "total": self.total, "failed": self.failed,
                "added": self.added, "at_once": self.at_once, "stopping": self._stop and self.busy, "now": list(self.now.values())}

    def _tell(self) -> None:
        self.publish({"type": "own_progress", **self.status()})

    def start(self, images: list[dict[str, Any]]) -> None:
        if self.busy:
            raise OwnTagError(f"{self.kind['name']} are already being placed.")
        ds = self.project.store.settings()
        self.items = parse_list(ds.get(self.kind["setting"]) or "")
        if not self.items:
            raise OwnTagError(self.kind["empty"])
        if not (self.app.get("model") or "").strip():
            raise OwnTagError("Pick a Captioner (captioning model) in Candy Shop (Connect) first.")
        if not images:
            raise OwnTagError("Every checked image already has an answer for this list. Choose \"Every image\" to ask again.")
        self.recipe = own_recipe(ds.get(self.kind["recipe"]) or "", self.which)
        self.state, self.message, self._stop = "running", "", False
        self.done = self.failed = self.added = 0
        self.total = len(images)
        self._task = asyncio.create_task(self._run([image["id"] for image in images]))

    def stop(self) -> None:
        self._stop = True
        self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    async def _run(self, image_ids: list[int]) -> None:
        project, store = self.project, self.project.store
        settings, votes = _settings(self.app)
        background = store.settings().get("background", "#ffffff")
        facts, held, key = tagcheck.known_facts(project), tagcheck.held_tags(project), list_key(self.items)
        thinking = mass_thinking(self.app)
        model = self.app["model"]
        by, run_key = self.kind["by"], self.kind["run"]
        client = self.client_factory(self.app)
        gate = asyncio.Semaphore(self.at_once)

        async def one(image_id: int) -> None:
            async with gate:
                image = store.image(image_id)
                if self._stop or not image:
                    return
                self.now[image_id] = image["rel"]
                self._tell()
                try:
                    url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]), background)
                    http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                    chat = messages(self.recipe, url, self.items, image.get("note") or "", facts, http_url)
                    rounds = [await ask_once(client, model, chat, self.items, thinking, settings, None, 600) for _ in range(votes)]
                    reads = [r["read"] for r in rounds if r["read"] is not None]
                    present = decide(reads, self.items)
                    lost = [r["error"] for r in rounds if r["error"]]
                    error = "" if reads else ("None of the replies could be read: " + "; ".join(dict.fromkeys(lost)) + " No tag was added. Run it again on this image.")
                    record = dict((store.image(image_id) or image).get("tagcheck") or {})
                    # What the model put here last time and no longer says is taken back; what the owner did stays.
                    mass = tagcheck.mass_part(record)
                    mass[by] = [] if reads else mass[by]
                    record["mass"] = mass
                    record, added = tagcheck.mass_add(record, present, by, held) if reads else (record, [])
                    # Seen by the model and in the list already some other way (the taggers, mostly): not added twice.
                    there = {same(t) for t in tagcheck.final_tags(tagcheck._without_mass(record), (), held)}
                    record["mass"][run_key] = {
                        "at": time.time(), "model": model, "key": key, "asked": [i["tag"] for i in self.items], "present": present,
                        "already": [t for t in present if same(t) in there],
                        "error": error, "votes_asked": len(rounds), "votes_lost": len(lost), "prompt": self.recipe["name"],
                        "message": user_text(self.recipe, self.items, image.get("note") or "", facts),
                        "votes": [{"reply": r["reply"], "error": r["error"], "seconds": r["seconds"], "reasoning": r.get("reasoning") or "",
                                   "present": (r["read"] or {}).get("present")} for r in rounds]}
                    store.update_image(image_id, tagcheck=record)
                    self.failed += 1 if error else 0
                    self.added += len(added)
                except Exception as exc:        # noqa: BLE001 - one image's failure is marked on it; the others go on
                    record = dict((store.image(image_id) or image).get("tagcheck") or {})
                    record["mass"] = {**tagcheck.mass_part(record), run_key: {"at": time.time(), "model": model, "key": key, "present": [],
                                                                             "asked": [i["tag"] for i in self.items], "votes": [],
                                                                             "error": f"The request could not be made: {exc}"}}
                    store.update_image(image_id, tagcheck=record)
                    self.failed += 1
                finally:
                    self.now.pop(image_id, None)
                    self.done += 1
                    self._tell()

        try:
            await asyncio.gather(*(one(image_id) for image_id in image_ids))
            self.state = "stopped" if self._stop and self.done < self.total else "done"
            self.message = (f"Stopped. {self.done} of {self.total} images asked." if self.state == "stopped" else
                            f"{self.kind['name']}: {self.done} images asked, {self.added} tags added" + (f", {self.failed} need a look." if self.failed else "."))
        except Exception as exc:            # noqa: BLE001
            self.state, self.message = "failed", f"Placing {'the style tags' if self.which == 'style' else 'your own tags'} stopped: {exc}"
        finally:
            await client.close()
            self.now = {}
            self._tell()


# -- Taste Test: trying the list and its meanings ------------------------------------------------------

def plan(project: Project, body: dict[str, Any], app_settings: dict[str, Any]) -> dict[str, Any]:
    which = which_list(body.get("list"))
    kind = LISTS[which]
    items = parse_list(body.get("own_tags") if isinstance(body.get("own_tags"), str) else project.store.settings().get(kind["setting"]) or "")
    if not items:
        raise OwnTagError("Write the tags to try, one per line, as \"tag: what it means\".")
    picked = [str(a) for a in body.get("arms") or []] or [project.store.settings().get(kind["recipe"]) or kind["builtin"]]
    arms = []
    for recipe_id in dict.fromkeys(picked):
        recipe = own_recipe(recipe_id, which)
        arms.append({"id": recipe["id"], "name": recipe["name"], "step": recipe["step"], "thinking": body.get("thinking", True) is not False,
                     **{k: recipe.get(k) or "" for k in ("system", "facts_line", "note_line")}})
    seeds = [int(s) for s in body.get("seeds") or [1, 2, 3]][:6]
    images = [i for i in project.store.images() if not (i.get("health") or {}).get("unreadable") and not i.get("missing")]
    if body.get("images") == "pins":
        pinned = set(project.store.testset())
        images = [i for i in images if i["id"] in pinned]
    if not images:
        raise OwnTagError("Pin a few images to the Sampler Box first, or choose every image.")
    try:
        limit = max(30, min(3600, int(body.get("limit") or 600)))
    except (TypeError, ValueError):
        raise OwnTagError("The time limit is a number of seconds.")
    settings, votes = _settings(app_settings)
    return {"kind": "owntags", "list": which, "arms": arms, "hints": "with", "seeds": seeds, "limit": limit, "items": items,
            "image_ids": [i["id"] for i in sorted(images, key=lambda i: natural_key(i["rel"]))],
            "images": "pins" if body.get("images") == "pins" else "all", "facts": tagcheck.known_facts(project),
            "own_settings": {"temperature": settings["temperature"], "max_tokens_thinking": settings["max_tokens_thinking"]}, "votes_in_use": votes}


async def run_one(client: ModelClient, model: str, config: dict[str, Any], arm: dict[str, Any], image: dict[str, Any], url: str,
                  http_url: str | None, seed: int, settings: dict[str, Any], live: Callable[[str, str], Awaitable[None]]) -> dict[str, Any]:
    """One image, one seed: a single request, so the test shows each answer on its own."""
    items = config["items"]
    note = (image.get("note") or "").strip()
    chat = messages(arm, url, items, note, config.get("facts") or "", http_url)
    mine = {**settings, **(config.get("own_settings") or {})}
    one = await ask_once(client, model, chat, items, bool(arm.get("thinking")), mine, seed, config["limit"], live)
    read = one["read"] or {"present": [], "absent": []}
    return {"image_id": image["id"], "rel": image["rel"], "arm": arm["id"], "seed": seed, "hints": True, "note": note,
            "present": read["present"], "absent": read["absent"], "seconds": one["seconds"], "error": one["error"],
            "check": {"reply": one["reply"], "reasoning": one.get("reasoning") or "", "thought": one.get("thought"), "request": one.get("request") or {},
                      "message": user_text(arm, items, note, config.get("facts") or "")}}


def detail(trial: dict[str, Any]) -> dict[str, Any]:
    config = trial["config"]
    items = config["items"]
    arms = [{k: arm.get(k) for k in ("id", "name", "thinking")} for arm in config["arms"]]
    by_image: dict[int, dict[str, Any]] = {}
    for r in trial["results"]:
        block = by_image.setdefault(r["image_id"], {"image_id": r["image_id"], "rel": r["rel"], "note": r["note"], "cells": {}})
        block["cells"].setdefault(r["arm"], []).append({k: r.get(k) for k in ("seed", "present", "absent", "seconds", "error", "check")})
    for block in by_image.values():
        block["steady"] = {}
        for arm_id, cells in block["cells"].items():
            good = [c for c in cells if not c["error"]]
            # For each tag: in how many of the readable answers it was present. "split" is where the seeds disagree.
            block["steady"][arm_id] = {i["tag"]: sum(1 for c in good if i["tag"] in c["present"]) for i in items}
            block.setdefault("asked", {})[arm_id] = len(good)
    summary = []
    for arm in arms:
        mine = [r for r in trial["results"] if r["arm"] == arm["id"]]
        blocks = [b for b in by_image.values() if arm["id"] in b["cells"]]
        for item in items:
            tag = item["tag"]
            every = sum(1 for b in blocks if b["asked"][arm["id"]] and b["steady"][arm["id"]][tag] == b["asked"][arm["id"]])
            never = sum(1 for b in blocks if b["asked"][arm["id"]] and b["steady"][arm["id"]][tag] == 0)
            summary.append({"arm": arm["id"], "name": arm["name"], "tag": tag, "meaning": item["meaning"], "images": len(blocks),
                            "always": every, "never": never, "split": len([b for b in blocks if b["asked"][arm["id"]]]) - every - never})
        arm["failed"] = sum(1 for r in mine if r["error"])
        arm["seconds"] = round(sum(r["seconds"] for r in mine) / max(1, len(mine)), 1)
    return {"kind": "owntags", "list": which_list(config.get("list")), "id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
            "model": config.get("model") or "", "hints": "with", "hint_modes": ["with"], "seeds": config["seeds"], "arms": arms,
            "items": items, "facts": config.get("facts") or "", "warnings": [], "thinking_control": config.get("thinking_control"),
            "votes_in_use": config.get("votes_in_use"), "own_settings": config.get("own_settings"),
            "images": sorted(by_image.values(), key=lambda block: natural_key(block["rel"])), "summary": summary, "count": len(trial["results"])}


WHAT = ("Each result is one image, one seed: a single request that showed the model the image, the tags of the list with "
        "their meanings, the dataset hint and that image's hint, and asked which tags the image shows. \"present\" and "
        "\"absent\" are its answer. Seeds differ only by chance, so a tag that is present on some seeds and absent on others "
        "(\"split\") is one the model is unsure of on that image. In Label Maker the same request is asked several times per "
        "image and a tag is added when more than half of the readable replies say present. No review and no tag file was "
        "changed by this test, and the app did not judge whether an answer is right. For the Styles list, Label Maker also "
        "leaves out a style the image's tags already hold, so no tag is there twice; this test shows the model's answer alone.")


def export_json(trial: dict[str, Any]) -> dict[str, Any]:
    config = trial["config"]
    return {"test": trial["label"], "kind": "style tags" if config.get("list") == "style" else "your own tags", "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trial["created"])),
            "state": trial["state"], "model": config.get("model"), "seeds": config["seeds"], "note": WHAT,
            "own_tags": config["items"], "dataset_hint": config.get("facts") or "", "settings": config.get("own_settings"),
            "votes_label_maker_uses": config.get("votes_in_use"),
            "prompts": [{k: arm.get(k) for k in ("id", "name", "thinking", "system")} for arm in config["arms"]],
            "summary": detail(trial)["summary"],
            "results": [{k: r.get(k) for k in ("rel", "arm", "seed", "note", "present", "absent", "seconds", "error", "check")} for r in trial["results"]]}


def export_markdown(trial: dict[str, Any], settings_line: Callable[[dict[str, Any]], str]) -> str:
    config, d = trial["config"], detail(trial)
    lines = [f"# CandyCaption {'style-tags' if config.get('list') == 'style' else 'own-tags'} test: {trial['label']}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M', time.localtime(trial['created']))}", f"- Model: {config.get('model')}",
             f"- Seeds: {', '.join(str(s) for s in config['seeds'])}", f"- Dataset hint: {config.get('facts') or '(none)'}",
             f"- State: {trial['state']}", f"- {WHAT}", "", "## The tags and their meanings", ""]
    lines += [f"- **{i['tag']}**: {i['meaning'] or '(no meaning given)'}" for i in config["items"]]
    for arm in config["arms"]:
        lines += ["", f"<details><summary>Prompt: {arm['name']} (thinking {'on' if arm.get('thinking') else 'off'})</summary>", "", "```text", arm["system"], "```", "", "</details>"]
    lines += ["", "## Totals", "", "Per tag: on how many images every seed said present, no seed did, or the seeds disagreed.", "",
              "| Prompt | Tag | Images | Present on every seed | Present on none | Seeds disagree |", "|---|---|---:|---:|---:|---:|"]
    lines += [f"| {s['name']} | {s['tag']} | {s['images']} | {s['always']} | {s['never']} | {s['split']} |" for s in d["summary"]]
    lines += ["", "## The images", ""]
    names = {arm["id"]: arm["name"] for arm in config["arms"]}
    for block in d["images"]:
        lines += [f"### {block['rel']}", "", f"- Hint: {block['note'] or '(none)'}"]
        for arm_id, cells in block["cells"].items():
            for c in sorted(cells, key=lambda c: c["seed"]):
                lines += [f"- **{names.get(arm_id, arm_id)}**, seed {c['seed']} ({c['seconds']} s): "
                          + (f"needs a look: {c['error']}" if c["error"] else f"present: {', '.join(c['present']) or '(none)'}; absent: {', '.join(c['absent']) or '(none)'}")]
        lines += [""]
    return "\n".join(lines).rstrip() + "\n"
