"""Label Maker (Tags), steps 2 and 3 of the new design: the model's tag check, then your tag notes.

Step 2, the tag check. One request per image with Prompt C (design doc 4, section 10.1): the model sees the
image, its tag list and its hint, and answers with four lines, KEEP, REMOVE, ADD and UNSURE.

Step 3, your review. After the check, each image has a tag notes box under its hint. You write notes for as
many images as need them, then one button sends them all. Each image's notes continue that image's own
tag-check chat (the image, its tags, the model's first reply, then your notes), and the model answers with the
four lines again. Changing an image's notes and sending again redoes that one correction from the first reply,
so the box always holds every change you want (owner, 6 December).

Code then settles each reply: every original tag must land somewhere, and a tag the model did not place, or
both kept and removed, stays (nothing true is deleted on one model's say-so). What you undo or add by hand is
applied last. Nothing here writes a tag file: the reviewed list is kept in the app until the export.

The trigger word is never sent. It is a made-up word the model cannot check, and the model kept removing it
(owner, 6 December), so it is held back from every request and always stays in the reviewed list. You can still
take it out by hand.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import json
import re
import time
from typing import Any, Awaitable, Callable

from .capstep import Stuck, looping
from .client import ModelClient, ModelServerError, image_part, redact, text_part
from .config import model_settings, requests_at_once
from .recipes import _prompt, sampling_for, tag_recipe, user_text
from .dataset import Project
from .imaging import prepare_data_url
from .store import natural_key
from .tagger import split_tags, tag_rules

logger = logging.getLogger(__name__)

# Prompt C, exactly as in design doc 4, section 10.1. It is the built-in tag-check recipe in Recipe Box (Prompts),
# where it can be edited or copied; Label Maker (Tags) picks which tag-check recipe a dataset uses.
PROMPT_C = _prompt("tag_check_c.txt")

FIELDS = ("KEEP", "REMOVE", "ADD", "UNSURE")
# The model settings (temperature and the rest) come from Candy Shop (Connect), as for the caption step.
LIMIT = 600                  # seconds one request may take before the loop guard stops it
_CHECK_EVERY = 120
TEXT_TAIL = 2000


class TagWorkError(Exception):
    """The tag check or the tag notes cannot be started. The message says why, in plain words."""


def same(tag: str) -> str:
    """How tags are compared: "Red_Hair" and "red hair" are the same tag."""
    return " ".join(tag.lower().replace("_", " ").split())


def typed_tags(text: str) -> list[str]:
    """Tags as the owner typed them, one or many: split at commas and line ends, each tidied the way the app writes
    tags. "hairbun, long_hair" is two tags, "hairbun" and "long hair". An underscore becomes a space, except in a
    face made of signs such as "^_^" or ">_<"."""
    out, seen = [], set()
    for part in str(text or "").replace("\n", ",").split(","):
        tag = " ".join(part.split())
        if sum(ch.isalnum() for ch in tag) >= 2 and len(tag) > 3:
            tag = " ".join(tag.replace("_", " ").split())
        if tag and same(tag) not in seen:
            seen.add(same(tag))
            out.append(tag)
    return out


def in_order(tags: list[str], first: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Tags in reading order: the dataset's first tags (the trigger word and the "always first" list) in their
    own order, then every other tag from A to Z."""
    lead = {same(f): n for n, f in enumerate(first)}
    return sorted(tags, key=lambda tag: (0, lead[same(tag)], "") if same(tag) in lead else (1, 0, same(tag)))


def first_tags(project: Project) -> list[str]:
    """The tags this dataset always puts first, so they lead every list on screen too."""
    return tag_rules(project.store.settings())[0]


def known_facts(project: Project) -> str:
    """The dataset's known facts, as one line. Sent with every tag check and every caption."""
    return tidy_hint(project.store.settings().get("known_facts") or "")


def caption_name(project: Project) -> str:
    """The name captions are to use for the character: the trigger word, when the owner switched that on. Else ""."""
    ds = project.store.settings()
    return (ds.get("trigger") or "").strip() if ds.get("caption_name") else ""


def no_answer(record: dict[str, Any]) -> bool:
    """Whether the model failed to answer on this image's tag review: the check or audit could not be read, or one
    of the audit's votes was lost (most often it used all its thinking room and never answered). These are the
    images the "No answer" choice runs again (owner, 15 December)."""
    check = record.get("check") or {}
    if not check:
        return False
    return (bool(check.get("error")) or not (check.get("settled") or {}).get("whole", False)
            or any(v.get("error") for v in check.get("votes") or []))


def style_names(project: Project) -> list[str]:
    """The tags on the dataset's Styles list, without their meanings: the tags a caption is told are style tags."""
    out = []
    for line in str(project.store.settings().get("style_tags") or "").splitlines():
        tags = typed_tags(line.strip().lstrip("-*• ").partition(":")[0])
        if len(tags) == 1 and same(tags[0]) not in {same(t) for t in out}:
            out.append(tags[0])
    return out


def held_tags(project: Project) -> list[str]:
    """The tags the model is never shown: the dataset's trigger word (or words)."""
    return split_tags(project.store.settings().get("trigger") or "")


def for_model(tags: list[str], held: list[str] | tuple[str, ...] = ()) -> list[str]:
    """The tags as the model is sent them: the held tags taken out."""
    keys = {same(t) for t in held}
    return [t for t in tags if same(t) not in keys]


def _held(record: dict[str, Any], held: list[str] | tuple[str, ...] = ()) -> set[str]:
    """What is held back for this record: what was held when it was checked, and the trigger word now."""
    return {same(t) for t in list(record.get("held") or []) + list(held)}


def _join(tags: list[str]) -> str:
    return ", ".join(tags)


def tidy_hint(note: str) -> str:
    return " ".join((note or "").split())


# -- what the model is sent ----------------------------------------------------

def recipe_part(recipe: dict[str, Any] | None) -> dict[str, Any]:
    """The parts of a tag-check recipe a check keeps with it, so its tag notes continue the same chat."""
    recipe = recipe or {"id": "prompt-c", "name": "Prompt C (tag check)", "system": PROMPT_C, "request": "",
                        "tags_line": "Tags: {tags}", "facts_line": "", "note_line": "Note from the owner: {note}"}
    return {key: recipe.get(key) or "" for key in ("id", "name", "system", "request", "tags_line", "facts_line", "note_line")}


def user_message(tags: list[str], hint: str, recipe: dict[str, Any] | None = None, facts: str = "") -> str:
    """The message sent with the image: the tags, then the dataset's known facts and the hint, when there are any."""
    return user_text(recipe_part(recipe), _join(tags), tidy_hint(hint), facts)


def chat(image_url: str, tags: list[str], hint: str, reply: str | None = None, notes: str | None = None,
         http_url: str | None = None, recipe: dict[str, Any] | None = None, facts: str = "") -> list[dict[str, Any]]:
    """The tag-check chat for one image. With `notes`, it goes on after the model's first reply."""
    part = recipe_part(recipe)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": part["system"]},
        {"role": "user", "content": [image_part(image_url, http_url), text_part(user_message(tags, hint, part, facts))]},
    ]
    if notes is not None:
        messages += [{"role": "assistant", "content": reply or ""}, {"role": "user", "content": notes.strip()}]
    return messages


# -- reading the reply -----------------------------------------------------------

# A line that starts one of the four fields. Models dress the label up in many ways: bold, a bullet, a number
# ("1. KEEP:"), a heading ("### KEEP"), or the label alone with the tags on the next line.
_LINE = re.compile(r"^[\s>*_#-]*(?:\d+[.)]\s*)?[\s*_#]*(KEEP|REMOVE|ADD|UNSURE)[\s*_]*(?::[\s*_]*(.*)|[\s*_#]*)$", re.I)


def _tags(value: str) -> list[str]:
    value = value.strip().strip("*_").strip()
    if value.lower().strip(" .") in ("", "none", "n/a", "-"):
        return []
    return [t.strip().strip("*_`\"'").strip() for t in value.split(",") if t.strip().strip("*_`\"'").strip()]


def parse(reply: str) -> tuple[dict[str, list[str]] | None, str]:
    """The four fields from a reply, or (None, why) when it is not the four lines."""
    found: dict[str, list[str]] = {}
    waiting = ""                            # a label that had nothing after it: its tags may be on the next line
    for line in (reply or "").splitlines():
        match = _LINE.match(line)
        if not match:
            if waiting and line.strip() and not line.strip().startswith("```"):
                found[waiting] = _tags(line.strip().lstrip("-*> ").strip())
                waiting = ""
            continue
        name = match.group(1).upper()
        waiting = ""
        if name in found:
            continue                        # only the first of each counts
        found[name] = _tags(match.group(2) or "")
        if not (match.group(2) or "").strip():
            waiting = name
    if not found:
        # The same four fields written as JSON are still an answer.
        start, end = (reply or "").find("{"), (reply or "").rfind("}")
        if 0 <= start < end:
            try:
                data = json.loads(reply[start:end + 1])
            except ValueError:
                data = None
            if isinstance(data, dict):
                for key, value in data.items():
                    if str(key).upper() in FIELDS and isinstance(value, (list, str)):
                        found[str(key).upper()] = _tags(", ".join(str(v) for v in value) if isinstance(value, list) else value)
    missing = [name for name in FIELDS if name not in found]
    if missing:
        began = " ".join((reply or "").split())[:160]
        return None, (f"The reply was not the four lines: {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} missing."
                      + (f" The reply began: \"{began}{'…' if len(' '.join((reply or '').split())) > 160 else ''}\"" if began else " The reply was empty."))
    return found, ""


def settle(original: list[str], fields: dict[str, list[str]] | None, never: list[str] | None = None) -> dict[str, Any]:
    """Turn the model's four fields into what happens to each tag, keeping every tag the reply does not
    clearly remove. Returns keep (in the list's own order), remove, add, unsure, unplaced and notes."""
    if fields is None:
        return {"keep": list(original), "remove": [], "add": [], "unsure": [], "unplaced": [], "notes": [], "whole": False}
    have = {same(t): t for t in original}
    keep_said = {same(t) for t in fields["KEEP"]}
    remove_said = {same(t) for t in fields["REMOVE"]}
    unsure_said = {same(t) for t in fields["UNSURE"]}
    notes = []
    both = sorted(have[k] for k in keep_said & remove_said if k in have)
    if both:
        notes.append(f"Kept and removed at once, so kept: {_join(both)}.")
    doubted_removal = sorted(have[k] for k in (remove_said & unsure_said) - keep_said if k in have)
    if doubted_removal:
        notes.append(f"Removed but also unsure, so kept: {_join(doubted_removal)}.")
    unknown = [t for t in fields["REMOVE"] if same(t) not in have]
    if unknown:
        notes.append(f"Asked to remove tags that are not in the list, so nothing happened: {_join(unknown)}.")
    remove = [t for t in original if same(t) in remove_said and same(t) not in keep_said and same(t) not in unsure_said]
    unplaced = [t for t in original if same(t) not in keep_said | remove_said | unsure_said]
    keep = [t for t in original if same(t) not in {same(r) for r in remove}]
    unsure = [t for t in original if same(t) in unsure_said]
    # A tag "kept" that was never in the list is new: shown as added, like ADD.
    extra = [t for t in fields["KEEP"] if same(t) not in have]
    if extra:
        notes.append(f"Kept tags that were not in the list; they are shown as added: {_join(extra)}.")
    add, seen = [], set(have)
    patterns = [same(p) for p in (never or []) if not p.startswith("<")]
    blocked = []
    for tag in fields["ADD"] + extra:
        key = same(tag)
        if key in seen:
            continue
        seen.add(key)
        if any(fnmatch.fnmatchcase(key, pattern) for pattern in patterns):
            blocked.append(tag)
            continue
        add.append(tag)
    if blocked:
        notes.append(f"Added tags that this dataset never writes (its lists and Leave-Out Jars), so left out: {_join(blocked)}.")
    return {"keep": keep, "remove": remove, "add": add, "unsure": unsure, "unplaced": unplaced, "notes": notes, "whole": True}


# -- one image's record --------------------------------------------------------------

def round_ok(one: dict[str, Any] | None) -> bool:
    return bool(one) and not one.get("error") and bool((one.get("settled") or {}).get("whole"))


def in_force(record: dict[str, Any]) -> dict[str, Any] | None:
    """The model's answer that counts now: the reply to your tag notes when it worked, otherwise the check."""
    notes = record.get("notes_round")
    if notes and round_ok(notes):
        return notes
    return record.get("check")


def model_tags(record: dict[str, Any], held: list[str] | tuple[str, ...] = ()) -> list[str]:
    """The tag list as the model left it, before your hand edits. Held tags (the trigger word) always stay."""
    answer = in_force(record)
    settled = (answer or {}).get("settled") or {}
    if not settled:
        return list(record.get("original") or [])
    keys = _held(record, held)
    kept = list(settled.get("keep") or [])
    have = {same(t) for t in kept}
    return [t for t in record.get("original") or [] if same(t) in keys and same(t) not in have] + kept + list(settled.get("add") or [])


def final_tags(record: dict[str, Any], first: list[str] | tuple[str, ...] = (), held: list[str] | tuple[str, ...] = ()) -> list[str]:
    """The reviewed tag list, in reading order: the model's answer, then what you undid or added by hand."""
    hand = record.get("hand") or {}
    drop = {same(t) for t in hand.get("drop") or []}
    back = {same(t) for t in hand.get("keep") or []}
    kept = {same(t) for t in model_tags(record, held)}
    out, seen = [], set()
    for tag in record.get("original") or []:
        key = same(tag)
        if (key in kept or key in back) and key not in drop and key not in seen:
            out.append(tag)
            seen.add(key)
    for tag in list(((in_force(record) or {}).get("settled") or {}).get("add") or []) + list(hand.get("add") or []) + mass_tags(record):
        key = same(tag)
        if key not in drop and key not in seen:
            out.append(tag)
            seen.add(key)
    return in_order(out, first)


# -- the mass stage: tags put on many images at once -----------------------------------------------------
# After the model's check, tags can be added to many images in one go: by the owner ("you": typed once, put on every
# image shown) or by the model ("model": the owner's own tags, each with its meaning, which the model puts on the
# images that show them; see owntags.py). They are kept apart from the check's own ADD line, in the record's
# `mass` part: {"you": [...], "model": [...], "off": [...], "run": {...}}. "off" holds mass tags the owner took off
# this image by hand, so a later run of the model does not put them back. Style tags the model placed from the
# Styles list are kept the same way, apart: "style" and "style_run" (owner, 12 December), shown in the STYLES row.

MASS_BY = ("you", "model", "style")

def mass_part(record: dict[str, Any]) -> dict[str, Any]:
    mass = record.get("mass") or {}
    return {"you": list(mass.get("you") or []), "model": list(mass.get("model") or []), "style": list(mass.get("style") or []),
            "off": list(mass.get("off") or []), "run": mass.get("run"), "style_run": mass.get("style_run")}


def mass_tags(record: dict[str, Any]) -> list[str]:
    mass, out, seen = record.get("mass") or {}, [], set()
    for tag in [t for by in MASS_BY for t in mass.get(by) or []]:
        if same(tag) not in seen:
            seen.add(same(tag))
            out.append(tag)
    return out


def _without_mass(record: dict[str, Any]) -> dict[str, Any]:
    return {**record, "mass": {**mass_part(record), "you": [], "model": [], "style": []}}


def mass_add(record: dict[str, Any], tags: list[str], by: str = "you", held: list[str] | tuple[str, ...] = ()) -> tuple[dict[str, Any], list[str]]:
    """Put these tags on one image as mass tags: by "you", by the "model" (your own tags) or as a "style". A tag the
    list already holds some other way (the taggers, the check, a hand edit) is left alone, so no tag is ever there
    twice. Returns the record and the tags that were new to this image."""
    mass = mass_part(record)
    have = {same(t) for t in final_tags(_without_mass(record), (), held)} | _held(record, held)
    added = []
    for tag in tags:
        key = same(tag)
        if not key or key in have:
            continue
        if by == "you":
            mass["off"] = [t for t in mass["off"] if same(t) != key]
            mass["model"] = [t for t in mass["model"] if same(t) != key]
            mass["style"] = [t for t in mass["style"] if same(t) != key]
        elif key in {same(t) for other in ("off", "you", "model", "style") if other != by for t in mass[other]}:
            continue                    # the owner took it off this image, or it is a mass tag here already: that stands
        if key not in {same(t) for t in mass[by]}:
            mass[by].append(tag)
            added.append(tag)
    hand = {k: list((record.get("hand") or {}).get(k) or []) for k in ("keep", "drop", "add")}
    if by == "you":                       # a mass add is the owner saying the tag belongs: it undoes an earlier "out"
        keys = {same(t) for t in tags}
        hand["drop"] = [t for t in hand["drop"] if same(t) not in keys or same(t) not in {same(m) for m in mass["you"]}]
    return {**record, "mass": mass, "hand": hand}, added


def mass_remove(record: dict[str, Any], tags: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Take these mass tags back off one image. Only tags that came from the mass stage are touched."""
    mass = mass_part(record)
    keys = {same(t) for t in tags}
    gone = [t for by in MASS_BY for t in mass[by] if same(t) in keys]
    for by in MASS_BY:
        mass[by] = [t for t in mass[by] if same(t) not in keys]
    return {**record, "mass": mass}, list(dict.fromkeys(gone))


def replace_tag(record: dict[str, Any], find: str, tags: list[str], held: list[str] | tuple[str, ...] = ()) -> tuple[dict[str, Any], bool]:
    """Find and replace on one image: where the reviewed list holds `find`, it is taken out and `tags` are put in
    its place as mass tags by the owner (none: the tag is only taken out). The trigger word is never replaced.
    Returns the record and whether this image had the tag."""
    key = same(find)
    if not key or key in _held(record, held) or key not in {same(t) for t in final_tags(record, (), held)}:
        return record, False
    record = hand_edit(dict(record), "out", find, held)
    record, _ = mass_add(record, [t for t in tags if same(t) != key], "you", held)
    return record, True


def hand_edit(record: dict[str, Any], action: str, tag: str, held: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    """Apply one hand edit. "out" takes a tag out of the list, "back" puts it back, "add" types one in."""
    tag = " ".join(tag.replace(",", " ").split())
    if not tag:
        raise TagWorkError("Type the tag to add.")
    key = same(tag)
    mass = mass_part(record)
    if action == "out" and key in {same(t) for by in MASS_BY for t in mass[by]}:
        # A mass tag taken off this one image: it goes, and the model's mass run will not put it back here.
        record, _ = mass_remove(record, [tag])
        record["mass"]["off"] = [t for t in record["mass"]["off"] if same(t) != key] + [tag]
        if key not in {same(t) for t in final_tags(record, (), held)}:
            return record
    hand = {k: list((record.get("hand") or {}).get(k) or []) for k in ("keep", "drop", "add")}
    without = lambda items: [t for t in items if same(t) != key]      # noqa: E731
    original = {same(t) for t in record.get("original") or []}
    by_model = {same(t) for t in model_tags(record, held)}
    if action == "out":
        if any(same(t) == key for t in hand["add"]):
            hand["add"] = without(hand["add"])
        elif any(same(t) == key for t in hand["keep"]):
            hand["keep"] = without(hand["keep"])
        else:
            hand["drop"] = without(hand["drop"]) + [tag]
    elif action in ("back", "add"):
        hand["drop"] = without(hand["drop"])
        if key in by_model:
            pass                                      # taking back your own "out" is enough
        elif key in original:
            hand["keep"] = without(hand["keep"]) + [tag]
        elif action == "add":
            hand["add"] = without(hand["add"]) + [tag]
    else:
        raise TagWorkError("That is not a change the review knows.")
    return {**record, "hand": hand}


def out_of_date(record: dict[str, Any], tags_now: list[str], hint_now: str, facts_now: str | None = None) -> str:
    """Why this image's check no longer matches its tag file, hint or the dataset's known facts, or "" when it
    still does. A check made before known facts existed counts as made with none."""
    reasons = []
    now = [same(t) for t in tags_now]
    saved = [same(t) for t in (record.get("saved") or {}).get("tags") or []]
    if (record.get("system") or "classic") != "classic":
        # A hybrid list comes from the three taggers, not from the tag file, so the file only matters once you
        # have saved the reviewed list into it.
        if saved and now != saved:
            reasons.append("the tag file changed")
        # A changed threshold would sort the taggers' tags differently. Once you have saved the reviewed list,
        # the tag file is what counts, so this is only said before that.
        used = ((record.get("check") or {}).get("hybrid") or {}).get("thresholds")
        if used and not saved:
            from . import multitag
            from .config import load_settings
            current = multitag.config(load_settings())
            if any(current.get(key) != value for key, value in used.items()):
                reasons.append("the hybrid thresholds changed")
    # The tag file still holds what was checked, or the reviewed list you saved into it.
    elif now != [same(t) for t in record.get("original") or []] and now != saved:
        reasons.append("the tag file changed")
    if tidy_hint(hint_now) != tidy_hint(record.get("hint") or ""):
        reasons.append("the hint changed")
    if facts_now is not None and tidy_hint(facts_now) != tidy_hint(record.get("facts") or ""):
        reasons.append("the dataset hint changed")
    return " and ".join(reasons)


def notes_state(record: dict[str, Any]) -> str:
    """empty, unsent (written, not sent yet), changed (edited since sent), or sent."""
    notes = (record.get("notes") or "").strip()
    sent = ((record.get("notes_round") or {}).get("notes") or "").strip()
    if not notes:
        return "empty"
    if not sent:
        return "unsent"
    return "sent" if notes == sent else "changed"


def view(image: dict[str, Any], tags_now: list[str], first: list[str] | tuple[str, ...] = (),
         held: list[str] | tuple[str, ...] = (), facts: str | None = None) -> dict[str, Any]:
    """One image laid out for the review: the four fields as they stand, what changed and why. Every list is in
    reading order (the first tags, then A to Z)."""
    record = image.get("tagcheck") or {}
    base = {"id": image["id"], "rel": image["rel"], "note": image.get("note") or "", "tags_now": in_order(tags_now, first), "checked": False,
            "system": record.get("system") or "classic", "scored": all(m in ((image.get("multitag") or {}).get("models") or {}) for m in ("pixai", "canary", "convnext")),
            "notes": record.get("notes") or "", "notes_state": notes_state(record) if record else "empty"}
    check = record.get("check")
    if not check:
        return base
    original = record.get("original") or []
    hand = record.get("hand") or {}
    answer = in_force(record) or {}
    settled = answer.get("settled") or {}
    final = final_tags(record, first, held)
    final_keys = {same(t) for t in final}
    by_model = {same(t) for t in model_tags(record, held)}
    held_keys = _held(record, held)
    check_settled = check.get("settled") or {}
    check_kept = {same(t) for t in (check_settled.get("keep") or []) + (check_settled.get("add") or [])} if check_settled else {same(t) for t in original}
    hand_back = {same(t) for t in hand.get("keep") or []}
    hand_drop = {same(t) for t in hand.get("drop") or []}
    unsure = {same(t) for t in settled.get("unsure") or []}
    unplaced = {same(t) for t in settled.get("unplaced") or []} - held_keys

    def who(key: str, now_kept: bool) -> str:
        if (now_kept and key in hand_back) or (not now_kept and key in hand_drop) or key in {same(t) for t in hand.get("add") or []}:
            return "you"
        if answer is record.get("notes_round") and (key in check_kept) != now_kept:
            return "notes"
        return "check"

    keep_row = []
    for tag in in_order(original, first):
        key = same(tag)
        if key not in final_keys:
            continue
        how = ("held" if key in held_keys and key not in hand_back else
               "back" if key in hand_back and key not in by_model else "unplaced" if key in unplaced else "unsure" if key in unsure else "plain")
        keep_row.append({"tag": tag, "how": how})
    mass = mass_part(record)
    without = {same(t) for t in final_tags(_without_mass(record), first, held)}
    mass_by = {**{same(t): "style" for t in mass["style"]}, **{same(t): "model" for t in mass["model"]}, **{same(t): "you" for t in mass["you"]}}
    # FROM MASS ADD: the tags that are in the list only because of the mass stage, each with who put it there.
    # STYLES: the same for the style tags the model placed from the Styles list, in a row of their own.
    from_mass = [{"tag": t, "by": mass_by[same(t)]} for t in final if same(t) in mass_by and same(t) not in without]
    in_mass = {same(item["tag"]) for item in from_mass}
    mass_row = [item for item in from_mass if item["by"] != "style"]
    style_row = [item for item in from_mass if item["by"] == "style"]
    add_row = [{"tag": t, "by": who(same(t), True)} for t in final if same(t) not in {same(o) for o in original} and same(t) not in in_mass]
    # A tag that "Collapse again" took out after your edits (multitag.collapse_again) is shown with the collapsed
    # tags, not as one you removed, for as long as it stays out.
    again = {k: v for k, v in (record.get("collapsed") or {}).items() if k in hand_drop}
    remove_row = [{"tag": t, "by": "you" if same(t) in held_keys else "collapsed" if same(t) in again else who(same(t), False)}
                  for t in in_order(original, first) if same(t) not in final_keys]
    # A tag that was added (by the check or by hand) and then collapsed is no longer in the original list: show it too.
    remove_row += [{"tag": t, "by": "collapsed"} for t in hand.get("drop") or []
                   if same(t) in again and same(t) not in final_keys and same(t) not in {same(o) for o in original}]
    notes_round = record.get("notes_round")
    changed_by_notes = None
    if notes_round and round_ok(notes_round) and check_settled:
        before = {same(t): t for t in (check_settled.get("keep") or []) + (check_settled.get("add") or [])}
        after_s = notes_round["settled"]
        after = {same(t): t for t in (after_s.get("keep") or []) + (after_s.get("add") or [])}
        changed_by_notes = {"added": in_order([after[k] for k in after if k not in before], first),
                            "removed": in_order([before[k] for k in before if k not in after], first)}

    def meta(one: dict[str, Any] | None) -> dict[str, Any] | None:
        if not one:
            return None
        # The thinking itself can be long, so it is fetched with the exact request, one image at a time.
        return {k: one.get(k) for k in ("at", "model", "thinking", "thought", "seconds", "error", "reply", "notes", "audit_reply")} | {
            "problems": list((one.get("settled") or {}).get("notes") or []), "fields": one.get("fields")}

    run, style_run = mass.get("run") or {}, mass.get("style_run") or {}
    short = ("at", "model", "asked", "present", "already", "error", "votes_asked", "votes_lost", "key")
    return {**base, "checked": True, "original": original, "final": final, "keep": keep_row, "add": add_row, "mass": mass_row,
            "styles": style_row, "collapsed": {t: again[same(t)] for t in hand.get("drop") or [] if same(t) in again},
            # The model's mass runs on this image, in short: when, what it was asked about and what went wrong.
            "mass_run": {k: run.get(k) for k in short} if run else None,
            "style_run": {k: style_run.get(k) for k in short} if style_run else None,
            "remove": remove_row, "unsure": in_order(list(settled.get("unsure") or []), first),
            # The trigger word is held back, not left unplaced: it is never sent, so the model cannot place it.
            "unplaced": in_order([t for t in settled.get("unplaced") or [] if same(t) not in held_keys], first),
            "problems": list(settled.get("notes") or []), "check": meta(check), "notes_round": meta(notes_round),
            "held": in_order([t for t in original if same(t) in held_keys], first),
            # Which tagging system made this review, and for a hybrid one, how each tag got where it is.
            "system": record.get("system") or "classic", "hybrid": check.get("hybrid"),
            "recipe": (record.get("recipe") or {}).get("name") or "Prompt C (tag check)",
            "changed_by_notes": changed_by_notes, "hand": {k: list(hand.get(k) or []) for k in ("keep", "drop", "add")},
            "in_file": [same(x) for x in final] == [same(x) for x in tags_now],
            "saved_at": (record.get("saved") or {}).get("at"),
            "failed": bool(check.get("error")) or not check_settled.get("whole", False),
            # Hybrid B asks the audit several times; a vote that could not be read (most often: it used all its
            # thinking room and never answered) is left out, and the page says how many were lost.
            "votes_asked": len(check.get("votes") or []), "votes_lost": sum(1 for v in check.get("votes") or [] if v.get("error")),
            "notes_failed": bool(notes_round) and not round_ok(notes_round),
            "stale": out_of_date(record, tags_now, image.get("note") or "", facts)}


# -- one request -------------------------------------------------------------------------

async def ask(client: ModelClient, model: str, messages: list[dict[str, Any]], thinking: bool, *,
              settings: dict[str, Any] | None = None,
              on_text: Callable[[str], Awaitable[None]] | None = None,
              on_think: Callable[[str], Awaitable[None]] | None = None, limit: float = LIMIT,
              cut_off: str = "The reply was cut off at the token limit before the four lines were finished.",
              seed: int | None = None) -> dict[str, Any]:
    """Send one tag request. Never raises for one image's trouble, except when the server itself is gone.
    A seed is sent only by tag-check tests in Taste Test (Test bench); the tag check itself sends none."""
    settings = model_settings({"model_settings": settings or {}})
    route, body = client.build(model, messages, sampling=sampling_for(settings, thinking, seed),
                               max_tokens=int(settings["max_tokens"]), stream=True, think=True)
    out: dict[str, Any] = {"at": time.time(), "model": model, "thinking": thinking, "thought": False, "seconds": 0.0,
                           "reply": "", "reasoning": "", "error": "", "request": redact(body)}
    seen = {"text": "", "think": "", "checked": 0}

    async def guard() -> None:
        size = len(seen["text"]) + len(seen["think"])
        if size - seen["checked"] < _CHECK_EVERY:
            return
        seen["checked"] = size
        if looping(seen["text"]) or looping(seen["think"]):
            raise Stuck("The loop guard stopped this request: the model started repeating itself.")

    async def text_arrived(text: str) -> None:
        seen["text"] = text
        if on_text:
            await on_text(text)
        await guard()

    async def thinking_arrived(text: str) -> None:
        seen["think"] = text
        if on_think:
            await on_think(text)
        await guard()

    started = time.monotonic()
    try:
        async with asyncio.timeout(limit):
            reply = await client.send(route, body, text_arrived, thinking_arrived)
        out.update(reply=reply.text.strip(), reasoning=reply.reasoning.strip(), thought=reply.thought)
        if not out["reply"]:
            out["error"] = reply.why_empty() or "The model gave no answer."
        elif reply.cut_off:
            out["error"] = cut_off
    except Stuck as exc:
        out.update(error=str(exc), reasoning=seen["think"].strip(), thought=bool(seen["think"]), reply=seen["text"].strip())
    except TimeoutError:
        out.update(error=f"The loop guard stopped this request: it ran longer than {int(limit)} seconds.",
                   reasoning=seen["think"].strip(), thought=bool(seen["think"]), reply=seen["text"].strip())
    except ModelServerError as exc:
        if exc.kind == "connect":
            raise
        out["error"] = str(exc)
    out["seconds"] = round(time.monotonic() - started, 2)
    return out


def answer(original: list[str], sent: dict[str, Any], never: list[str]) -> dict[str, Any]:
    """A finished request with its four fields read and settled. A reply that is not the four lines keeps
    every tag and marks the image."""
    fields, why = parse(sent["reply"]) if not sent["error"] else (None, "")
    if fields is None and not sent["error"]:
        sent["error"] = why + " Every tag was kept. Look at this image, or check it again."
    return {**sent, "fields": fields, "settled": settle(original, fields, never)}


# -- the batch ---------------------------------------------------------------------------

class TagWorkJob:
    """The tag check (kind "check") or the tag notes (kind "notes") over many images, a few at a time."""

    def __init__(self, project: Project, app_settings: dict[str, Any], publish: Callable[[dict[str, Any]], None],
                 client_factory: Callable[[dict[str, Any]], ModelClient] = ModelClient, image_base_url: str | None = None):
        self.project, self.app, self.publish = project, app_settings, publish
        self.client_factory, self.image_base_url = client_factory, image_base_url
        self.kind = "check"
        self.state, self.message = "idle", ""
        self.done = self.total = self.failed = 0
        self.at_once = requests_at_once(app_settings)
        self.in_flight: dict[int, dict[str, Any]] = {}
        self._stop = False
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self.state == "running"

    @staticmethod
    def _card(card: dict[str, Any]) -> dict[str, Any]:
        return {"id": card["id"], "rel": card["rel"], "text": card["text"][-TEXT_TAIL:], "thinking": card["thinking"][-TEXT_TAIL:],
                "seconds": round(time.monotonic() - card["started"], 1)}

    def status(self) -> dict[str, Any]:
        return {"kind": self.kind, "state": self.state, "message": self.message, "done": self.done, "total": self.total,
                "failed": self.failed, "at_once": self.at_once, "stopping": self._stop and self.busy,
                "in_flight": [self._card(c) for _, c in sorted(self.in_flight.items(), key=lambda item: item[1]["order"])]}

    def _tell(self) -> None:
        self.publish({"type": "tags_progress", **self.status()})

    def stop(self) -> None:
        """Start no new request. The ones in flight finish, and everything finished is kept."""
        self._stop = True
        self._tell()

    async def wait(self) -> None:
        if self._task:
            await self._task

    # -- what each kind works on --

    def check_todo(self, scope: str) -> list[dict[str, Any]]:
        """Images with tags to check. scope: "new" (never checked, or out of date), "all", or "failed" (checked, but
        the model gave no answer that could be used)."""
        project = self.project
        todo = []
        for image in project.store.images():
            if (image.get("health") or {}).get("unreadable"):
                continue
            tags = split_tags(project.read_tags(image))
            if not tags:
                continue
            record = image.get("tagcheck") or {}
            if scope == "failed":
                if no_answer(record):
                    todo.append(image)
            elif scope == "all" or not record.get("check") or out_of_date(record, tags, image.get("note") or "", known_facts(project)):
                todo.append(image)
        return todo

    def notes_todo(self) -> list[dict[str, Any]]:
        """Images whose tag notes are written and not yet sent, or changed since they were sent."""
        todo = []
        for image in self.project.store.images():
            record = image.get("tagcheck") or {}
            if record.get("check") and notes_state(record) in ("unsent", "changed"):
                todo.append(image)
        return todo

    def start(self, kind: str, images: list[dict[str, Any]]) -> None:
        if self.busy:
            raise TagWorkError("The tag check is already running.")
        if not self.app.get("model"):
            raise TagWorkError("No model is chosen. Pick one in the Candy Shop (Connect) tab first.")
        if not images:
            raise TagWorkError("Every image's tags are already checked, and none is out of date." if kind == "check"
                               else "No image has new tag notes to send. Write tag notes under an image's hint first.")
        self.kind, self.state, self.message, self._stop = kind, "running", "", False
        self.done = self.failed = 0
        self.total = len(images)
        self.at_once = requests_at_once(self.app)
        self.in_flight = {}
        self._task = asyncio.create_task(self._run([image["id"] for image in images]))

    async def _run(self, image_ids: list[int]) -> None:
        project, store = self.project, self.project.store
        background = store.settings().get("background", "#ffffff")
        _, never = tag_rules(store.settings())
        held = held_tags(project)
        recipe = recipe_part(tag_recipe(store.settings()))
        facts = known_facts(project)
        model = self.app.get("model") or ""
        thinking = bool(self.app.get("tag_thinking_check" if self.kind == "check" else "tag_thinking_notes", True))
        settings = model_settings(self.app)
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
                    self.publish({"type": "tags_text", **self._card(card)})

            try:
                url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]), background)
                http_url = f"{self.image_base_url}/api/image/{image_id}?size=prepared" if self.image_base_url else None
                if self.kind == "check":
                    tags = split_tags(project.read_tags(image))
                    hint = image.get("note") or ""
                    # The trigger word is held back: the model is sent the rest, and the trigger stays.
                    holding = [t for t in tags if same(t) in {same(h) for h in held}]
                    shown = for_model(tags, holding)
                    sent = await ask(client, model, chat(url, shown, hint, http_url=http_url, recipe=recipe, facts=facts), thinking, settings=settings,
                                     on_text=lambda t: live("text", t), on_think=lambda t: live("thinking", t))
                    result = answer(shown, sent, never)
                    fresh = store.image(image_id) or image
                    earlier = fresh.get("tagcheck") or {}
                    # A new check replaces the old one. Your tag notes are kept, ready to send again; hand edits were
                    # made against the old answer, so they go.
                    # Mass tags are kept: they were decided for the image, not against the old answer.
                    record = {"original": tags, "held": holding, "recipe": recipe, "hint": tidy_hint(hint), "facts": facts, "check": result,
                              "notes": earlier.get("notes") or "", "notes_round": None, "hand": {"keep": [], "drop": [], "add": []},
                              "mass": earlier.get("mass")}
                else:
                    record = dict(image.get("tagcheck") or {})
                    check = record["check"]
                    notes = (record.get("notes") or "").strip()
                    # The notes continue the check's own chat: the same prompt and the same list it was sent.
                    shown = for_model(record["original"], record.get("held") or [])
                    sent = await ask(client, model, chat(url, shown, record.get("hint") or "", check.get("reply") or "",
                                                         notes, http_url=http_url, recipe=record.get("recipe"), facts=record.get("facts") or ""),
                                     thinking, settings=settings,
                                     on_text=lambda t: live("text", t), on_think=lambda t: live("thinking", t))
                    result = answer(shown, {**sent, "notes": notes}, never)
                    fresh = (store.image(image_id) or image).get("tagcheck") or record
                    # Your notes and hand edits as they are now, in case you changed them while this was in flight.
                    record = {**fresh, "notes_round": result}
                store.update_image(image_id, tagcheck=record)
            finally:
                self.in_flight.pop(image_id, None)
            self.done += 1
            self.failed += 1 if result["error"] else 0
            self._tell()

        async def worker() -> None:
            while queue and not self._stop and not trouble:
                order, image_id = queue.pop(0)
                try:
                    await one(order, image_id)
                except Exception as exc:  # noqa: BLE001 - the others finish what they hold, then the job ends
                    trouble.append(exc)

        what = "tag checks" if self.kind == "check" else "tag notes"
        try:
            await asyncio.gather(*(worker() for _ in range(min(self.at_once, len(queue)))))
            if trouble:
                raise trouble[0]
            if self._stop and self.done < self.total:
                self.state, self.message = "stopped", f"Stopped. {self.done} of {self.total} {what} were done and kept."
            else:
                self.state = "done"
                self.message = (f"{self.done} image{'s' if self.done != 1 else ''} checked" if self.kind == "check"
                                else f"Tag notes applied on {self.done} image{'s' if self.done != 1 else ''}")
                self.message += f", {self.failed} need{'s' if self.failed == 1 else ''} a look." if self.failed else "."
        except ModelServerError as exc:
            self.state, self.message = "failed", f"{exc} {self.done} {what} were done before that and kept."
        except Exception as exc:  # noqa: BLE001
            logger.error("Tag work failed", exc_info=exc)
            self.state, self.message = "failed", f"Unexpected error ({type(exc).__name__}: {exc}). {self.done} {what} were kept."
        finally:
            await client.close()
            self.in_flight = {}
            self._tell()


# -- saving the reviewed tags -------------------------------------------------------------------

def save_tags(project: Project, image_ids: list[int] | None = None) -> dict[str, Any]:
    """Write each reviewed list into its image's tag file (picture.txt), comma-separated, in reading order.

    This is your own step after the review, so it is the one place a reviewed list reaches a tag file. The old
    file is kept in the image's history. An image whose check is out of date is left alone: its review was made
    against another tag file or hint. Returns {"saved", "unchanged", "out_of_date"} (file names for the last).
    """
    first, held = first_tags(project), held_tags(project)
    saved = unchanged = 0
    stale: list[str] = []
    for image in project.store.images():
        record = image.get("tagcheck") or {}
        if not record.get("check") or (image_ids is not None and image["id"] not in image_ids):
            continue
        tags_now = split_tags(project.read_tags(image))
        if out_of_date(record, tags_now, image.get("note") or "", known_facts(project)):
            stale.append(image["rel"])
            continue
        final = final_tags(record, first, held)
        if [same(t) for t in final] == [same(t) for t in tags_now] and _join(final) == _join(tags_now):
            unchanged += 1
            continue
        project.write_tags(image, _join(final), "the reviewed tags from Label Maker (Tags) were saved")
        project.store.update_image(image["id"], tagcheck={**record, "saved": {"tags": final, "at": time.time()}})
        saved += 1
    return {"saved": saved, "unchanged": unchanged, "out_of_date": stale}


# -- changing the trigger word ----------------------------------------------------------------

def change_trigger(project: Project, new: str, files: bool) -> dict[str, Any]:
    """Set the dataset's trigger word. With `files`, swap the old trigger for the new one in every tag file (the new
    one goes first when "Put the trigger word first" is on), and in every tag review, so no check goes out of date.
    A first trigger word is put in front of every tag file, when "Put the trigger word first" is on.
    A locked dataset's tag files are left alone. The old files stay in each image's history.
    Returns {"changed": tag files rewritten, "locked": True when the lock kept them as they were}."""
    store = project.store
    settings = store.settings()
    old_tags, new_tags = split_tags(settings.get("trigger") or ""), split_tags(new)
    settings["trigger"] = ", ".join(new_tags)
    store.save_settings(settings)
    if not files or [same(t) for t in old_tags] == [same(t) for t in new_tags]:
        return {"changed": 0, "locked": False}
    if settings.get("tags_locked"):
        return {"changed": 0, "locked": True}
    old_keys, new_keys = {same(t) for t in old_tags}, {same(t) for t in new_tags}
    front = settings.get("tags_trigger_first", True)

    def swap(tags: list[str], always: bool) -> list[str]:
        """The list with the old trigger taken out and the new one put in, first or where the old one was."""
        at = next((n for n, t in enumerate(tags) if same(t) in old_keys), None)
        rest = [t for t in tags if same(t) not in old_keys and same(t) not in new_keys]
        if at is None and not (always and front):
            return [t for t in tags if same(t) not in old_keys]
        if front or at is None:
            return new_tags + rest
        at = len([t for t in tags[:at] if same(t) not in old_keys and same(t) not in new_keys])
        return rest[:at] + new_tags + rest[at:]

    changed = 0
    for image in store.images():
        if not project.tags_path(image).exists():
            continue
        tags = split_tags(project.read_tags(image))
        # A file with the old trigger gets the new one. With no old trigger, every file gets it in front.
        if not (any(same(t) in old_keys for t in tags) if old_keys else (front and new_tags)):
            continue
        new_list = swap(tags, True)
        if new_list != tags:
            project.write_tags(image, _join(new_list), "the trigger word was changed in Label Maker (Tags)")
            changed += 1
        record = image.get("tagcheck") or {}
        if record.get("check"):
            record = dict(record)
            record["original"] = swap(list(record.get("original") or []), True)
            record["held"] = [t for t in record["original"] if same(t) in new_keys]
            if record.get("saved"):
                record["saved"] = {**record["saved"], "tags": swap(list(record["saved"].get("tags") or []), True)}
            record["hand"] = {k: swap(list((record.get("hand") or {}).get(k) or []), False) for k in ("keep", "drop", "add")}
            store.update_image(image["id"], tagcheck=record)
    return {"changed": changed, "locked": False}


# -- the export ------------------------------------------------------------------------------

def review_rows(project: Project) -> list[dict[str, Any]]:
    rows, first, held, facts = [], first_tags(project), held_tags(project), known_facts(project)
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable"):
            continue
        rows.append(view(image, split_tags(project.read_tags(image)), first, held, facts))
    rows.sort(key=lambda row: natural_key(row["rel"]))
    return rows


def export_json(project: Project, app_settings: dict[str, Any]) -> dict[str, Any]:
    """Every image's tag check and tag notes, for a model or a script to read."""
    images, prompts = [], {}
    for row in review_rows(project):
        if not row["checked"]:
            continue
        image = project.store.image(row["id"]) or {}
        record = image.get("tagcheck") or {}

        def one(sent: dict[str, Any] | None) -> dict[str, Any] | None:
            if not sent:
                return None
            return {"model": sent.get("model"), "thinking_asked": sent.get("thinking"), "thinking_seen": sent.get("thought"),
                    "seconds": sent.get("seconds"), "reply": sent.get("reply"), "fields": sent.get("fields"),
                    "settled": {k: (sent.get("settled") or {}).get(k) for k in ("keep", "remove", "add", "unsure", "unplaced", "notes")},
                    "error": sent.get("error"), "request": sent.get("request")}

        part = recipe_part(record.get("recipe"))
        prompts.setdefault(part["name"], part["system"])
        images.append({"rel": row["rel"], "hint": record.get("hint"), "known_facts": record.get("facts") or "",
                       "prompt": part["name"], "original_tags": row["original"],
                       "held_back": row["held"], "tags_sent": for_model(row["original"], record.get("held") or []),
                       "tag_check": one(record.get("check")), "tag_notes": (record.get("notes_round") or {}).get("notes"),
                       "tag_notes_reply": one(record.get("notes_round")), "what_the_tag_notes_changed": row["changed_by_notes"],
                       "hand_edits": row["hand"], "final_tags": row["final"], "out_of_date": row["stale"]})
    return {"dataset": str(project.folder), "exported": time.strftime("%Y-%m-%d %H:%M:%S"), "prompts": prompts,
            "settings": {**model_settings(app_settings), "thinking_for_the_tag_check": app_settings.get("tag_thinking_check", True),
                         "thinking_for_tag_notes": app_settings.get("tag_thinking_notes", True)},
            "note": "Each image's tag check is one request with one image. Tag notes continue that image's own chat. "
                    "\"settled\" is what the app made of each reply; hand edits are applied after it. The trigger word is "
                    "never sent (\"held_back\") and always kept. Nothing was scored.",
            "images": images}


def export_markdown(project: Project, app_settings: dict[str, Any]) -> str:
    """The same review as one page a person or a model can read top to bottom."""
    data = export_json(project, app_settings)
    yes = lambda value: "on" if value else "off"      # noqa: E731
    lines = ["# CandyCaption tag review", "",
             f"- Dataset: {data['dataset']}", f"- Exported: {data['exported']}",
             "- Model settings when exported (Candy Shop): " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in model_settings(app_settings).items() if v is not None),
             "- Each request below holds the settings it was really sent with.",
             "- Each image's tag check is one request with one image; tag notes continue that image's own chat. Nothing here was scored.",
             "- The trigger word is never sent to the model, and it always stays in the final tags.", ""]
    for name, system in data["prompts"].items():
        lines += [f"## Prompt: {name}", "", "```text", system, "```", ""]
    for image in data["images"]:
        lines += [f"## {image['rel']}", "", f"- Prompt: {image['prompt']}", f"- Hint: {image['hint'] or '(none)'}",
                  f"- Dataset hint sent: {image['known_facts'] or '(none)'}",
                  f"- Tags sent: {_join(image['tags_sent']) or '(none)'}"]
        if image["held_back"]:
            lines.append(f"- Held back (the trigger word): {_join(image['held_back'])}")
        if image["out_of_date"]:
            lines.append(f"- Out of date: {image['out_of_date']} since the check")
        for title, sent in (("Tag check", image["tag_check"]), ("Reply to the tag notes", image["tag_notes_reply"])):
            if not sent:
                continue
            if title.startswith("Reply"):
                lines += ["", f"Tag notes: {image['tag_notes']}"]
            lines += ["", f"### {title} (thinking asked {yes(sent['thinking_asked'])}, seen {yes(sent['thinking_seen'])}, {sent['seconds']} s)", "",
                      "```text", sent["reply"] or "(no reply)", "```"]
            if sent["error"]:
                lines.append(f"- Problem: {sent['error']}")
            for note in (sent["settled"] or {}).get("notes") or []:
                lines.append(f"- {note}")
        changed = image["what_the_tag_notes_changed"]
        if changed:
            lines += ["", f"- The tag notes added: {_join(changed['added']) or 'nothing'}; removed: {_join(changed['removed']) or 'nothing'}"]
        hand = image["hand_edits"]
        if any(hand.values()):
            lines.append(f"- By hand: took out {_join(hand['drop']) or 'nothing'}; put back {_join(hand['keep']) or 'nothing'}; "
                         f"added {_join(hand['add']) or 'nothing'}")
        lines += [f"- Final tags: {_join(image['final_tags'])}", ""]
    return "\n".join(lines).rstrip() + "\n"
