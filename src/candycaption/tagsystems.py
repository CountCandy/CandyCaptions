"""Tagging-system tests in Taste Test (Test bench): the tagging systems side by side on the same images.

Each arm is a system with a prompt: Classic (the tag file as it is, then the tag check) or Hybrid B (multitag.py).
Hybrid A was retired on 9 December; tests that ran it still open. Every arm gets the same images, hints and seeds. The hybrid arms share one run of the
three taggers. Each result is the final tag list that system would hand to the owner's review, with what was
agreed on, what the model removed, what was added, and how long it took, so the owner's four measures can be
read off: tags one system kept that another missed, wrong tags that survived, true tags that were removed, and
the seconds per image. Which tags are true is for the owner, or the owner's scoring model, to judge from the
export; nothing is scored here.

Nothing here touches Label Maker's review or any tag file: the results live in the test.
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from .client import ModelClient
from .dataset import Project
from .recipes import RecipeError, audit_recipe, get_recipe, tag_recipe
from .store import natural_key
from .tagger import split_tags, tag_rules
from . import multitag, tagcheck
from .tagcheck import same

SYSTEMS = {"classic": "Classic (tag file, then the tag check)", **multitag.SYSTEMS}


class TagSystemError(Exception):
    """A tagging-system test cannot be started. The message says why, in plain words."""


def saved_review(project: Project, image: dict[str, Any]) -> bool:
    """True when the image's tag file holds a reviewed list the owner saved from Label Maker, not the Classic
    tagger's own output. Classic would then be checking a list that was already cleaned up."""
    saved = ((image.get("tagcheck") or {}).get("saved") or {}).get("tags") or []
    return bool(saved) and [same(t) for t in saved] == [same(t) for t in split_tags(project.read_tags(image))]


def _arms(project: Project, body: dict[str, Any], thinking: bool) -> list[dict[str, Any]]:
    """The arms of a test: each is a tagging system with the prompt the model gets. `arms` lists them
    ([{"system", "recipe"}]); `systems` alone means each system once, with this dataset's prompt."""
    asked = body.get("arms") if isinstance(body.get("arms"), list) else [{"system": s} for s in SYSTEMS if s in (body.get("systems") or [])]
    ds = project.store.settings()
    arms: list[dict[str, Any]] = []
    for item in asked:
        system = str((item or {}).get("system") or "")
        if system not in SYSTEMS:
            raise TagSystemError("Hybrid A was retired. A tagging system is Classic or Hybrid B." if system == "hybrid-a"
                                 else "A tagging system is Classic or Hybrid B.")
        picked = str(item.get("recipe") or "")
        try:
            if system == "classic":
                recipe = get_recipe(picked) if picked else tag_recipe(ds)
                if recipe["step"] != "tags":
                    raise TagSystemError(f"\"{recipe['name']}\" is not a tag-check prompt, so Classic cannot use it.")
                part = tagcheck.recipe_part(recipe)
            else:
                recipe = audit_recipe(ds, system, picked)
                if picked and recipe["id"] != picked:
                    raise TagSystemError("That audit prompt is gone. Pick another one.")
                part = {key: recipe.get(key) or "" for key in ("id", "name", "system", "facts_line", "note_line")}
        except RecipeError as error:
            raise TagSystemError(str(error))
        arm_id = system if not any(a["system"] == system for a in arms) else f"{system}~{recipe['id']}"
        if any(a["id"] == arm_id or (a["system"] == system and a["recipe"]["id"] == recipe["id"]) for a in arms):
            raise TagSystemError(f"{SYSTEMS[system].split(' (')[0]} with \"{recipe['name']}\" is in the test twice.")
        arms.append({"id": arm_id, "system": system, "name": SYSTEMS[system].split(" (")[0], "about": SYSTEMS[system],
                     "thinking": thinking, "recipe": part})
    for arm in arms:          # the prompt goes into the name when a system is in the test more than once
        if sum(1 for a in arms if a["system"] == arm["system"]) > 1:
            arm["name"] = f"{arm['name']} · {arm['recipe']['name']}"
    if len(arms) < 2:
        raise TagSystemError("Pick at least two things to compare: two systems, or one system with two prompts.")
    if len(arms) > 6:
        raise TagSystemError("A test compares up to six at a time.")
    return arms


def plan(project: Project, body: dict[str, Any], app_settings: dict[str, Any]) -> dict[str, Any]:
    thinking = bool(app_settings.get("tag_thinking_check", True))
    arms = _arms(project, body, thinking)
    wanted = list(dict.fromkeys(a["system"] for a in arms))
    hints = body.get("hints", "with")
    if hints not in ("without", "with", "both"):
        raise TagSystemError("Hints must be without, with or both.")
    try:
        seeds = [int(s) for s in (body.get("seeds") or [1])]
    except (TypeError, ValueError):
        raise TagSystemError("Seeds are whole numbers, such as 1, 2.")
    if not seeds or len(seeds) > 5 or len(set(seeds)) != len(seeds):
        raise TagSystemError("Give one to five different seeds, such as 1, 2.")
    images = [i for i in project.store.images() if not (i.get("health") or {}).get("unreadable")]
    if body.get("images") == "pins":
        pinned = set(project.store.testset())
        images = [i for i in images if i["id"] in pinned]
    if not images:
        raise TagSystemError("No images to test on. Pin a few in Pantry (Images), or choose every image.")
    if "classic" in wanted and not any(split_tags(project.read_tags(i)) for i in images):
        raise TagSystemError("Classic reads each image's tag file, and none of these images has one. Tag them with "
                             "the tagger in Label Maker (Tags) first, or remove the Classic arm.")
    hybrid = [s for s in wanted if s != "classic"]
    if hybrid and not multitag.status()["installed"] and not all(multitag.recorded(i) for i in images):
        raise TagSystemError("The hybrid taggers need PyTorch, which is an extra install. Close the app, run "
                             "install-taggers.bat in the app folder (on Linux or a Mac: `uv sync --extra taggers`), and start it again.")
    images.sort(key=lambda image: natural_key(image["rel"]))
    try:
        limit = max(30, min(3600, int(body.get("limit") or tagcheck.LIMIT)))
    except (TypeError, ValueError):
        raise TagSystemError("The time limit is a number of seconds.")
    return {"kind": "tagging", "arms": arms, "hints": hints, "seeds": seeds, "limit": limit,
            "facts": tagcheck.known_facts(project), "held": tagcheck.held_tags(project),
            "never": tag_rules(project.store.settings())[1], "first": tagcheck.first_tags(project),
            "thresholds": multitag.config(app_settings) if hybrid else None,
            "classic_reviewed": [i["rel"] for i in images if saved_review(project, i)] if "classic" in wanted else [],
            "image_ids": [i["id"] for i in images], "images": "pins" if body.get("images") == "pins" else "all"}


async def run_one(client: ModelClient, model: str, config: dict[str, Any], arm: dict[str, Any], project: Project,
                  image: dict[str, Any], url: str, http_url: str | None, with_hints: bool, seed: int, app_settings: dict[str, Any],
                  settings: dict[str, Any], live: Callable[[str, str], Awaitable[None]], vocab: dict[str, set[str]]) -> dict[str, Any]:
    """One image through one tagging system. Returns the final list and how it came about."""
    hint = (image.get("note") or "") if with_hints else ""
    facts, first, held = config.get("facts") or "", config.get("first") or [], config.get("held") or []
    base = {"image_id": image["id"], "rel": image["rel"], "arm": arm["id"], "seed": seed, "hints": with_hints,
            "note": hint.strip(), "caption": "", "words": 0}
    if arm["system"] == "classic":
        tags = split_tags(project.read_tags(image))
        if not tags:
            return {**base, "final": [], "agreed": [], "removed": [], "added": [], "dropped": [], "audited": [], "unsure": [], "why": {}, "by": {},
                    "seconds": 0.0, "tagger_seconds": 0.0, "asked": False, "check": None,
                    "error": "This image has no tag file. Classic reads the tag file the tagger in Label Maker (Tags) wrote."}
        keys = {same(h) for h in held}
        holding = [t for t in tags if same(t) in keys]
        shown = tagcheck.for_model(tags, holding)
        sent = await tagcheck.ask(client, model, tagcheck.chat(url, shown, hint, http_url=http_url, recipe=arm.get("recipe"), facts=facts),
                                  arm["thinking"], settings=settings, on_text=lambda t: live("text", t),
                                  on_think=lambda t: live("thinking", t), limit=config["limit"], seed=seed)
        check = tagcheck.answer(shown, sent, config.get("never") or [])
        settled = check["settled"]
        record = {"original": tags, "held": holding, "check": check}
        return {**base, "final": tagcheck.in_order(tagcheck.model_tags(record), first),
                "agreed": [], "audited": shown, "removed": tagcheck.in_order(settled["remove"], first),
                "added": tagcheck.in_order(settled["add"], first), "dropped": [], "unsure": list(settled.get("unsure") or []),
                "why": {}, "by": {t: "the tag check" for t in settled["remove"] + settled["add"]},
                "seconds": check["seconds"], "tagger_seconds": 0.0, "asked": True, "error": check["error"],
                "problems": (["This tag file holds a reviewed list you saved in Label Maker (Tags), not the Classic tagger's own output, "
                              "so Classic started from a list that was already cleaned up."] if image["rel"] in (config.get("classic_reviewed") or []) else [])
                + list(settled.get("notes") or []) + ([f"Not placed by the model, so kept: {', '.join(settled['unplaced'])}."] if settled.get("unplaced") else []),
                "check": {k: check.get(k) for k in ("reply", "reasoning", "thought", "thinking", "request")}}
    if not multitag.recorded(image):
        return {**base, "final": [], "agreed": [], "removed": [], "added": [], "dropped": [], "audited": [], "unsure": [], "why": {}, "by": {},
                "seconds": 0.0, "tagger_seconds": 0.0, "asked": False, "check": None,
                "error": "A tagger could not read this image, so it has no scores to work from."}
    result = await multitag.audit_one(client, model, project, image, arm["system"], {**app_settings, "hybrid": {**(config.get("thresholds") or {}), "_v": 2}},
                                      url, http_url, hint, facts, arm["thinking"], live, seed=seed, limit=config["limit"], vocab=vocab,
                                      recipe=arm.get("recipe") or None)
    check, info = result["check"], result["check"]["hybrid"]
    settled = check["settled"]
    return {**base, "final": tagcheck.in_order(tagcheck.model_tags({"original": result["original"], "held": result["held"], "check": check}), first),
            "agreed": tagcheck.in_order(info["agreed"] + [m["tag"] for m in info["metadata"]], first),
            "audited": tagcheck.in_order(info["audited"], first), "removed": tagcheck.in_order(settled["remove"], first),
            "added": list(settled["add"]), "dropped": info["dropped"], "unsure": [], "why": info["why"], "by": info["by"],
            "votes": info["votes"], "conflicts": info["conflicts"], "route": info["route"], "competing": info["competing"],
            "filtered": info["filtered"], "metadata": info["metadata"],
            "seconds": check["seconds"], "tagger_seconds": round(sum(info["tagger_seconds"].values()), 2), "asked": result["asked"],
            "error": check["error"], "problems": list(settled.get("notes") or []),
            "check": {"reply": check.get("audit_reply") or "", "reasoning": check.get("reasoning") or "", "thought": check.get("thought"),
                      "thinking": check.get("thinking"), "request": check.get("request")}}


# -- reading a finished test -------------------------------------------------------------------------

def _only(cells: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """For each arm of one image: the tags in its final list that no other arm kept."""
    keys = {arm: {same(t) for t in cell["final"]} for arm, cell in cells.items()}
    if len(keys) < 2:        # nothing to compare with: every other system failed on this image
        return {arm: [] for arm in cells}
    out = {}
    for arm, cell in cells.items():
        others = set().union(*(k for a, k in keys.items() if a != arm))
        out[arm] = [t for t in cell["final"] if same(t) not in others]
    return out


def cell(result: dict[str, Any]) -> dict[str, Any]:
    return {k: result.get(k) for k in ("seed", "error", "seconds", "tagger_seconds", "final", "agreed", "audited", "removed", "added",
                                       "dropped", "unsure", "why", "by", "asked", "problems", "check", "conflicts")}


def detail(trial: dict[str, Any]) -> dict[str, Any]:
    config = trial["config"]
    arms = [{"id": arm["id"], "system": arm.get("system") or arm["id"], "name": arm["name"], "about": arm.get("about") or arm["name"],
             "thinking": arm["thinking"], "recipe": {k: (arm.get("recipe") or {}).get(k) or "" for k in ("id", "name")}} for arm in config["arms"]]
    modes = {"without": [False], "with": [True], "both": [False, True]}[config["hints"]]
    by_image: dict[int, dict[str, Any]] = {}
    for result in trial["results"]:
        block = by_image.setdefault(result["image_id"], {"image_id": result["image_id"], "rel": result["rel"], "note": "", "cells": {}, "only": {}})
        if result["note"]:
            block["note"] = result["note"]
        block["cells"].setdefault(f"{'with' if result['hints'] else 'without'}|{result['arm']}", []).append(cell(result))
    only_total: dict[tuple[bool, str], int] = {}
    for block in by_image.values():
        for with_hints in modes:
            mode = "with" if with_hints else "without"
            # Each seed is compared with the same seed in the other systems. A result that needs a look is left
            # out of the comparison, and gets no "only here" of its own.
            for seed in config["seeds"]:
                same_seed = {}
                for arm in arms:
                    mine = next((c for c in block["cells"].get(f"{mode}|{arm['id']}") or [] if c["seed"] == seed), None)
                    if mine is not None:
                        mine["only"], mine["compared"] = [], False
                        if not mine["error"]:
                            same_seed[arm["id"]] = mine
                for arm_id, tags in _only(same_seed).items():
                    same_seed[arm_id]["only"], same_seed[arm_id]["compared"] = tags, len(same_seed) > 1
                    only_total[(with_hints, arm_id)] = only_total.get((with_hints, arm_id), 0) + len(tags)
                    if seed == config["seeds"][0]:
                        block["only"][f"{mode}|{arm_id}"] = tags
    summary = []
    for with_hints in modes:
        for arm in arms:
            mine = [r for r in trial["results"] if r["arm"] == arm["id"] and r["hints"] == with_hints]
            good = [r for r in mine if not r["error"]] or mine
            n = max(1, len(good))
            summary.append({
                "arm": arm["id"], "system": arm["system"], "name": arm["name"], "hints": with_hints, "images": len(mine),
                "failed": sum(1 for r in mine if r["error"]),
                "tags": round(sum(len(r["final"]) for r in good) / n, 1),
                "agreed": round(sum(len(r["agreed"]) for r in good) / n, 1),
                "audited": round(sum(len(r["audited"]) for r in good) / n, 1),
                "removed": sum(len(r["removed"]) for r in mine), "added": sum(len(r["added"]) for r in mine),
                "dropped": sum(len(r["dropped"]) for r in mine), "only": only_total.get((with_hints, arm["id"]), 0),
                "seconds": round(sum(r["seconds"] for r in mine) / max(1, len(mine)), 1),
                "tagger_seconds": round(sum(r["tagger_seconds"] for r in mine) / max(1, len(mine)), 1),
                "thought": sum(1 for r in mine if (r.get("check") or {}).get("thought")),
                "asked": sum(1 for r in mine if r.get("asked")),
            })
    return {"kind": "tagging", "id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
            "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"], "arms": arms,
            "thinking_control": config.get("thinking_control"), "facts": config.get("facts") or "", "warnings": [],
            "hint_modes": ["with" if h else "without" for h in modes],
            "images": sorted(by_image.values(), key=lambda block: natural_key(block["rel"])),
            "summary": summary, "count": len(trial["results"]), "classic_reviewed": config.get("classic_reviewed") or [],
            "thresholds": config.get("thresholds")}


def _onlys(trial: dict[str, Any]) -> dict[tuple[str, bool, str, int], list[str]]:
    """Each result's "only here" tags, by file, hints, system and seed."""
    out = {}
    for block in detail(trial)["images"]:
        for key, cells in block["cells"].items():
            mode, arm = key.split("|", 1)
            for c in cells:
                out[(block["rel"], mode == "with", arm, c["seed"])] = c.get("only") or []
    return out


def export_json(trial: dict[str, Any]) -> dict[str, Any]:
    config = trial["config"]
    onlys = _onlys(trial)
    return {
        "test": trial["label"], "kind": "tagging systems", "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trial["created"])),
        "state": trial["state"], "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"],
        "note": "Each result is one image through one tagging system: \"final\" is the list that system hands to the owner's "
                "review. Classic is the image's tag file, then the tag check. The hybrid systems are three taggers, a vote, and "
                "the model's audit of the tags that were not agreed on: \"agreed\" never went to the model, \"audited\" did, "
                "\"removed\" is what the model (or a rule) took out with the reason in \"by\", \"added\" is picked from fixed menus, "
                "and \"dropped\" was left out by code as a weak lone tag. \"route\" is how code sorted each tag before the model saw anything (3/3 and 2/3+cn: agreed; "
                "1/3:tagger and 2/3 eva: sent to the model; hint: your hint mentions it, so the model decides; conflict:group; "
                "name ...: a character or series name; meta:kind; weak: dropped), \"votes\" is each tagger's score for the tag, "
                "\"filtered\" is what a rule took out before the vote, and \"check.reasoning\" is the model's thinking. "
                "\"only_here\" is the tags in this final list that no "
                "other system kept for the same image, hints and seed (empty when this result or all the others need a look). \"seconds\" is the model request; \"tagger_seconds\" is "
                "the three taggers together. The trigger word is never sent. Nothing was scored by the app.",
        "model_settings": config.get("model_settings"), "dataset_hint": config.get("facts") or "",
        "thresholds": config.get("thresholds"), "trigger_word_never_sent": config.get("held") or [],
        "classic_started_from_a_saved_review": config.get("classic_reviewed") or [],
        "arms": [{k: arm.get(k) for k in ("id", "name", "about", "thinking", "recipe")} for arm in config["arms"]],
        "results": [{**{k: r.get(k) for k in ("rel", "arm", "seed", "hints", "note", "final")},
                     "only_here": onlys.get((r["rel"], r["hints"], r["arm"], r["seed"]), []),
                     **{k: r.get(k) for k in ("agreed", "audited", "removed", "added", "dropped", "unsure", "by", "why", "route", "votes",
                                              "conflicts", "competing", "filtered", "problems", "seconds", "tagger_seconds", "asked", "error", "check")}} for r in trial["results"]],
    }


SHORT = {"pixai": "px", "canary": "ca", "convnext": "cn"}
THINKING_SHOWN = 2500        # characters of the model's thinking in the page export; the .json export has all of it


def _code(result: dict[str, Any], tag: str) -> str:
    """How code sorted a tag, and each tagger's score for it: [2/3+cn; px 0.41, cn 0.33]."""
    votes = (result.get("votes") or {}).get(tag) or {}
    scores = ", ".join(f"{SHORT[m]} {votes[m]:.2f}" for m in SHORT if m in votes)
    route = (result.get("route") or {}).get(tag) or ""
    return f"[{'; '.join(x for x in (route, scores) if x)}]" if route or scores else ""


def _join(tags: list[str] | None) -> str:
    return ", ".join(tags) if tags else "(none)"


def export_markdown(trial: dict[str, Any], settings_line: Callable[[dict[str, Any]], str]) -> str:
    config = trial["config"]
    d = detail(trial)
    arms = {arm["id"]: arm for arm in config["arms"]}
    lines = [f"# CandyCaption tagging-system test: {trial['label']}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M', time.localtime(trial['created']))}",
             f"- Model for the tag check and the audits: {config.get('model')}",
             f"- Seeds: {', '.join(str(s) for s in config['seeds'])}", f"- Hints: {config['hints']}",
             f"- Dataset hint: {config.get('facts') or '(none)'}",
             f"- Trigger word, never sent: {_join(config.get('held'))}", f"- State: {trial['state']}",
             *([f"- Model settings (Candy Shop): {settings_line(config['model_settings'])}"] if config.get("model_settings") else []),
             *([f"- Hybrid thresholds: {', '.join(f'{k} {v}' for k, v in config['thresholds'].items() if k != 'keep_meta')}; "
                f"metadata kept: {_join(config['thresholds'].get('keep_meta'))}"] if config.get("thresholds") else []),
             *([f"- Classic started from a reviewed list the owner had saved, not the tagger's own output, for: {_join(config['classic_reviewed'])}"]
               if config.get("classic_reviewed") else []),
             "- Each system's final list is what it would hand to the owner's review. Which tags are true is for the reader to judge; "
             "the app scored nothing. \"Only here\" lists the tags a system kept that no other system kept for the same image, hints and seed.", "",
             "## The systems", ""]
    for arm in config["arms"]:
        lines += [f"- **{arm['name']}**: {arm.get('about') or ''}; thinking {'on' if arm['thinking'] else 'off'}"
                  + (f"; prompt: {arm['recipe']['name']}" if arm.get("recipe") else "")]
    lines += ["", "Each tag from a hybrid system is followed by how code sorted it and each tagger's score, such as "
              "`[2/3+cn; px 0.41, cn 0.33]` (px PixAI, ca Canary, cn ConvNeXtV2). 3/3, 2/3+cn and \"3/3 lean\": the taggers agreed. "
              "1/3:tagger and \"2/3 eva\" (PixAI and Canary only): sent to the model. hint: the owner's hint mentions the tag, so it "
              "was sent to the model whatever the vote. conflict:group: tags that cannot all be true. name: a character or series "
              "name (\"name 2/3\" and \"sure\" are kept by code, the others go to the model). meta:kind: artist, medium or rating from PixAI."]
    prompts = {arm["recipe"]["name"]: arm["recipe"].get("system") or "" for arm in config["arms"] if arm.get("recipe")}
    for name, text in prompts.items():
        lines += ["", f"<details><summary>Prompt: {name}</summary>", "", "```text", text, "```", "", "</details>"]
    lines += ["", "## Totals", "", "| System | Hints | Images | Need a look | Tags per image | Agreed, not sent | Audited | Removed | Added | Dropped as weak | Only here | Model seconds | Tagger seconds |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in d["summary"]:
        lines += [f"| {s['name']} | {'with' if s['hints'] else 'without'} | {s['images']} | {s['failed']} | {s['tags']} | {s['agreed']} | {s['audited']} | "
                  f"{s['removed']} | {s['added']} | {s['dropped']} | {s['only']} | {s['seconds']} | {s['tagger_seconds']} |"]
    lines += ["", "## The images", ""]
    blocks: dict[str, list[dict[str, Any]]] = {}
    for result in trial["results"]:
        blocks.setdefault(result["rel"], []).append(result)
    onlys = _onlys(trial)
    for rel in sorted(blocks, key=natural_key):
        mine = blocks[rel]
        lines += [f"### {rel}", "", f"- Hint: {next((r['note'] for r in mine if r['note']), '') or '(none)'}", ""]
        for r in mine:
            arm = arms.get(r["arm"], {"name": r["arm"]})
            mode = "with" if r["hints"] else "without"
            lines += [f"**{arm['name']}**, {mode} hint, seed {r['seed']} (model {r['seconds']} s, taggers {r['tagger_seconds']} s)", ""]
            if r["error"]:
                lines += [f"- Needs a look: {r['error']}"]
            lines += [f"- Final list ({len(r['final'])}): {_join(r['final'])}"]
            lines += [f"- Only here: {_join(onlys.get((rel, r['hints'], r['arm'], r['seed'])))}"]
            if arm.get("system", r["arm"]) != "classic":
                scored = lambda tags: ", ".join(f"{t} {_code(r, t)}" for t in tags) or "(none)"      # noqa: E731
                lines += [f"- Kept by code, not sent to the model ({len(r['agreed'])}): {scored(r['agreed'])}",
                          f"- Sent to the model ({len(r['audited'])}): {scored(r['audited'])}"]
                for name, members in (r.get("competing") or {}).items():
                    lines += [f"- Cannot all be true ({name}): {_join(members)}"]
            lines += ["- Removed: " + (", ".join(f"{t} ({r['by'].get(t, 'removed')})" for t in r["removed"]) or "(none)"),
                      "- Added: " + (", ".join(f"{t} ({r['by'].get(t, 'added')})" for t in r["added"]) or "(none)")]
            if r["dropped"]:
                lines += ["- Dropped by code as weak: " + ", ".join(f"{x['tag']} ({x['why']})" for x in r["dropped"])]
            if r.get("filtered"):
                lines += ["- Taken out by a rule before the vote: " + ", ".join(
                    f"{x['tag']} ({x['why']}; {', '.join(f'{SHORT[m]} {s:.2f}' for m, s in x['votes'].items())})" for x in r["filtered"])]
            if r.get("unsure"):
                lines += [f"- Unsure, kept: {_join(r['unsure'])}"]
            lines += [f"- What the app did with the reply: {p}" for p in r.get("problems") or []]
            if r.get("check") and r["check"].get("reply"):
                lines += ["- The model's reply:", "", "```text", r["check"]["reply"], "```"]
            thought = ((r.get("check") or {}).get("reasoning") or "").strip()
            if thought:
                cut = len(thought) > THINKING_SHOWN
                lines += ["", f"<details><summary>The model's thinking{' (the last part; all of it is in the .json export)' if cut else ''}</summary>", "",
                          "```text", ("… " + thought[-THINKING_SHOWN:]) if cut else thought, "```", "", "</details>"]
            lines += [""]
    return "\n".join(lines).rstrip() + "\n"
