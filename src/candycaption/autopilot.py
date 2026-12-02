"""The Conveyor Belt (autopilot): what an image goes through by itself after its first caption.

Each stage is optional and set per dataset:

- closer:  look again at four zoomed quarters of the image, for small things a shrunken image hides
- judge:   the Taste Tester answers yes or no about every field (the existing Taste Check, on every image)
- repair:  each doubt the checks raised is put to the model with the image, and the fields are corrected
- verify:  the Taste Tester marks sentences the image does not support, and they are taken out
- approve: a caption with nothing left in doubt is approved without a person

Nothing here can turn a finished caption into a failure: a stage that goes wrong is recorded and skipped.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
from pathlib import Path
from typing import Any

from PIL import Image

from .client import ModelClient, ModelServerError, image_part, text_part
from .imaging import upright_filled

DEFAULT_AUTO = {
    "repair": True,         # settle flagged doubts with the model
    "judge": True,          # yes/no on every field by the Taste Tester, and approve what is clean
    "approve_bar": 0.8,     # every field must get at least this much "yes" to be approved without a person
    "verify": False,        # take out sentences the image does not support
    "closer": False,        # a second look at four zoomed quarters, for small details
    "confirm_tags": True,   # Label Maker: settle doubtful tags with yes/no questions
}
MAX_ROUNDS = 2
MAX_DOUBTS = 8


def auto_settings(snapshot_or_ds: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULT_AUTO, **(snapshot_or_ds.get("auto") or {})}


# -- repair ----------------------------------------------------------------

def doubts(signals: dict[str, Any]) -> list[dict[str, str]]:
    """Every open doubt about this caption as {"field", "message"}, worst first, one per field and kind."""
    found: list[tuple[float, str, str]] = []
    for item in (signals.get("tags") or {}).get("items") or []:
        found.append((item.get("score", 1.0) + 1, item.get("field") or "", item["message"]))
    for item in (signals.get("checks") or {}).get("items") or []:
        found.append((item.get("score", 0.5) + 0.5, item.get("field") or "", item["message"]))
    for item in (signals.get("uncertain") or {}).get("items") or []:
        other = ", ".join(a["word"] for a in item.get("alternatives") or [] if a.get("word")) or "something else"
        found.append((item.get("score", 0.3), item.get("field") or "",
                      f"{item.get('field_name') or item.get('field')}: wrote \"{item.get('word')}\" but nearly wrote {other}"))
    found.sort(key=lambda entry: -entry[0])
    out, seen = [], set()
    for _, field, message in found:
        if (field, message) not in seen:
            seen.add((field, message))
            out.append({"field": field, "message": message})
    return out[:MAX_DOUBTS]


def repair_request(open_doubts: list[dict[str, str]]) -> str:
    """What the model is asked, in place of a person typing into Sweet Talk."""
    lines = "\n".join(f"- {d['message']}" for d in open_doubts)
    return ("Settle these doubts by looking at the image again. For each one, decide what the image really shows and "
            "correct the field if it is wrong. If the field is right, leave it exactly as it is; a tag or a second "
            "opinion can be the one that is wrong. Change nothing else.\n" + lines)


# -- verify: things the caption says that the image does not show ----------

VERIFY_SYSTEM = (
    "You are checking a caption against one image, sentence by sentence. A sentence is unsupported only when it "
    "states something the image clearly does not show or clearly contradicts. A sentence about something small, "
    "partly hidden or hard to judge is supported. Reply with one JSON object: {\"unsupported\": [numbers of the "
    "unsupported sentences]}, with an empty list when every sentence is acceptable."
)
VERIFY_SCHEMA = {
    "type": "object", "properties": {"unsupported": {"type": "array", "items": {"type": "integer"}}},
    "required": ["unsupported"], "additionalProperties": False,
}


def sentences(text: str) -> list[str]:
    """Split the way the trainer does: after . ! or ? followed by a space, keeping quoted text whole."""
    parts, start, quoted = [], 0, False
    for n, char in enumerate(text):
        if char == '"':
            quoted = not quoted
        elif char in ".!?" and not quoted and (n + 1 == len(text) or text[n + 1] == " "):
            piece = text[start:n + 1].strip()
            if piece:
                parts.append(piece)
            start = n + 1
    rest = text[start:].strip()
    return parts + ([rest] if rest else [])


async def unsupported_sentences(client: ModelClient, snapshot: dict[str, Any], image_url: str, body: str) -> list[str]:
    """The sentences of `body` the verifier says the image does not support."""
    parts = sentences(body)
    if len(parts) < 2:
        return []
    listing = "\n".join(f"{n}. {s}" for n, s in enumerate(parts, 1))
    reply = await client.complete(
        snapshot["verifier_model"],
        [{"role": "system", "content": VERIFY_SYSTEM}, {"role": "user", "content": [image_part(image_url), text_part(listing)]}],
        sampling={**snapshot["sampling"], "temperature": 0.0}, max_tokens=60, schema=("unsupported_sentences", VERIFY_SCHEMA))
    try:
        start, end = reply.text.find("{"), reply.text.rfind("}")
        numbers = {int(n) for n in json.loads(reply.text[start:end + 1]).get("unsupported") or []}
    except (ValueError, TypeError, AttributeError):
        return []
    picked = [parts[n - 1] for n in sorted(numbers) if 1 <= n <= len(parts)]
    # Losing more than a third of a caption is a verifier misreading the image, not a caption that bad.
    return picked if len(picked) <= max(1, len(parts) // 3) else []


def without(body: str, removed: list[str]) -> str:
    return " ".join(s for s in sentences(body) if s not in set(removed))


# -- closer look: zoomed quarters, for small details -----------------------

CLOSER_SYSTEM = (
    "You are shown one part of a larger image, enlarged. List small things in it that are easy to miss when the "
    "whole image is seen small: jewelry, buttons, patterns, small objects, marks, writing, things held or worn. "
    "Reply with short plain phrases separated by semicolons, at most six, naming only what you can clearly see. "
    "Reply with the single word none if there is nothing of that kind."
)
QUARTERS = [("top left", 0.0, 0.0), ("top right", 1.0, 0.0), ("bottom left", 0.0, 1.0), ("bottom right", 1.0, 1.0)]


def quarter_urls(path: Path, long_side: int, background: str) -> list[tuple[str, str]]:
    """Four overlapping quarters of the image as data URLs, or [] when it is too small to gain from zooming."""
    import base64

    with Image.open(path) as opened:
        image = upright_filled(opened, background).convert("RGB")
    if max(image.size) < 1024:
        return []
    width, height = int(image.width * 0.6), int(image.height * 0.6)
    out = []
    for label, fx, fy in QUARTERS:
        left, top = int((image.width - width) * fx), int((image.height - height) * fy)
        piece = image.crop((left, top, left + width, top + height))
        piece.thumbnail((long_side, long_side), Image.LANCZOS)
        buffer = io.BytesIO()
        piece.save(buffer, "JPEG", quality=92)
        out.append((label, "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")))
    return out


async def closer_details(client: ModelClient, snapshot: dict[str, Any], path: Path, known: str) -> list[str]:
    """Small things found in the zoomed quarters that the notes do not already mention, each with where it is."""
    long_side = int(snapshot["sampling"].get("long_side", 1536))
    quarters = await asyncio.to_thread(quarter_urls, path, long_side, snapshot.get("background", "#ffffff"))

    async def one(label: str, url: str) -> list[str]:
        reply = await client.complete(
            snapshot["model"],
            [{"role": "system", "content": CLOSER_SYSTEM}, {"role": "user", "content": [image_part(url)]}],
            sampling={**snapshot["sampling"], "temperature": 0.0}, max_tokens=120)
        text = reply.text.strip().strip(".")
        if not text or text.lower() == "none":
            return []
        return [f"{phrase.strip().rstrip('.')} ({label})" for phrase in re.split(r"[;\n]+", text) if phrase.strip()][:6]

    found = [phrase for group in await asyncio.gather(*(one(label, url) for label, url in quarters)) for phrase in group]
    have = set(re.findall(r"[a-z]{4,}", known.lower()))
    fresh, seen = [], set()
    for phrase in found:
        words = set(re.findall(r"[a-z]{4,}", phrase.rsplit("(", 1)[0].lower()))
        key = " ".join(sorted(words))
        # New only if it names something the notes do not already have a word for.
        if words and not words <= have and key not in seen:
            seen.add(key)
            fresh.append(phrase)
    return fresh[:10]


# -- approve ---------------------------------------------------------------

def is_clean(signals: dict[str, Any], bar: float) -> bool:
    """Nothing in doubt: no flag of any kind, every field confirmed by the Taste Tester, nothing taken out."""
    if signals.get("error"):
        return False
    for kind in ("uncertain", "tags", "checks", "template"):
        if (signals.get(kind) or {}).get("items"):
            return False
    checks = signals.get("checks") or {}
    values = checks.get("values") or {}
    if not checks.get("available") or not values or min(values.values()) < bar:
        return False
    auto = signals.get("auto") or {}
    return not auto.get("removed") and not auto.get("error")
