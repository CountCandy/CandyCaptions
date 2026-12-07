"""The caption step of the new design: one request, with the image in front of the model.

The model gets the image, its tags and the owner's hint, and returns one paragraph. The paragraph is
kept exactly as written; nothing here rewrites it. A loop guard stops a request that runs too long or
starts repeating itself, so one stuck image cannot hold up a batch.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from .client import ModelClient, ModelServerError, redact
from .config import MODEL_DEFAULTS
from .recipes import caption_messages, sampling_for, split_tags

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
                  settings: dict[str, Any] | None = None, facts: str = "") -> tuple[str, dict[str, Any]]:
    """(route, body): the request exactly as it will be sent. `settings` are the Candy Shop's model settings."""
    settings = {**MODEL_DEFAULTS, **(settings or {})}
    return client.build(model, caption_messages(recipe, image_url, tags, note, http_url, facts),
                        sampling=sampling_for(settings, bool((recipe.get("thinking") or {}).get("caption")), seed),
                        max_tokens=int(settings["max_tokens"]), stream=True, think=True)


def shown(recipe: dict[str, Any], tags: str, note: str, facts: str = "") -> dict[str, Any]:
    """A plain record of what the model was given besides the image."""
    listed = split_tags(tags) if recipe.get("tags_line") else []
    hint = note.strip() if recipe.get("note_line") else ""
    return {"tags": len(listed), "hint": bool(hint), "facts": bool(facts.strip() and recipe.get("facts_line"))}


async def write_caption(client: ModelClient, model: str, recipe: dict[str, Any], image_url: str, tags: str = "",
                        note: str = "", seed: int | None = None, *, http_url: str | None = None,
                        on_text: Callable[[str], Awaitable[None]] | None = None,
                        on_think: Callable[[str], Awaitable[None]] | None = None,
                        limit: float = DEFAULT_LIMIT, settings: dict[str, Any] | None = None, facts: str = "") -> dict[str, Any]:
    """Write one caption. Never raises for one image's failure, except when the server itself is gone.

    Returns {"caption", "thinking", "thought", "seconds", "words", "error", "request", "shown"}.
    """
    route, body = build_request(client, model, recipe, image_url, tags, note, seed, http_url, settings, facts)
    out: dict[str, Any] = {"caption": "", "thinking": "", "thought": False, "seconds": 0.0, "words": 0, "error": "",
                           "request": redact(body), "shown": shown(recipe, tags, note, facts)}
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
        out.update(caption=reply.text.strip(), thinking=reply.reasoning.strip(), thought=reply.thought)
        if not out["caption"]:
            out["error"] = reply.why_empty() or "The model gave no answer."
        elif reply.cut_off:
            out["error"] = "The caption was cut off at the token limit. Raise \"Longest answer\" in Candy Shop (Connect)."
    except Stuck as exc:
        out.update(error=str(exc), caption="", thinking=seen["think"].strip(), thought=bool(seen["think"]),
                   partial=seen["text"].strip())
    except TimeoutError:
        out.update(error=f"The loop guard stopped this request: it ran longer than {int(limit)} seconds.",
                   thinking=seen["think"].strip(), thought=bool(seen["think"]), partial=seen["text"].strip())
    except ModelServerError as exc:
        if exc.kind == "connect":
            raise
        out["error"] = str(exc)
    out["seconds"] = round(time.monotonic() - started, 2)
    out["words"] = word_count(out["caption"])
    return out
