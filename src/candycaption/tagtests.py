"""Tag-check tests in Taste Test (Test bench), build piece 7.

A tag-check test runs the tag check (step 2) and your tag notes (step 3) as arms, side by side, over the same
images, tags, hints and seeds. Each arm is a tag-check recipe with its own thinking for the check and for the
notes, so the thinking test is two arms of one recipe: both on, and both off (design doc 4, section 9).

Your tag notes are saved with the test and replayed in every arm, so each arm gets the very same corrections.
Each arm's notes continue that arm's own chat: the image, its tags, that arm's first reply, then your notes,
as in Label Maker (Tags). The notes come from the boxes in Label Maker as they are when the test starts, or
from an earlier tag-check test, so a later test can replay the same notes again.

Code compares the list before and after each reply. Nothing is scored, and nothing here touches the tag review
in Label Maker or any tag file: the results live in the test.
"""

from __future__ import annotations

import copy
import time
from typing import Any, Awaitable, Callable

import asyncio

from .client import ModelClient, redact
from .config import model_settings
from .imaging import prepare_data_url
from .recipes import sampling_for
from .dataset import Project
from .recipes import RecipeError, get_recipe
from .store import natural_key
from .tagger import split_tags, tag_rules
from . import tagcheck
from .tagcheck import same


class TagTestError(Exception):
    """A tag-check test cannot be started. The message says why, in plain words."""


def arm_name(recipe_name: str, check: bool, notes: bool) -> str:
    if check == notes:
        return f"{recipe_name}, thinking {'on' if check else 'off'}"
    return f"{recipe_name}, thinking {'on' if check else 'off'} for the check, {'on' if notes else 'off'} for the notes"


def plan(project: Project, body: dict[str, Any], earlier: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check what was asked for and turn it into the test's fixed configuration. `earlier` is the tag-check test
    whose saved notes are replayed, when the notes come from one."""
    arms = []
    for n, wanted in enumerate(body.get("tag_arms") or [], start=1):
        try:
            recipe = get_recipe(str(wanted.get("recipe") or ""))
        except RecipeError:
            raise TagTestError("One of the chosen tag-check prompts is gone. Pick the prompts again.")
        if recipe.get("step") != "tags":
            raise TagTestError(f"\"{recipe['name']}\" is a caption recipe. A tag-check test compares tag-check prompts.")
        thinking = {"check": bool(wanted.get("check", True)), "notes": bool(wanted.get("notes", True))}
        arms.append({**copy.deepcopy(tagcheck.recipe_part(recipe)), "id": f"arm{n}", "recipe_id": recipe["id"],
                     "recipe_name": recipe["name"], "name": arm_name(recipe["name"], thinking["check"], thinking["notes"]),
                     "thinking": thinking, "step": "tags"})
    if not arms:
        raise TagTestError("Add at least one arm: a tag-check prompt and its thinking.")
    seen = set()
    for arm in arms:
        key = (arm["recipe_id"], arm["thinking"]["check"], arm["thinking"]["notes"])
        if key in seen:
            raise TagTestError(f"Two arms are the same: {arm['name']}.")
        seen.add(key)
    hints = body.get("hints", "with")
    if hints not in ("without", "with", "both"):
        raise TagTestError("Hints must be without, with or both.")
    try:
        seeds = [int(s) for s in (body.get("seeds") or [1])]
    except (TypeError, ValueError):
        raise TagTestError("Seeds are whole numbers, such as 1, 2.")
    if not seeds or len(seeds) > 5 or len(set(seeds)) != len(seeds):
        raise TagTestError("Give one to five different seeds, such as 1, 2.")
    usable = [i for i in project.store.images()
              if not (i.get("health") or {}).get("unreadable") and split_tags(project.read_tags(i))]
    if body.get("images") == "pins":
        pinned = set(project.store.testset())
        images = [i for i in usable if i["id"] in pinned]
        if not images:
            raise TagTestError("None of the pinned images has a tag file. Pin a few tagged images, or choose every image.")
    else:
        images = usable
        if not images:
            raise TagTestError("No image in this folder has a tag file yet. Tag them in Label Maker (Tags) first.")
    images.sort(key=lambda image: natural_key(image["rel"]))
    try:
        limit = max(30, min(3600, int(body.get("limit") or tagcheck.LIMIT)))
    except (TypeError, ValueError):
        raise TagTestError("The time limit is a number of seconds.")
    # The tag notes replayed in every arm: the boxes in Label Maker now, an earlier test's, or none.
    notes_from = body.get("notes", "now")
    if notes_from == "now":
        notes = {str(i["id"]): (i.get("tagcheck") or {}).get("notes", "").strip() for i in images}
        source = "the tag notes in Label Maker (Tags)"
    elif notes_from == "none":
        notes, source = {}, "none"
    elif earlier is not None:
        old = earlier["config"].get("notes") or {}
        notes = {str(i["id"]): (old.get(str(i["id"])) or "").strip() for i in images}
        source = f"the notes saved with the test \"{earlier['label']}\""
    else:
        raise TagTestError("The test whose notes were chosen is gone. Pick the notes again.")
    notes = {key: text for key, text in notes.items() if text}
    return {"kind": "tags", "arms": arms, "hints": hints, "seeds": seeds, "limit": limit,
            "facts": tagcheck.known_facts(project), "held": tagcheck.held_tags(project),
            "never": tag_rules(project.store.settings())[1], "first": tagcheck.first_tags(project),
            "notes": notes, "notes_from": source,
            "image_ids": [image["id"] for image in images], "images": "pins" if body.get("images") == "pins" else "all"}


def _lists(original: list[str], holding: list[str], check: dict[str, Any], notes_round: dict[str, Any] | None,
           first: list[str]) -> tuple[list[str], list[str] | None]:
    """The tag list after the check, and after the notes (None when no notes were sent), in reading order."""
    after_check = tagcheck.model_tags({"original": original, "held": holding, "check": check})
    after_notes = None
    if notes_round is not None:
        after_notes = tagcheck.model_tags({"original": original, "held": holding, "check": check, "notes_round": notes_round}) \
            if tagcheck.round_ok(notes_round) else None
    return tagcheck.in_order(after_check, first), (tagcheck.in_order(after_notes, first) if after_notes is not None else None)


def changes(before: list[str], after: list[str], first: list[str] = ()) -> dict[str, list[str]]:
    """What one reply changed: the tags it added and the tags it took out."""
    was, now = {same(t) for t in before}, {same(t) for t in after}
    return {"added": tagcheck.in_order([t for t in after if same(t) not in was], first),
            "removed": tagcheck.in_order([t for t in before if same(t) not in now], first)}


async def run_one(client: ModelClient, model: str, config: dict[str, Any], arm: dict[str, Any], project: Project,
                  image: dict[str, Any], url: str, http_url: str | None, with_hints: bool, seed: int, settings: dict[str, Any],
                  live: Callable[[str, str], Awaitable[None]]) -> dict[str, Any]:
    """One image in one arm: the check, then the saved notes (when there are any and the check worked)."""
    tags = split_tags(project.read_tags(image))
    held = {same(h) for h in config.get("held") or []}
    holding = [t for t in tags if same(t) in held]
    shown = tagcheck.for_model(tags, holding)
    hint = (image.get("note") or "") if with_hints else ""
    facts, never, first = config.get("facts") or "", config.get("never") or [], config.get("first") or []

    async def on_text(text: str) -> None:
        await live("text", text)

    async def on_think(text: str) -> None:
        await live("thinking", text)

    sent = await tagcheck.ask(client, model, tagcheck.chat(url, shown, hint, http_url=http_url, recipe=arm, facts=facts),
                              arm["thinking"]["check"], settings=settings, on_text=on_text, on_think=on_think,
                              limit=config["limit"], seed=seed)
    check = tagcheck.answer(shown, sent, never)
    notes = (config.get("notes") or {}).get(str(image["id"]), "")
    notes_round, why_not = None, ""
    if notes and tagcheck.round_ok(check):
        await live("text", "")
        await live("thinking", "")
        sent = await tagcheck.ask(client, model, tagcheck.chat(url, shown, hint, check.get("reply") or "", notes, http_url=http_url,
                                                               recipe=arm, facts=facts),
                                  arm["thinking"]["notes"], settings=settings, on_text=on_text, on_think=on_think,
                                  limit=config["limit"], seed=seed)
        notes_round = tagcheck.answer(shown, {**sent, "notes": notes}, never)
    elif notes:
        why_not = "The tag notes were not sent, because the check needs a look."
    after_check, after_notes = _lists(tags, holding, check, notes_round, first)
    error = check.get("error") or (notes_round or {}).get("error") or ""
    return {"image_id": image["id"], "rel": image["rel"], "arm": arm["id"], "seed": seed, "hints": with_hints,
            "original": tags, "held": holding, "shown": shown, "note": hint.strip(), "facts": facts, "notes": notes,
            "check": check, "notes_round": notes_round, "notes_skipped": why_not,
            "after_check": after_check, "after_notes": after_notes,
            "by_check": changes(tags, after_check, first),
            "by_notes": changes(after_check, after_notes, first) if after_notes is not None else None,
            "error": error, "seconds": round(check["seconds"] + (notes_round or {}).get("seconds", 0.0), 2),
            "caption": "", "words": 0}


async def preview(project: Project, app_settings: dict[str, Any], image: dict[str, Any], recipe: dict[str, Any],
                  with_hints: bool, thinking: bool, seed: int = 1) -> dict[str, Any]:
    """The exact tag-check request for one image, with the image itself shown as a marker."""
    client = ModelClient(app_settings)
    try:
        tags = split_tags(project.read_tags(image))
        shown = tagcheck.for_model(tags, tagcheck.held_tags(project))
        hint = (image.get("note") or "") if with_hints else ""
        settings = model_settings(app_settings)
        url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]),
                                      project.store.settings().get("background", "#ffffff"))
        facts = tagcheck.known_facts(project)
        part = tagcheck.recipe_part(recipe)
        _, body = client.build(app_settings.get("model") or "", tagcheck.chat(url, shown, hint, recipe=part, facts=facts),
                               sampling=sampling_for(settings, thinking, seed), max_tokens=int(settings["max_tokens"]), stream=True, think=True)
        return {"endpoint": "/v1/chat/completions", "body": redact(body),
                "message": tagcheck.user_message(shown, hint, part, facts), "thinking_control": client.caps.get("thinking_control")}
    finally:
        await client.close()


# -- reading a finished test -----------------------------------------------

def _round(one: dict[str, Any] | None) -> dict[str, Any] | None:
    if not one:
        return None
    settled = one.get("settled") or {}
    return {"reply": one.get("reply") or "", "thinking": one.get("reasoning") or "", "thought": bool(one.get("thought")),
            "seconds": one.get("seconds", 0), "error": one.get("error") or "", "request": one.get("request"),
            "unsure": list(settled.get("unsure") or []), "unplaced": list(settled.get("unplaced") or []),
            "problems": list(settled.get("notes") or [])}


def cell(result: dict[str, Any]) -> dict[str, Any]:
    """One image in one arm, as the page shows it."""
    return {"seed": result["seed"], "error": result["error"], "seconds": result["seconds"],
            "after_check": result["after_check"], "after_notes": result["after_notes"],
            "by_check": result["by_check"], "by_notes": result["by_notes"], "notes": result["notes"],
            "notes_skipped": result.get("notes_skipped") or "",
            "check": _round(result["check"]), "notes_round": _round(result["notes_round"])}


def detail(trial: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    config = trial["config"]
    arms = [{"id": arm["id"], "name": arm["name"], "thinking": arm["thinking"]} for arm in config["arms"]]
    modes = {"without": [False], "with": [True], "both": [False, True]}[config["hints"]]
    by_image: dict[int, dict[str, Any]] = {}
    for result in trial["results"]:
        block = by_image.setdefault(result["image_id"], {"image_id": result["image_id"], "rel": result["rel"],
                                                          "tags": result["original"], "held": result.get("held") or [],
                                                          "note": "", "notes": result.get("notes") or "", "cells": {}})
        if result["note"]:
            block["note"] = result["note"]
        key = f"{'with' if result['hints'] else 'without'}|{result['arm']}"
        block["cells"].setdefault(key, []).append(cell(result))
    # Two seeds, the same list after every reply: either the seed did not reach the model, or the answer is very settled.
    same_text = 0
    for block in by_image.values():
        for cells in block["cells"].values():
            ends = [(tuple(c["after_check"]), tuple(c["after_notes"] or ())) for c in cells if not c["error"]]
            if len(ends) > 1 and len(set(ends)) == 1:
                for c in cells:
                    c["same_text"] = True
                same_text += 1
    summary = []
    for with_hints in modes:
        for arm in arms:
            mine = [r for r in trial["results"] if r["arm"] == arm["id"] and r["hints"] == with_hints]
            noted = [r for r in mine if r.get("notes")]
            sent = [r for r in noted if r.get("notes_round")]
            summary.append({
                "arm": arm["id"], "name": arm["name"], "hints": with_hints, "images": len(mine),
                "failed": sum(1 for r in mine if r["error"]),
                "removed": sum(len(r["by_check"]["removed"]) for r in mine),
                "added": sum(len(r["by_check"]["added"]) for r in mine),
                "unsure": sum(len((r["check"].get("settled") or {}).get("unsure") or []) for r in mine),
                "unplaced": sum(len((r["check"].get("settled") or {}).get("unplaced") or []) for r in mine),
                "notes": len(noted), "notes_sent": len(sent),
                "notes_did_nothing": sum(1 for r in sent if r["by_notes"] is not None and not r["by_notes"]["added"] and not r["by_notes"]["removed"]),
                "seconds": round(sum(r["seconds"] for r in mine) / len(mine), 1) if mine else 0,
                "thought_check": sum(1 for r in mine if r["check"].get("thought")),
                "thought_notes": sum(1 for r in sent if r["notes_round"].get("thought")),
            })
    return {"kind": "tags", "id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
            "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"], "arms": arms,
            "thinking_control": config.get("thinking_control"), "notes_from": config.get("notes_from") or "",
            "facts": config.get("facts") or "", "warnings": warnings,
            "hint_modes": ["with" if h else "without" for h in modes],
            "images": sorted(by_image.values(), key=lambda block: natural_key(block["rel"])),
            "summary": summary, "same_text": same_text, "count": len(trial["results"])}


def export_json(trial: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    config = trial["config"]
    return {
        "test": trial["label"], "kind": "tag check", "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trial["created"])),
        "state": trial["state"], "model": config.get("model"), "hints": config["hints"], "seeds": config["seeds"],
        "note": "Each result is one image in one arm: the tag check (the four lines), then the owner's tag notes when the "
                "image has any, continuing that arm's own chat. The same notes went to every arm. \"after_check\" and "
                "\"after_notes\" are the lists as code settled them; \"by_notes\" is what the notes reply changed. "
                "The trigger word is never sent (\"held\"). Nothing was scored by the app.",
        "settings_not_sent_to_this_server": config.get("not_sent") or [],
        "model_settings": config.get("model_settings"), "dataset_hint": config.get("facts") or "",
        "notes_from": config.get("notes_from") or "", "one_change_warnings": warnings,
        "arms": [{k: arm.get(k) for k in ("id", "name", "recipe_name", "system", "request", "tags_line", "facts_line", "note_line", "thinking")}
                 for arm in config["arms"]],
        "results": [{"rel": r["rel"], "arm": r["arm"], "seed": r["seed"], "hints": r["hints"], "tags": r["original"],
                     "held": r.get("held") or [], "tags_sent": r["shown"], "hint": r["note"], "notes": r["notes"],
                     "check": {k: r["check"].get(k) for k in ("reply", "reasoning", "thought", "seconds", "error", "fields", "settled", "request")},
                     "notes_round": ({k: r["notes_round"].get(k) for k in ("reply", "reasoning", "thought", "seconds", "error", "fields", "settled", "request")}
                                     if r["notes_round"] else None),
                     "notes_skipped": r.get("notes_skipped") or "",
                     "after_check": r["after_check"], "by_check": r["by_check"],
                     "after_notes": r["after_notes"], "by_notes": r["by_notes"], "error": r["error"]}
                    for r in trial["results"]],
    }


def _join(tags: list[str] | None) -> str:
    return ", ".join(tags) if tags else "(none)"


def export_markdown(trial: dict[str, Any], warnings: list[str], settings_line: Callable[[dict[str, Any]], str]) -> str:
    config = trial["config"]
    arms = {arm["id"]: arm for arm in config["arms"]}
    lines = [f"# CandyCaption tag-check test: {trial['label']}", "",
             f"- Date: {time.strftime('%Y-%m-%d %H:%M', time.localtime(trial['created']))}",
             f"- Model: {config.get('model')}",
             f"- Seeds: {', '.join(str(s) for s in config['seeds'])}",
             f"- Hints: {config['hints']}",
             f"- Dataset hint: {config.get('facts') or '(none)'}",
             f"- Tag notes replayed in every arm: {config.get('notes_from') or 'none'}",
             f"- Trigger word, never sent: {_join(config.get('held'))}",
             f"- State: {trial['state']}",
             *([f"- Not sent to this model server, so the server's own value applied: "
                f"{', '.join(k.replace('_', ' ') for k in config['not_sent'])}"] if config.get("not_sent") else []),
             *([f"- Model settings (Candy Shop): {settings_line(config['model_settings'])}"] if config.get("model_settings") else []),
             *[f"- Warning: {w}" for w in warnings],
             "- Each image in each arm is the tag check, then the owner's tag notes (the same notes in every arm), continuing that "
             "arm's own chat. Code settles each reply; a tag the model did not place is kept. Nothing here was scored by the app.", "",
             "## The arms", ""]
    for arm in config["arms"]:
        lines += [f"### {arm['name']}", "",
                  f"- Prompt: {arm['recipe_name']}",
                  f"- Thinking: {'on' if arm['thinking']['check'] else 'off'} for the check, {'on' if arm['thinking']['notes'] else 'off'} for the notes",
                  f"- Request: {arm.get('request') or '(none)'}",
                  f"- Tags line: {arm.get('tags_line') or '(none)'}",
                  f"- Dataset hint line: {arm.get('facts_line') or '(the dataset hint is not sent)'}",
                  f"- Hint line: {arm.get('note_line') or '(hints are not sent)'}", "",
                  "System prompt:", "", "```text", arm.get("system") or "(none)", "```", ""]
    lines += ["## The images", ""]
    blocks: dict[str, list[dict[str, Any]]] = {}
    for result in trial["results"]:
        blocks.setdefault(result["rel"], []).append(result)
    for rel in sorted(blocks, key=natural_key):
        mine = blocks[rel]
        note = next((r["note"] for r in mine if r["note"]), "")
        lines += [f"### {rel}", "", f"- Tags sent: {_join(mine[0]['shown'])}", f"- Hint: {note or '(none)'}",
                  f"- Tag notes: {mine[0]['notes'] or '(none)'}", ""]
        for r in mine:
            arm = arms.get(r["arm"], {"name": r["arm"]})
            check = r["check"]
            lines += [f"**{arm['name']}**, {'with' if r['hints'] else 'without'} hint, seed {r['seed']} "
                      f"({r['seconds']} s; thinking {'seen' if check.get('thought') else 'not seen'} in the check)", ""]
            if check.get("error"):
                lines += [f"- The check needs a look: {check['error']}"]
            lines += ["- Check reply:", "", "```text", check.get("reply") or "(none)", "```",
                      f"- Removed by the check: {_join(r['by_check']['removed'])}",
                      f"- Added by the check: {_join(r['by_check']['added'])}",
                      f"- Unsure, kept: {_join((check.get('settled') or {}).get('unsure'))}",
                      f"- Not placed, kept: {_join((check.get('settled') or {}).get('unplaced'))}",
                      f"- List after the check: {_join(r['after_check'])}",
                      *[f"- What the app did with the reply: {n}" for n in (check.get("settled") or {}).get("notes") or []]]
            if r["notes_round"]:
                n = r["notes_round"]
                lines += [f"- Notes reply ({n.get('seconds', 0)} s; thinking {'seen' if n.get('thought') else 'not seen'}):", "",
                          "```text", n.get("reply") or "(none)", "```"]
                if n.get("error"):
                    lines += [f"- The notes reply needs a look: {n['error']}"]
                lines += [f"- What the app did with the reply: {x}" for x in (n.get("settled") or {}).get("notes") or []]
                if r["by_notes"] is not None:
                    lines += [f"- Added by the notes: {_join(r['by_notes']['added'])}",
                              f"- Removed by the notes: {_join(r['by_notes']['removed'])}",
                              f"- List after the notes: {_join(r['after_notes'])}"]
            elif r.get("notes_skipped"):
                lines += [f"- {r['notes_skipped']}"]
            lines += [""]
    return "\n".join(lines).rstrip() + "\n"
