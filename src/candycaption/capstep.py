"""The caption step. One request with the image in front of the model, or, for a two-step recipe (owner,
9 December), two: the model first sees the image and the hints, no tags, and fills in a fact sheet; then it gets
the image again with the fact sheet, the tags and the hints, and writes the caption.

Either way the model returns one paragraph. The paragraph is
kept exactly as written; nothing here rewrites it. A loop guard stops a request that runs too long or
starts repeating itself, so one stuck image cannot hold up a batch.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from .client import ModelClient, ModelServerError, redact
from .config import MODEL_DEFAULTS
from .recipes import caption_messages, sampling_for, sheet_messages, split_tags, step2_sees_image, two_step

DEFAULT_LIMIT = 600          # seconds one request may take before the loop guard stops it
REPEATS = 4                  # the same stretch of text this many times in a row is a loop
_CHECK_EVERY = 120           # characters of new text between loop checks


class Stuck(Exception):
    """The loop guard stopped a request. The message says why, in plain words."""


def looping(text: str) -> bool:
    """Whether the text ends in the same stretch repeated over and over.

    A stretch is 20 to 240 characters, so a repeated sentence or list item counts and ordinary prose,
    which never repeats a whole sentence four times running, does not.
    """
    tail = text[-(240 * REPEATS):]
    for size in range(20, 241):
        if len(tail) < size * REPEATS:
            break
        chunk = tail[-size:]
        if all(tail[-size * (n + 1):len(tail) - size * n] == chunk for n in range(1, REPEATS)):
            return True
    return False


def word_count(text: str) -> int:
    return len(text.split())


def build_request(client: ModelClient, model: str, recipe: dict[str, Any], image_url: str, tags: str = "",
                  note: str = "", seed: int | None = None, http_url: str | None = None,
                  settings: dict[str, Any] | None = None, facts: str = "", sheet: str = "") -> tuple[str, dict[str, Any]]:
    """(route, body): the caption request exactly as it will be sent. `settings` are the Candy Shop's model
    settings. For a two-step recipe this is step 2: the image, then `sheet` (the fact sheet from step 1), the tags and
    the hints."""
    settings = {**MODEL_DEFAULTS, **(settings or {})}
    return client.build(model, caption_messages(recipe, image_url, tags, note, http_url, facts, sheet),
                        sampling=sampling_for(settings, bool((recipe.get("thinking") or {}).get("caption")), seed),
                        max_tokens=int(settings["max_tokens"]), stream=True, think=True)


def build_sheet_request(client: ModelClient, model: str, recipe: dict[str, Any], image_url: str, note: str = "",
                        seed: int | None = None, http_url: str | None = None, settings: dict[str, Any] | None = None,
                        facts: str = "") -> tuple[str, dict[str, Any]]:
    """(route, body): step 1 of a two-step recipe, exactly as it will be sent: the image and the hints, no tags."""
    settings = {**MODEL_DEFAULTS, **(settings or {})}
    return client.build(model, sheet_messages(recipe, image_url, note, http_url, facts),
                        sampling=sampling_for(settings, bool((recipe.get("thinking") or {}).get("sheet")), seed),
                        max_tokens=int(settings["max_tokens"]), stream=True, think=True)


def shown(recipe: dict[str, Any], tags: str, note: str, facts: str = "") -> dict[str, Any]:
    """A plain record of what the model was given besides the image."""
    listed = split_tags(tags) if recipe.get("tags_line") else []
    hint = note.strip() if recipe.get("note_line") else ""
    return {"tags": len(listed), "hint": bool(hint), "facts": bool(facts.strip() and recipe.get("facts_line")),
            "two_step": two_step(recipe), **({"step2_image": step2_sees_image(recipe)} if two_step(recipe) else {})}


async def _send(client: ModelClient, route: str, body: dict[str, Any], limit: float, cut_off: str,
                on_text: Callable[[str], Awaitable[None]] | None = None,
                on_think: Callable[[str], Awaitable[None]] | None = None) -> dict[str, Any]:
    """Send one request under the loop guard. Never raises for one image's failure, except when the server itself
    is gone. Returns {"text", "thinking", "thought", "seconds", "error"} and, when stopped part-way, "partial"."""
    out: dict[str, Any] = {"text": "", "thinking": "", "thought": False, "seconds": 0.0, "error": ""}
    seen = {"text": "", "think": "", "checked": 0}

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

    async def guard() -> None:
        size = len(seen["text"]) + len(seen["think"])
        if size - seen["checked"] < _CHECK_EVERY:
            return
        seen["checked"] = size
        if looping(seen["text"]) or looping(seen["think"]):
            raise Stuck("The loop guard stopped this request: the model started repeating itself.")

    started = time.monotonic()
    try:
        async with asyncio.timeout(limit):
            reply = await client.send(route, body, text_arrived, thinking_arrived)
        out.update(text=reply.text.strip(), thinking=reply.reasoning.strip(), thought=reply.thought)
        if not out["text"]:
            out["error"] = reply.why_empty() or "The model gave no answer."
        elif reply.cut_off:
            out["error"] = cut_off
    except Stuck as exc:
        out.update(error=str(exc), text="", thinking=seen["think"].strip(), thought=bool(seen["think"]),
                   partial=seen["text"].strip())
    except TimeoutError:
        out.update(error=f"The loop guard stopped this request: it ran longer than {int(limit)} seconds.",
                   thinking=seen["think"].strip(), thought=bool(seen["think"]), partial=seen["text"].strip())
    except ModelServerError as exc:
        if exc.kind == "connect":
            raise
        out["error"] = str(exc)
    out["seconds"] = round(time.monotonic() - started, 2)
    return out


async def write_sheet(client: ModelClient, model: str, recipe: dict[str, Any], image_url: str, note: str = "",
                      seed: int | None = None, *, http_url: str | None = None,
                      on_text: Callable[[str], Awaitable[None]] | None = None,
                      on_think: Callable[[str], Awaitable[None]] | None = None,
                      limit: float = DEFAULT_LIMIT, settings: dict[str, Any] | None = None, facts: str = "") -> dict[str, Any]:
    """Step 1 of a two-step recipe: the model sees the image and the hints, no tags, and fills in the fact sheet.

    Returns {"text", "thinking", "thought", "seconds", "error", "request"}. The fact sheet is kept as written.
    """
    route, body = build_sheet_request(client, model, recipe, image_url, note, seed, http_url, settings, facts)
    sent = await _send(client, route, body, limit,
                       "The fact sheet was cut off at the token limit. Raise \"Longest answer\" in Candy Shop (Connect).", on_text, on_think)
    return {**sent, "request": redact(body)}


async def write_caption(client: ModelClient, model: str, recipe: dict[str, Any], image_url: str, tags: str = "",
                        note: str = "", seed: int | None = None, *, http_url: str | None = None,
                        on_text: Callable[[str], Awaitable[None]] | None = None,
                        on_think: Callable[[str], Awaitable[None]] | None = None,
                        limit: float = DEFAULT_LIMIT, settings: dict[str, Any] | None = None, facts: str = "",
                        sheet: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write one caption. Never raises for one image's failure, except when the server itself is gone.

    Returns {"caption", "thinking", "thought", "seconds", "words", "error", "request", "shown"}. A two-step recipe
    also returns "sheet": step 1's result ({"text", "thinking", "seconds", "error", "request"}). Pass `sheet` to
    use a fact sheet made earlier; without it, step 1 runs here first. A failed fact sheet ends there: step 2 is
    not sent, and the caption is marked.
    """
    out: dict[str, Any] = {"caption": "", "thinking": "", "thought": False, "seconds": 0.0, "words": 0, "error": "",
                           "request": None, "shown": shown(recipe, tags, note, facts)}
    text = ""
    if two_step(recipe):
        if sheet is None:
            sheet = await write_sheet(client, model, recipe, image_url, note, seed, http_url=http_url,
                                      on_text=(lambda t: on_text(f"Fact sheet:\n{t}")) if on_text else None, on_think=on_think,
                                      limit=limit, settings=settings, facts=facts)
        out["sheet"] = sheet
        text = (sheet.get("text") or "").strip()
        if sheet.get("error") or not text:
            out["error"] = f"The fact sheet (step 1) failed, so no caption was written: {sheet.get('error') or 'it was empty.'}"
            out["seconds"] = sheet.get("seconds") or 0.0
            return out
    route, body = build_request(client, model, recipe, image_url, tags, note, seed, http_url, settings, facts, text)
    out["request"] = redact(body)
    sent = await _send(client, route, body, limit,
                       "The caption was cut off at the token limit. Raise \"Longest answer\" in Candy Shop (Connect).", on_text, on_think)
    out.update(caption=sent["text"], thinking=sent["thinking"], thought=sent["thought"], error=sent["error"], seconds=sent["seconds"])
    if "partial" in sent:
        out.update(partial=sent["partial"], caption="")
    out["words"] = word_count(out["caption"])
    return out
