"""Sorting Table (Review), build piece 6: the captions as plain paragraphs, the ones worth a look first.

Reviewing captions is optional (design doc 4, section 7): with a hint and the reviewed tags most captions pass.
So the table puts first what code can point at: sentences the code checks flagged, captions that failed or were
cut off, and captions that are out of date. Then, of the rest, images without a hint, which did worse in the hand
tests. Then everything else, by name.

The caption shown is the one in picture_nl.txt when there is one (the files are the source of truth), otherwise
the one Candy Factory (Run) wrote and has not saved yet. An edit here is the owner's: it goes straight into the
file, with the old text in the image's history, and into the app's record, so Candy Factory never overwrites it.
The model's own caption is kept beside it.
"""

from __future__ import annotations

import time
from typing import Any

from . import apples, checks, factory, tagcheck
from .dataset import Project
from .store import natural_key
from .tagger import split_tags


class SortingError(Exception):
    """A change cannot be made. The message says why, in plain words."""


# Why a caption is near the top, in the order it is shown.
# "bad apple": the caption check (Bad Apples) put a high flag on this exact caption.
REASONS = ("bad apple", "flagged", "failed", "cut off", "out of date", "no hint")


def row(project: Project, image: dict[str, Any], banned: list[str]) -> dict[str, Any] | None:
    """One image laid out for the table, or None when it has no caption anywhere and no failed attempt."""
    record = image.get("captionrun") or {}
    in_file = project.read_caption(image)
    app = (record.get("caption") or "").strip()
    if not in_file and not record.get("at"):
        return None
    text = in_file or app
    flags = checks.check(text, banned, image.get("note") or "", tagcheck.caption_name(project), record.get("styles") or [])
    stale = factory.out_of_date(project, image) if record.get("at") else ""
    hint = (image.get("note") or "").strip()
    failed = bool(record.get("at")) and not app and not in_file
    cut_off = bool(record.get("error")) and bool(app) and not record.get("edited")
    found = apples.critique(project, image, text)
    bad = bool(found and not found["stale"] and found["verdict"] == "flagged")
    reasons = [name for name, on in (("bad apple", bad), ("flagged", bool(flags)), ("failed", failed), ("cut off", cut_off),
                                     ("out of date", bool(stale)), ("no hint", not hint)) if on]
    return {
        "id": image["id"], "rel": image["rel"], "text": text, "words": len(text.split()),
        "where": "file" if in_file else "app",
        # The file was changed outside this table since the run wrote its caption.
        "file_differs": bool(in_file and app and in_file != app),
        "from_run": bool(record.get("at")), "edited": bool(record.get("edited")),
        "model_caption": record.get("model_caption") or "",
        "error": record.get("error") or "", "partial": record.get("partial") or "",
        "flags": flags, "flag_line": checks.summary(flags) if flags else "",
        "stale": stale, "hint": hint, "tags": record.get("tags") if record.get("at") else ", ".join(split_tags(project.read_tags(image))),
        "tags_from": record.get("tags_from") or "tag file", "recipe": (record.get("recipe") or {}).get("name") or "",
        "looked": image.get("reviewed") == 1, "reasons": reasons, "critique": found,
    }


def rows(project: Project, banned: list[str], order: str = "look") -> list[dict[str, Any]]:
    """Every image with a caption. order "look": the ones worth a look first; "name": by file name."""
    out = []
    for image in project.store.images():
        if (image.get("health") or {}).get("unreadable") or image.get("missing"):
            continue
        one = row(project, image, banned)
        if one:
            out.append(one)
    if order == "name":
        out.sort(key=lambda r: natural_key(r["rel"]))
    else:
        rank = lambda r: next((n for n, name in enumerate(REASONS) if name in r["reasons"]), len(REASONS))  # noqa: E731
        out.sort(key=lambda r: (r["looked"], rank(r), natural_key(r["rel"])))
    return out


def counts(table: list[dict[str, Any]]) -> dict[str, int]:
    return {"all": len(table), "to_look": sum(1 for r in table if not r["looked"] and set(r["reasons"]) - {"no hint"}),
            "looked": sum(1 for r in table if r["looked"]),
            **{name.replace(" ", "_"): sum(1 for r in table if name in r["reasons"]) for name in REASONS}}


def edit_caption(project: Project, image_id: int, text: str, reason: str = "edited in the Sorting Table (Review)") -> None:
    """The owner's edit: written into picture_nl.txt at once (the old text goes to history), and into the app's
    record, so saving from Candy Factory keeps it. The model's own caption is kept as model_caption."""
    image = project.store.image(image_id)
    if not image:
        raise SortingError("That image is gone. Reload the page.")
    text = " ".join(text.split()) if "\n" not in text.strip() else text.strip()
    if not text:
        raise SortingError("A caption cannot be empty. To start over, write it again in Candy Factory (Run).")
    project.write_caption(image, text, reason)
    record = image.get("captionrun") or {}
    if record.get("at"):
        project.store.update_image(image_id, captionrun={
            **record, "model_caption": record.get("model_caption") or record.get("caption") or "",
            "model_error": record.get("model_error", record.get("error") or ""), "error": "",
            "caption": text, "edited": True, "saved": {"at": time.time(), "text": text}})


def mark_looked(project: Project, image_id: int, looked: bool) -> None:
    """The owner's mark that a caption was looked at. It only moves the caption down the list."""
    if not project.store.image(image_id):
        raise SortingError("That image is gone. Reload the page.")
    project.store.update_image(image_id, reviewed=1 if looked else 0)
