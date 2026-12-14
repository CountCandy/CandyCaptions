"""Sweet Talk (the review chat), build piece 6, as the owner approved it in "Sweet Talk proposal (6 Dec 2026)".

One caption, one image. The owner says what is wrong in plain words; the model answers with the whole caption,
changed only where those words call for it. Code shows which sentences changed. Nothing is saved until the owner
clicks "Use this caption"; then it is saved like a hand edit (sorting.edit_caption).

The chat holds this one image only: its picture, its caption, its tags, the dataset's known facts and its hint,
never the trigger word. The page keeps the chat and sends it back with each reply, so the earlier messages are
resent here, the second place after the tag notes. The chat is gone when it is closed.

Its test is in the proposal: against the baseline (the correction added to the hint, then "Write it again"), the
bar is the mistake fixed and nothing else changed in 7 of 8 captions. Thinking is a setting, off at first.
"""

from __future__ import annotations

import asyncio
import difflib
import re
from typing import Any

from . import apples, checks, factory, sorting, tagcheck
from .client import ModelClient, image_part, text_part
from .config import model_settings
from .dataset import Project
from .imaging import prepare_data_url
from .recipes import FACTS_LINE, _prompt, tidy

PROMPT = _prompt("sweet_talk.txt")
LIMIT = 600


class SweetTalkError(Exception):
    """The chat cannot go on. The message says why, in plain words."""


CHECK_LINE = ("A check of this caption found these possible mistakes. They come from code and a second model and can "
              "be wrong: look at the image, and act on one only where the owner asks or the image agrees.\n{found}")


NAME_LINE = ("The character's name is {name}. Keep it in the caption exactly as spelled, even if it looks misspelled, "
             "unless the owner says to take it out.")


def first_message(caption: str, tags: str, facts: str, hint: str, says: str, found: str = "", name: str = "") -> str:
    """The first message, after the image: the caption, the tags, the known facts, the hint, what the caption check
    (Bad Apples) found, then the correction. A line with nothing to say is left out."""
    parts = [f"Caption: {caption.strip()}"]
    if tags.strip():
        parts.append(f"Tags: {tags.strip()}")
    if tidy(facts):
        parts.append(FACTS_LINE.replace("{facts}", tidy(facts)))
    if tidy(hint):
        parts.append(f"Note from the owner: {tidy(hint)}")
    if name.strip():
        parts.append(NAME_LINE.replace("{name}", name.strip()))
    if found.strip():
        parts.append(CHECK_LINE.replace("{found}", found.strip()))
    parts.append(f"The owner says: {says.strip()}")
    return "\n\n".join(parts)


def messages(image_url: str, caption: str, tags: str, facts: str, hint: str, turns: list[dict[str, str]], says: str,
             http_url: str | None = None, found: str = "", name: str = "") -> list[dict[str, Any]]:
    """The whole chat for one image: the earlier turns (what the owner said, what the model answered), then the
    owner's new words."""
    said = [t["says"] for t in turns] + [says]
    out: list[dict[str, Any]] = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": [image_part(image_url, http_url), text_part(first_message(caption, tags, facts, hint, said[0], found, name))]},
    ]
    for turn, next_says in zip(turns, said[1:]):
        out += [{"role": "assistant", "content": turn.get("reply") or ""}, {"role": "user", "content": next_says.strip()}]
    return out


def tidy_reply(text: str) -> str:
    """The caption from a reply: a "Caption:" label or quotation marks around the whole of it are taken off."""
    text = (text or "").strip()
    text = re.sub(r"^\**\s*(?:corrected\s+)?caption\s*:\**\s*", "", text, flags=re.I)
    if len(text) > 1 and text[0] == text[-1] == '"' and text.count('"') == 2:
        text = text[1:-1].strip()
    return text


def changes(old: str, new: str) -> list[dict[str, str]]:
    """Sentence by sentence, what the new caption changed: same, changed (old and new), added or removed."""
    before, after = checks.sentences(old), checks.sentences(new)
    out: list[dict[str, str]] = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
        if op == "equal":
            out += [{"kind": "same", "new": s} for s in after[b1:b2]]
        elif op == "replace":
            olds, news = before[a1:a2], after[b1:b2]
            for n in range(max(len(olds), len(news))):
                if n < len(olds) and n < len(news):
                    out.append({"kind": "changed", "old": olds[n], "new": news[n]})
                elif n < len(news):
                    out.append({"kind": "added", "new": news[n]})
                else:
                    out.append({"kind": "removed", "old": olds[n]})
        elif op == "insert":
            out += [{"kind": "added", "new": s} for s in after[b1:b2]]
        else:
            out += [{"kind": "removed", "old": s} for s in before[a1:a2]]
    return out


async def reply(project: Project, app_settings: dict[str, Any], image_id: int, turns: list[dict[str, str]], says: str,
                banned: list[str], image_base_url: str | None = None) -> dict[str, Any]:
    """One turn: send the chat with the owner's new words, and return the model's caption with what it changed
    against the caption as it is now, and the code checks' flags."""
    if not says.strip():
        raise SweetTalkError("Say what is wrong with the caption first.")
    if not app_settings.get("model"):
        raise SweetTalkError("No model is chosen. Pick one in the Candy Shop (Connect) tab first.")
    image = project.store.image(image_id)
    row = sorting.row(project, image, banned) if image else None
    if not row or not row["text"]:
        raise SweetTalkError("This image has no caption to talk about. Write one in Candy Factory (Run) first.")
    tags, _, hint = factory.image_input(project, image)
    facts = tagcheck.known_facts(project)
    settings = model_settings(app_settings)
    url = await asyncio.to_thread(prepare_data_url, project.path(image), int(settings["long_side"]),
                                  project.store.settings().get("background", "#ffffff"))
    http_url = f"{image_base_url}/api/image/{image_id}?size=prepared" if image_base_url else None
    # What the caption check found on this exact caption, when it is current. Once the caption has been edited
    # the check is about an older text and is left out.
    found = apples.talk_lines(row.get("critique"))
    name = tagcheck.caption_name(project)
    chat = messages(url, row["text"], tags, facts, hint, turns, says, http_url, found, name)
    client = ModelClient(app_settings)
    try:
        sent = await tagcheck.ask(client, app_settings["model"], chat, bool(app_settings.get("sweet_talk_thinking", False)),
                                  settings=settings, limit=LIMIT,
                                  cut_off="The caption was cut off at the token limit. Raise \"Longest answer\" in Candy Shop (Connect).")
    finally:
        await client.close()
    caption = tidy_reply(sent["reply"]) if not sent["error"] else ""
    return {"reply": caption, "error": sent["error"], "thinking": sent["reasoning"], "thought": sent["thought"],
            "thinking_asked": sent["thinking"], "seconds": sent["seconds"], "request": sent["request"],
            "changes": changes(row["text"], caption) if caption else [],
            "flags": checks.check(caption, banned, "", name) if caption else [], "told": bool(found)}
