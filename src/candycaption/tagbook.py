"""The Danbooru tag list, for filling in a tag as the owner types one by hand in Label Maker.

`tagdata/danbooru_tags.csv` holds every tag with its category and how many posts use it: name,category,count, most
used first. Categories: 0 general, 1 artist, 3 series, 4 character, 5 meta. The list comes from the
a1111-sd-webui-tagcomplete project (MIT license), which built it from Danbooru. It is read once, when first asked.
Tags are suggested in the form the app writes them: spaces, not underscores.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

FILE = Path(__file__).parent / "tagdata" / "danbooru_tags.csv"
KINDS = {"0": "", "1": "artist", "3": "series", "4": "character", "5": "meta"}


@functools.lru_cache(maxsize=1)
def book() -> list[tuple[str, str, int]]:
    """[(the tag with spaces, its kind, its post count)], most used first. Empty when the file is missing."""
    out = []
    try:
        with FILE.open(encoding="utf-8") as lines:
            for line in lines:
                name, _, rest = line.rstrip("\n").partition(",")
                kind, _, count = rest.partition(",")
                if name:
                    out.append((name.replace("_", " "), KINDS.get(kind, ""), int(count or 0)))
    except (OSError, ValueError):
        return []
    return out


def suggest(typed: str, limit: int = 10, have: set[str] | None = None) -> list[dict[str, Any]]:
    """Tags for what has been typed so far: those that start with it, or have a word that starts with it, most used
    first; a tag that is exactly what was typed comes before the rest. Tags the image already has (`have`) are
    left out."""
    query = " ".join(typed.replace("_", " ").lower().split())
    if len(query) < 2:
        return []
    have = have or set()
    found, exact = [], []
    for name, kind, count in book():                # most used first
        if name in have:
            continue
        if name == query:
            exact.append((name, kind, count))
        elif name.startswith(query) or (len(query) >= 3 and (f" {query}" in name or f"({query}" in name)):
            if len(found) < limit:
                found.append((name, kind, count))
            elif exact or len(query) < 3:
                break
    return [{"tag": name, "kind": kind, "count": count} for name, kind, count in (exact + found)[:limit]]
