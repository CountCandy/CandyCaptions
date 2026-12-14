"""Bad Apples in Taste Test (Test bench): a check that runs after the captions are written, to find the ones with
factual mistakes so the owner reads those first.

Three methods, each an arm of the test, run on the same captions:

- A, cross-checks (`crosscheck.py`): code compares the caption with the tags it was written with. No model is asked.
- B, critic: a second model is shown the image, the owner's hints and the caption, no tags, and lists the
  statements the image contradicts, as JSON. It never rewrites anything. A model from another family is the point:
  the model that wrote a caption tends to agree with its own misreadings.
- A + B: the cross-checks, and the critic is also given the tags as leads to check against the image.

The captions come from a finished caption test (one of its recipes) or from the caption files in the folder.
Every method only flags. Nothing here changes a caption, a tag file or anything in Candy Factory, and no request
goes round twice. Whether a flag is right is for the owner, or the owner's scoring model, to judge from the export.
"""

from __future__ import annotations

import re
import time
from typing import Any, Awaitable, Callable

from .capstep import _send
from .client import ModelClient, image_part, redact, text_part
from .config import MODEL_DEFAULTS
from .dataset import Project
from .multitag import read_json
from .recipes import RecipeError, get_recipe, sampling_for, split_tags
from .store import natural_key
from . import crosscheck, tagcheck

METHODS = {
    "code": ("A: cross-checks", "code compares the caption with its tags; no model is asked"),
    "critic": ("B: critic", "a second model checks the caption against the image and your hints, without the tags"),
    "both": ("A + B: cross-checks and critic with tags", "the cross-checks, and the critic is also given the tags as leads"),
}
CATEGORIES = ("color", "hallucination", "crop", "gaze", "text", "count", "major_omission")
REQUEST = "Check this caption against the image."
CAPTION_LINE = "Caption to check:\n{caption}"
TAGS_LINE = ("Tags for this image, from automatic taggers and a model's check. Some may be wrong; use them only as leads "
             "to check against the image:\n{tags}")
NOT_JSON = ("The critic's reply was not the JSON that was asked for, so it could not be read. Its reply is below. "
            "If it was cut off, raise \"Longest answer\" or the thinking room in Candy Shop (Connect).")


class AppleError(Exception):
    """A Bad Apples test cannot be started. The message says why, in plain words."""


def _key(image_id: int, seed: int, hints: bool) -> str:
    return f"{image_id}|{seed}|{1 if hints else 0}"


def _sure(image: dict[str, Any]) -> list[str] | None:
    """The tags all three taggers agreed on for this image, or None when it was not tagged by Hybrid B."""
    route = ((((image.get("tagcheck") or {}).get("check") or {}).get("hybrid") or {}).get("route")) or {}
    return [tag for tag, how in route.items() if str(how) == "3/3"] if route else None


def critic_recipe(picked: str = "") -> dict[str, Any]:
    try:
        recipe = get_recipe(picked or "critic")
    except RecipeError:
        raise AppleError("That critic prompt is gone. Pick another one.")
    if recipe.get("step") != "critic":
        raise AppleError(f"\"{recipe['name']}\" is not a critic prompt.")
    return recipe


def plan(project: Project, body: dict[str, Any], app_settings: dict[str, Any]) -> dict[str, Any]:
    wanted = [m for m in METHODS if m in (body.get("methods") or [])]
    if not wanted:
        raise AppleError("Tick at least one method to run.")
    asks = any(m != "code" for m in wanted)
    recipe = critic_recipe(str(body.get("recipe") or ""))
    critic = str(app_settings.get("critic_model") or "").strip() or str(app_settings.get("model") or "").strip()
    if asks and not critic:
        raise AppleError("No critic model is chosen. Pick one in Candy Shop (Connect), under \"Caption critic\".")
    thinking = body.get("thinking", True) is not False
    arms = [{"id": m, "method": m, "name": METHODS[m][0], "about": METHODS[m][1], "tags": m == "both", "thinking": thinking and m != "code"}
            for m in wanted]
    try:
        limit = max(30, min(3600, int(body.get("limit") or 600)))
    except (TypeError, ValueError):
        raise AppleError("The time limit is a number of seconds.")
    images = {i["id"]: i for i in project.store.images() if not (i.get("health") or {}).get("unreadable") and not i.get("missing")}
    if body.get("images") == "pins":
        pinned = set(project.store.testset())
        images = {n: i for n, i in images.items() if n in pinned}
    captions: dict[str, dict[str, Any]] = {}
    source = str(body.get("source") or "files")
    if source == "files":
        seeds, hints = [1], "with"
        held = tagcheck.held_tags(project)
        for image in images.values():
            text = project.read_caption(image).strip()
            if not text:
                continue
            record = image.get("captionrun") or {}
            mine = (record.get("caption") or "").strip() == text or ((record.get("saved") or {}).get("text") or "").strip() == text
            tags = record.get("tags") if mine and record.get("tags") is not None else ", ".join(tagcheck.for_model(split_tags(project.read_tags(image)), held))
            captions[_key(image["id"], 1, True)] = {
                "caption": text, "tags": ", ".join(split_tags(tags or "")), "note": (image.get("note") or "").strip(),
                "sheet": ((record.get("sheet") or {}).get("text") or "") if mine else "", "sure": _sure(image),
                "recipe": ((record.get("recipe") or {}).get("name") or "") if mine else ""}
        came = {"kind": "files", "label": "the caption files in the folder", "arm": ""}
        if not captions:
            raise AppleError("None of these images has a caption file yet. Write captions in Candy Factory (Run) first, or check a caption test.")
    else:
        earlier = project.store.trial(int(source)) if source.isdigit() else None
        if earlier is None or (earlier["config"].get("kind") or "caption") != "caption":
            raise AppleError("The caption test that was chosen is gone. Pick the captions again.")
        old = earlier["config"]
        arm = next((a for a in old["arms"] if a["id"] == str(body.get("source_arm") or "")), old["arms"][0])
        seeds, hints = list(old["seeds"]), old["hints"]
        for r in earlier["results"]:
            if r["arm"] != arm["id"] or not (r.get("caption") or "").strip() or r["image_id"] not in images:
                continue
            captions[_key(r["image_id"], r["seed"], r["hints"])] = {
                "caption": r["caption"].strip(), "tags": r.get("tags") or "", "note": r.get("note") or "",
                "sheet": ((r.get("sheet") or {}).get("text") or ""), "sure": _sure(images[r["image_id"]]), "recipe": arm["name"]}
        came = {"kind": "test", "label": earlier["label"], "arm": arm["name"], "id": earlier["id"]}
        if not captions:
            raise AppleError(f"The test \"{earlier['label']}\" has no finished captions by \"{arm['name']}\" for these images.")
    ids = sorted({int(k.split("|")[0]) for k in captions}, key=lambda n: natural_key(images[n]["rel"]))
    return {"kind": "apples", "arms": arms, "hints": hints, "seeds": seeds, "limit": limit, "image_ids": ids,
            "images": "pins" if body.get("images") == "pins" else "all", "captions": captions, "source": came,
            "facts": tagcheck.known_facts(project), "name": tagcheck.caption_name(project), "critic_model": critic if asks else "",
            "same_model": asks and critic == str(app_settings.get("model") or "").strip() and not str(app_settings.get("critic_model") or "").strip(),
            "recipe": {k: recipe.get(k) or "" for k in ("id", "name", "system", "facts_line", "note_line")} if asks else None,
            "median_words": crosscheck.usual_length([c["caption"] for c in captions.values()])}


NAME_LINE = "The owner calls the character \"{name}\". The caption uses that name on purpose; it is not a mistake."


def critic_text(recipe: dict[str, Any], caption: str, tags: str = "", note: str = "", facts: str = "", name: str = "") -> str:
    """The message the critic gets after the image: the caption, then the tags (method A + B only), then the hints."""
    parts = [REQUEST, CAPTION_LINE.format(caption=caption)]
    if name.strip() and name.strip().lower() in caption.lower():
        parts.append(NAME_LINE.format(name=name.strip()))
    if tags.strip():
        parts.append(TAGS_LINE.format(tags=tags.strip()))
    if facts.strip() and recipe.get("facts_line"):
        parts.append(recipe["facts_line"].format(facts=facts.strip()))
    if note.strip() and recipe.get("note_line"):
        parts.append(recipe["note_line"].format(note=note.strip()))
    return "\n\n".join(parts)


def critic_messages(recipe: dict[str, Any], image_url: str, caption: str, tags: str = "", note: str = "", facts: str = "",
                    http_url: str | None = None, name: str = "") -> list[dict[str, Any]]:
    return [{"role": "system", "content": recipe["system"]},
            {"role": "user", "content": [image_part(image_url, http_url), text_part(critic_text(recipe, caption, tags, note, facts, name))]}]


def _plain(text: str) -> str:
    """Text for comparing a quote with the caption: one case, single spaces, and every kind of quotation mark as
    one character. A critic often turns the caption's "TOS" into 'TOS' inside its JSON."""
    return " ".join(re.sub("[\"'“”‘’`«»]", "'", text.lower()).split()).strip(" '.,")


def read_reply(reply: str, caption: str) -> tuple[list[dict[str, Any]] | None, bool | None]:
    """(the critic's issues as flags, its "ok"), or (None, None) when the reply was not the JSON asked for.
    An issue whose quote is not in the caption is kept but marked and made low: the critic did not point at
    anything the caption says."""
    answer = read_json(reply or "")
    if answer is None or not isinstance(answer.get("issues", []), list):
        return None, None
    flags, text = [], _plain(caption)
    for issue in answer.get("issues") or []:
        if not isinstance(issue, dict):
            continue
        quote, problem = str(issue.get("quote") or "").strip(), str(issue.get("problem") or "").strip()
        if not quote and not problem:
            continue
        category = str(issue.get("category") or "").strip().lower().replace(" ", "_")
        loose = bool(quote) and _plain(quote) not in text
        severity = "high" if str(issue.get("severity") or "").strip().lower() == "high" and not loose else "low"
        flags.append({"source": "critic", "kind": category if category in CATEGORIES else "other", "severity": severity,
                      "tag": "", "quote": quote, "why": problem, "sheet": "", "loose": loose})
    return flags, bool(answer.get("ok")) if "ok" in answer else not flags


async def run_one(client: ModelClient, config: dict[str, Any], arm: dict[str, Any], image: dict[str, Any], url: str,
                  http_url: str | None, with_hints: bool, seed: int, settings: dict[str, Any],
                  live: Callable[[str, str], Awaitable[None]]) -> dict[str, Any] | None:
    """One caption through one method. None when this image has no caption for this seed and hints."""
    item = (config.get("captions") or {}).get(_key(image["id"], seed, with_hints))
    if not item:
        return None
    caption, tags = item["caption"], item.get("tags") or ""
    out: dict[str, Any] = {"image_id": image["id"], "rel": image["rel"], "arm": arm["id"], "seed": seed, "hints": with_hints,
                           "note": item.get("note") or "", "caption": caption, "words": len(caption.split()), "flags": [],
                           "seconds": 0.0, "error": "", "asked": False, "ok": None, "check": None}
    if arm["method"] in ("code", "both"):
        out["flags"] += crosscheck.run(caption, split_tags(tags), item.get("sheet") or "", item.get("sure"), config.get("median_words") or 0.0)
    if arm["method"] in ("critic", "both"):
        recipe = config["recipe"]
        # The critic keeps its own low temperature, whatever Candy Shop's is: it reports, it does not write.
        settings = {**MODEL_DEFAULTS, **(settings or {}), "temperature": CRITIC_TEMPERATURE}
        messages = critic_messages(recipe, url, caption, tags if arm.get("tags") else "", item.get("note") or "", config.get("facts") or "", http_url, config.get("name") or "")
        route, body = client.build(config["critic_model"], messages, sampling=sampling_for(settings, bool(arm.get("thinking")), seed),
                                   max_tokens=int(settings["max_tokens"]), stream=True, think=True)
        sent = await _send(client, route, body, config["limit"],
                           "The critic's reply was cut off at the token limit before the JSON was finished. Raise \"Longest answer\" in Candy Shop (Connect).",
                           lambda t: live("text", t), lambda t: live("thinking", t))
        found, ok = read_reply(sent["text"], caption)
        out.update(asked=True, seconds=sent["seconds"], ok=ok, error=sent["error"] or (NOT_JSON if found is None else ""),
                   check={"reply": sent["text"] or sent.get("partial") or "", "reasoning": sent["thinking"], "thought": sent["thought"],
                          "request": redact(body), "message": critic_text(recipe, caption, tags if arm.get("tags") else "", item.get("note") or "", config.get("facts") or "", config.get("name") or "")})
        out["flags"] += found or []
    out["verdict"] = crosscheck.verdict(out["flags"])
    return out


# -- reading a finished test -------------------------------------------------------------------------

MODES = {"without": [False], "with": [True], "both": [False, True]}


def detail(trial: dict[str, Any]) -> dict[str, Any]:
    config = trial["config"]
    arms = [{k: arm.get(k) for k in ("id", "method", "name", "about", "tags", "thinking")} for arm in config["arms"]]
    modes = MODES[config["hints"]]
    by_image: dict[int, dict[str, Any]] = {}
    for r in trial["results"]:
        block = by_image.setdefault(r["image_id"], {"image_id": r["image_id"], "rel": r["rel"], "note": "", "captions": {}, "cells": {}, "worst": "clean"})
        if r["note"]:
            block["note"] = r["note"]
        mode = "with" if r["hints"] else "without"
        item = (config.get("captions") or {}).get(_key(r["image_id"], r["seed"], r["hints"])) or {}
        block["captions"].setdefault(f"{mode}|{r['seed']}", {"seed": r["seed"], "caption": r["caption"], "words": r["words"],
                                                               "tags": item.get("tags") or "", "sheet": item.get("sheet") or "",
                                                               "votes": item.get("sure") is not None})
        block["cells"].setdefault(f"{mode}|{r['arm']}", []).append(
            {k: r.get(k) for k in ("seed", "verdict", "flags", "seconds", "error", "asked", "ok", "check")})
    for block in by_image.values():
        for mode in ("with", "without"):
            marks = [c["verdict"] for key, cells in block["cells"].items() if key.startswith(f"{mode}|") for c in cells]
            block[f"worst_{mode}"] = "flagged" if "flagged" in marks else "glance" if "glance" in marks else "clean"
    summary = []
    for with_hints in modes:
        mine_all = [r for r in trial["results"] if r["hints"] == with_hints]
        for arm in arms:
            mine = [r for r in mine_all if r["arm"] == arm["id"]]
            summary.append({"arm": arm["id"], "name": arm["name"], "hints": with_hints, "captions": len(mine),
                            "flagged": sum(1 for r in mine if r["verdict"] == "flagged"), "glance": sum(1 for r in mine if r["verdict"] == "glance"),
                            "clean": sum(1 for r in mine if r["verdict"] == "clean"), "failed": sum(1 for r in mine if r["error"]),
                            "high": sum(1 for r in mine for f in r["flags"] if f["severity"] == "high"),
                            "low": sum(1 for r in mine for f in r["flags"] if f["severity"] == "low"),
                            "seconds": round(sum(r["seconds"] for r in mine) / max(1, len(mine)), 1)})
    return {"kind": "apples", "id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
            "model": config.get("critic_model") or "", "same_model": bool(config.get("same_model")), "hints": config["hints"],
            "seeds": config["seeds"], "arms": arms, "source": config.get("source") or {}, "facts": config.get("facts") or "",
            "recipe": {k: (config.get("recipe") or {}).get(k) or "" for k in ("id", "name")}, "warnings": [],
            "thinking_control": config.get("thinking_control"), "median_words": config.get("median_words") or 0,
            "hint_modes": ["with" if h else "without" for h in modes],
            "images": sorted(by_image.values(), key=lambda block: natural_key(block["rel"])),
            "summary": summary, "count": len(trial["results"])}


WHAT = ("Each result is one caption through one method. Method A (\"code\") compares the caption with the tags it was written "
        "with, in code: \"high\" flags are gaze, framing, eye color and hair color; \"low\" flags are clothing color, things all "
        "three taggers saw that the caption never names, and a caption far shorter than the others. A flag from A means the "
        "caption and a tag disagree; either one may be the mistake. \"sheet\" on a flag says the fact sheet made the same "
        "statement as the caption. Method B (\"critic\") is a second model shown the image, the owner's hints and the caption, "
        "no tags; method A + B (\"both\") is the cross-checks plus the critic with the tags as leads. A critic flag has the "
        "category, the words it quoted from the caption and what it says the image shows; \"loose\" means the quoted words are "
        "not in the caption, and such a flag is made low. \"verdict\" is \"flagged\" (a high flag), \"glance\" (only low flags) "
        "or \"clean\". No caption was changed, and the app did not judge whether a flag is right.")


def export_json(trial: dict[str, Any]) -> dict[str, Any]:
    config = trial["config"]
    items = config.get("captions") or {}
    return {
        "test": trial["label"], "kind": "bad apples (caption check)", "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trial["created"])),
        "state": trial["state"], "captions_from": config.get("source"), "critic_model": config.get("critic_model") or None,
        "critic_is_the_caption_model": bool(config.get("same_model")), "hints": config["hints"], "seeds": config["seeds"],
        "note": WHAT, "model_settings": config.get("model_settings"), "dataset_hint": config.get("facts") or "",
        "usual_caption_length_in_words": config.get("median_words") or None,
        "methods": [{k: arm.get(k) for k in ("id", "name", "about", "tags", "thinking")} for arm in config["arms"]],
        "critic_prompt": config.get("recipe"),
        "results": [{**{k: r.get(k) for k in ("rel", "arm", "seed", "hints", "note", "caption", "words", "verdict", "flags", "ok", "seconds", "error")},
                     "tags": (items.get(_key(r["image_id"], r["seed"], r["hints"])) or {}).get("tags") or "",
                     "fact_sheet": (items.get(_key(r["image_id"], r["seed"], r["hints"])) or {}).get("sheet") or "",
                     "check": r.get("check")} for r in trial["results"]],
    }


def _flag_line(flag: dict[str, Any]) -> str:
    kind = crosscheck.NAMES.get(flag["kind"], flag["kind"].replace("_", " "))
    quote = f" \"{flag['quote']}\":" if flag.get("quote") and flag["source"] == "critic" else ""
    extra = " (the quoted words are not in the caption)" if flag.get("loose") else ""
    return f"  - {flag['severity']}, {kind}:{quote} {flag['why']}{extra}" + (f" {flag['sheet']}" if flag.get("sheet") else "")


def export_markdown(trial: dict[str, Any], settings_line: Callable[[dict[str, Any]], str]) -> str:
    config, d = trial["config"], detail(trial)
    source = config.get("source") or {}
    arms = {arm["id"]: arm for arm in config["arms"]}
    lines = [f"# CandyCaption Bad Apples (caption check): {trial['label']}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M', time.localtime(trial['created']))}",
             f"- Captions from: {source.get('label')}" + (f", recipe \"{source['arm']}\"" if source.get("arm") else ""),
             f"- Critic model: {config.get('critic_model') or '(none: only the cross-checks ran)'}"
             + (" (the same model that wrote the captions, so it shares its blind spots)" if config.get("same_model") else ""),
             f"- Seeds: {', '.join(str(s) for s in config['seeds'])}", f"- Hints: {config['hints']}",
             f"- Dataset hint: {config.get('facts') or '(none)'}", f"- State: {trial['state']}",
             *([f"- Model settings (Candy Shop): {settings_line(config['model_settings'])}"] if config.get("model_settings") and config.get("critic_model") else []),
             f"- {WHAT}", "", "## The methods", ""]
    lines += [f"- **{arm['name']}**: {arm['about']}" + (f"; thinking {'on' if arm.get('thinking') else 'off'}" if arm["method"] != "code" else "")
              for arm in config["arms"]]
    if config.get("recipe"):
        lines += ["", f"<details><summary>Critic prompt: {config['recipe']['name']}</summary>", "", "```text", config["recipe"]["system"], "```", "", "</details>"]
    lines += ["", "## Totals", "", "| Method | Hints | Captions | Flagged | Worth a glance | Clean | Need a look | High flags | Low flags | Seconds each |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    lines += [f"| {s['name']} | {'with' if s['hints'] else 'without'} | {s['captions']} | {s['flagged']} | {s['glance']} | {s['clean']} | "
              f"{s['failed']} | {s['high']} | {s['low']} | {s['seconds']} |" for s in d["summary"]]
    lines += ["", "## The captions", ""]
    blocks: dict[tuple[str, bool, int], list[dict[str, Any]]] = {}
    for r in trial["results"]:
        blocks.setdefault((r["rel"], r["hints"], r["seed"]), []).append(r)
    items = config.get("captions") or {}
    for (rel, hints, seed) in sorted(blocks, key=lambda k: (natural_key(k[0]), k[1], k[2])):
        mine = blocks[(rel, hints, seed)]
        item = items.get(_key(mine[0]["image_id"], seed, hints)) or {}
        lines += [f"### {rel}" + (f", seed {seed}" if len(config["seeds"]) > 1 else "") + (f", {'with' if hints else 'without'} hint" if config["hints"] == "both" else ""), "",
                  f"- Hint: {mine[0]['note'] or '(none)'}", f"- Tags: {item.get('tags') or '(none)'}", f"- Caption ({mine[0]['words']} words): {mine[0]['caption']}"]
        if item.get("sheet"):
            lines += ["", "<details><summary>Fact sheet (step 1)</summary>", "", "```text", item["sheet"], "```", "", "</details>"]
        lines += [""]
        for r in mine:
            arm = arms.get(r["arm"], {"name": r["arm"]})
            lines += [f"- **{arm['name']}**: {r['verdict']}" + (f" ({r['seconds']} s)" if r.get("asked") else "")]
            if r["error"]:
                lines += [f"  - Needs a look: {r['error']}"]
            lines += [_flag_line(f) for f in r["flags"]]
        lines += [""]
    return "\n".join(lines).rstrip() + "\n"


# -- Candy Factory's caption check ---------------------------------------------------------------------
# The same methods, run as a step after the captions are written. What it finds is kept with each image (the
# store's `critique` column) and shown in Candy Factory and the Sorting Table, and Sweet Talk is told about it.
# A check belongs to the exact caption it read: once the caption changes, the check is out of date and not shown
# as current.

CRITIC_TEMPERATURE = 0.2


def caption_now(project: Project, image: dict[str, Any]) -> str:
    """The caption as it stands: the file when there is one, else the one Candy Factory wrote and has not saved."""
    return project.read_caption(image).strip() or ((image.get("captionrun") or {}).get("caption") or "").strip()


def critique(project: Project, image: dict[str, Any], text: str | None = None) -> dict[str, Any] | None:
    """What the page shows of this image's caption check, or None when it has never been checked.
    "stale": the caption has changed since, so the flags are about an older text."""
    record = image.get("critique") or {}
    if not record.get("at"):
        return None
    text = caption_now(project, image) if text is None else text
    return {"at": record["at"], "verdict": record.get("verdict") or "clean", "flags": record.get("flags") or [], "error": record.get("error") or "",
            "method": record.get("method") or "", "model": record.get("model") or "", "seconds": record.get("seconds") or 0,
            "stale": (record.get("caption") or "").strip() != text.strip()}


def talk_lines(found: dict[str, Any] | None) -> str:
    """The caption check's findings as lines for Sweet Talk, or "" when there is nothing current to tell."""
    if not found or found["stale"] or not found["flags"]:
        return ""
    lines = []
    for f in found["flags"]:
        kind = crosscheck.NAMES.get(f["kind"], f["kind"].replace("_", " "))
        if f["source"] == "critic":
            lines.append(f"- {kind}: \"{f['quote']}\": {f['why']}" if f.get("quote") else f"- {kind}: {f['why']}")
        else:
            lines.append(f"- {kind}: {f['why']}")
    return "\n".join(lines)


def to_check(project: Project, scope: str = "new", ids: list[int] | None = None) -> list[dict[str, Any]]:
    """The images a check takes: every image with a caption ("all"), or only those never checked, whose check
    failed, or whose caption changed since ("new")."""
    out = []
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable") or image.get("missing"):
            continue
        text = caption_now(project, image)
        if not text or (ids is not None and image["id"] not in ids):
            continue
        found = critique(project, image, text)
        if ids is not None or scope == "all" or not found or found["stale"] or found["error"]:
            out.append(image)
    out.sort(key=lambda image: natural_key(image["rel"]))
    return out


class CheckRun:
    """Bad Apples over the dataset's captions, a few at a time. One step, once over each image; nothing is retried."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient, image_base_url: str | None = None):
        from .config import requests_at_once
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.image_base_url = client_factory, image_base_url
        self.state, self.message = "idle", ""
        self.done = self.total = self.failed = self.flagged = 0
        self.at_once = requests_at_once(app_settings)
        self.method, self.model = "both", ""
        self.now: dict[int, str] = {}
        self._stop = False
        self._task: Any = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "message": self.message, "done": self.done, "total": self.total, "failed": self.failed,
                "flagged": self.flagged, "method": self.method, "model": self.model, "at_once": self.at_once,
                "stopping": self._stop and self.busy, "now": list(self.now.values())}

    def _tell(self) -> None:
        self.publish({"type": "check_progress", **self.status()})

    def start(self, images: list[dict[str, Any]], method: str = "both", picked: str = "") -> None:
        import asyncio
        if self.busy:
            raise AppleError("The captions are already being checked.")
        if method not in METHODS:
            raise AppleError("Pick a method for the check.")
        if not images:
            raise AppleError("Every caption has a check that is up to date. Choose \"Every caption\" to check them all again.")
        asks = method != "code"
        critic = str(self.app.get("critic_model") or "").strip() or str(self.app.get("model") or "").strip()
        if asks and not critic:
            raise AppleError("No critic model is chosen. Pick one in Candy Shop (Connect), under \"Caption critic\".")
        self.recipe = critic_recipe(picked) if asks else None
        self.method, self.model = method, critic if asks else ""
        self.state, self.message, self._stop = "running", "", False
        self.done = self.failed = self.flagged = 0
        self.total = len(images)
        self._task = asyncio.create_task(self._run([image["id"] for image in images]))

    def stop(self) -> None:
        """Start no new check. The ones in flight finish, and everything finished is kept."""
        self._stop = True
        self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    async def _run(self, image_ids: list[int]) -> None:
        import asyncio
        from .config import model_settings
        from .imaging import prepare_data_url
        project, store = self.project, self.project.store
        settings = model_settings(self.app)
        background = store.settings().get("background", "#ffffff")
        held = tagcheck.held_tags(project)
        every = [caption_now(project, i) for i in store.images()]
        arm = {"id": self.method, "method": self.method, "tags": self.method == "both", "thinking": self.app.get("critic_thinking", True) is not False}
        base = {"recipe": self.recipe, "critic_model": self.model, "limit": 600, "facts": tagcheck.known_facts(project),
                "name": tagcheck.caption_name(project),
                "median_words": crosscheck.usual_length([c for c in every if c])}
        client = self.client_factory(self.app)
        gate = asyncio.Semaphore(self.at_once if self.method != "code" else 16)

        async def one(image_id: int) -> None:
            async with gate:
                if self._stop:
                    return
                image = store.image(image_id)
                text = caption_now(project, image) if image else ""
                if not text:
                    self.done += 1
                    return
                self.now[image_id] = image["rel"]
                self._tell()
                record = image.get("captionrun") or {}
                mine = (record.get("caption") or "").strip() == text
                tags = record.get("tags") if mine and record.get("tags") is not None else ", ".join(tagcheck.for_model(split_tags(project.read_tags(image)), held))
                item = {"caption": text, "tags": ", ".join(split_tags(tags or "")), "note": (image.get("note") or "").strip(),
                        "sheet": ((image.get("factsheet") or {}).get("text") or "") if mine else "", "sure": _sure(image)}
                try:
                    url = "" if self.method == "code" else await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]), background)
                    http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url and url else None

                    async def live(kind: str, text_: str) -> None:
                        return None

                    result = await run_one(client, {**base, "captions": {_key(image_id, 1, True): item}}, arm, image, url, http_url, True, 1, settings, live)
                    check = result["check"] or {}
                    store.update_image(image_id, critique={
                        "at": time.time(), "caption": text, "method": self.method, "model": self.model, "verdict": result["verdict"],
                        "flags": result["flags"], "ok": result["ok"], "error": result["error"], "seconds": result["seconds"],
                        "reply": check.get("reply") or "", "reasoning": check.get("reasoning") or "", "message": check.get("message") or "",
                        "prompt": (self.recipe or {}).get("name") or ""})
                    self.failed += 1 if result["error"] else 0
                    self.flagged += 1 if result["verdict"] == "flagged" else 0
                except Exception as exc:        # noqa: BLE001 - one image's failure is marked on it; the others go on
                    store.update_image(image_id, critique={"at": time.time(), "caption": text, "method": self.method, "model": self.model,
                                                           "verdict": "clean", "flags": [], "ok": None, "seconds": 0,
                                                           "error": f"The check could not run on this caption: {exc}"})
                    self.failed += 1
                finally:
                    self.now.pop(image_id, None)
                    self.done += 1
                    self._tell()

        try:
            await asyncio.gather(*(one(image_id) for image_id in image_ids))
            self.state = "stopped" if self._stop and self.done < self.total else "done"
            self.message = (f"Stopped. {self.done} of {self.total} captions checked." if self.state == "stopped" else
                            f"Caption check done: {self.done} checked, {self.flagged} flagged" + (f", {self.failed} need a look." if self.failed else "."))
        except Exception as exc:            # noqa: BLE001
            self.state, self.message = "failed", f"The caption check stopped: {exc}"
        finally:
            await client.close()
            self.now = {}
            self._tell()
