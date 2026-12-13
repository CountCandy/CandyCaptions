"""Project store: one SQLite file per dataset, kept in the app's data folder.

The tag files and ``_nl.txt`` files in the dataset folder stay the source of truth. The
store only describes them: each image's hint, tag check, caption from the run, and edit history,
and the tests run in Taste Test. A store made by the first design also has its columns and tables
(fields, signals, score, snapshots, test runs); they are left alone so it still opens, and nothing reads them.
New stores are made without them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import data_dir

STYLE_LIST = (Path(__file__).parent / "prompts" / "style_list.txt").read_text(encoding="utf-8").strip()

DEFAULT_DATASET: dict[str, Any] = {
    # The kind of dataset: style, character or concept. It picks the caption recipe's default. (The key keeps
    # the name it had when the kinds were the old prefills, so saved datasets keep their kind.)
    "prefill_id": "style",
    "trigger": "",
    "background": "#ffffff",
    "min_area_mp": 0.5,
    "recursive": False,
    # Label Maker: tags that always lead a tag file, and tags that are never written to one.
    "tags_trigger_first": True,
    "tags_first": "",
    "tags_never": "",
    # Write the trigger word into the captions too, as the character's name (owner, 11 December). The trainer mixes
    # tags and captions, so a trigger word that is only in the tag file is missing on every caption-only step.
    "caption_name": False,
    # Your own tags (Label Maker's mass stage): one per line, "tag: what it means". The model puts each one on the
    # images that show it. Which recipe (step "owntags") asks; empty: the built-in one.
    "own_tags": "",
    "own_recipe": "",
    # Styles (owner, 12 December): a second list for the same stage, for style tags the taggers tend to skip. It
    # starts as the twenty-five tags in prompts/style_list.txt, has its own prompt (step "styletags") and its own row.
    "style_tags": STYLE_LIST,
    "style_recipe": "",
    # Drop a plain tag when a more specific tag ending in it is there too: "dress" next to "blue dress".
    "tags_drop_general": False,
    # Tag files that were already there are never changed by anything automatic: the tagger or the lists.
    "tags_locked": False,
    # Leave-Out Jars (leave-out presets) ticked or unticked for this dataset: {preset id: true or false}. A jar
    # not listed here is ticked or not as wordlists.py starts it.
    "leave_out": {},
    # Label Maker (Tags): which tag-check recipe from Recipe Box (Prompts) the tag check uses. Empty: the default.
    "tag_recipe": "",
    # Facts true of every image in the dataset, like a hint for the whole set. Sent with the tag check and the
    # caption (owner, 6 December). Most use for a character or concept LoRA.
    "known_facts": "",
    # Label Maker (Tags): which audit prompt from Recipe Box (Prompts) Hybrid B uses. Empty: the built-in one.
    "audit_recipe_b": "",
    # Label Maker (Tags): which tagging system this dataset uses. "hybrid-b" is three taggers with a model audit
    # (multitag.py), the default since 9 December; "classic" is the one tagger and the tag check. A dataset saved
    # with the retired "hybrid-a" is read as "hybrid-b".
    "tag_system": "hybrid-b",
    # Candy Factory (Run): which caption recipe the run uses. Empty: the default for the dataset's kind.
    "caption_recipe": "",
}

# Dataset settings the first design saved (prefills, sampling presets, the old run, the autopilot, the caption
# opening). A store saved before build piece 6 still holds them; they are dropped when the settings are read.
OLD_KEYS = {"extra_instructions", "preset", "sampling", "parallel", "overwrite", "field_checks", "tags_trusted",
            "caption_opening", "auto", "caption_never", "audit_recipe_a"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY, rel TEXT UNIQUE, width INTEGER, height INTEGER,
    size INTEGER, mtime REAL, sha TEXT, phash TEXT, health TEXT,
    reviewed INTEGER DEFAULT 0, missing INTEGER DEFAULT 0, note TEXT, style TEXT, tagging TEXT,
    tagcheck TEXT, captionrun TEXT, multitag TEXT, factsheet TEXT, critique TEXT
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY, image_id INTEGER, kind TEXT, old TEXT, reason TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS testset (image_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS trials (id INTEGER PRIMARY KEY, created REAL, label TEXT, state TEXT, config TEXT, results TEXT);
"""

JSON_COLUMNS = {"health", "style", "tagging", "tagcheck", "captionrun", "multitag", "factsheet", "critique"}


def natural_key(name: str) -> list:
    """Sort key that reads numbers as numbers, so "ta (2)" comes before "ta (16)"."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def project_id(folder: Path) -> str:
    return hashlib.sha1(str(folder.resolve()).lower().encode("utf-8")).hexdigest()[:16]


class Store:
    def __init__(self, folder: Path):
        self.folder = folder.resolve()
        self.id = project_id(self.folder)
        root = data_dir() / "projects"
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / f"{self.id}.sqlite"
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            # Stores made before per-image notes existed get the column added.
            have = {row["name"] for row in self._db.execute("PRAGMA table_info(images)")}
            for column in ("note", "style", "tagging", "tagcheck", "captionrun", "multitag", "factsheet", "critique"):
                if column not in have:
                    self._db.execute(f"ALTER TABLE images ADD COLUMN {column} TEXT")
            self._db.commit()
        self.set_meta("folder", str(self.folder))

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- low level ----------------------------------------------------------

    def _run(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cursor = self._db.execute(sql, args)
            self._db.commit()
            return cursor

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def get_meta(self, key: str, default: Any = None) -> Any:
        rows = self._all("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_meta(self, key: str, value: Any) -> None:
        self._run("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, json.dumps(value)))

    # -- dataset settings ---------------------------------------------------

    def settings(self) -> dict[str, Any]:
        merged = copy.deepcopy(DEFAULT_DATASET)
        saved = self.get_meta("settings", {})
        for key, value in saved.items():
            if key in OLD_KEYS:
                continue                  # settings of the first design, saved before piece 6 removed it
            merged[key] = value
        return merged

    def save_settings(self, settings: dict[str, Any]) -> None:
        self.set_meta("settings", settings)

    # -- images -------------------------------------------------------------

    @staticmethod
    def _image(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in JSON_COLUMNS:
            item[key] = json.loads(item[key]) if item.get(key) else None
        return item

    def images(self, include_missing: bool = False) -> list[dict[str, Any]]:
        where = "" if include_missing else "WHERE missing=0"
        rows = [self._image(r) for r in self._all(f"SELECT * FROM images {where}")]
        return sorted(rows, key=lambda image: natural_key(image["rel"]))

    def image(self, image_id: int) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM images WHERE id=?", (image_id,))
        return self._image(rows[0]) if rows else None

    def image_by_rel(self, rel: str) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM images WHERE rel=?", (rel,))
        return self._image(rows[0]) if rows else None

    def add_image(self, rel: str) -> int:
        self._run("INSERT OR IGNORE INTO images(rel) VALUES(?)", (rel,))
        return self._all("SELECT id FROM images WHERE rel=?", (rel,))[0]["id"]

    def update_image(self, image_id: int, **values: Any) -> None:
        if not values:
            return
        for key in JSON_COLUMNS & set(values):
            values[key] = json.dumps(values[key]) if values[key] is not None else None
        columns = ", ".join(f"{key}=?" for key in values)
        self._run(f"UPDATE images SET {columns} WHERE id=?", (*values.values(), image_id))

    def mark_missing(self, present: set[str]) -> None:
        for row in self._all("SELECT id, rel, missing FROM images"):
            gone = int(row["rel"] not in present)
            if gone != row["missing"]:
                self._run("UPDATE images SET missing=? WHERE id=?", (gone, row["id"]))

    # -- history ------------------------------------------------------------

    def add_history(self, image_id: int, kind: str, old: str, reason: str) -> None:
        self._run("INSERT INTO history(image_id,kind,old,reason,created) VALUES(?,?,?,?,?)",
                  (image_id, kind, old, reason, time.time()))

    def history(self, image_id: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self._all(
            "SELECT * FROM history WHERE image_id=? ORDER BY id DESC LIMIT 50", (image_id,))]

    # -- Taste Test: the Sampler Box and the tests -----------------------------------

    def testset(self) -> list[int]:
        """The images pinned to the Sampler Box."""
        return [r["image_id"] for r in self._all("SELECT image_id FROM testset")]

    def pin(self, image_id: int, pinned: bool) -> None:
        if pinned:
            self._run("INSERT OR IGNORE INTO testset(image_id) VALUES(?)", (image_id,))
        else:
            self._run("DELETE FROM testset WHERE image_id=?", (image_id,))

    def add_trial(self, label: str, config: dict[str, Any]) -> int:
        return self._run("INSERT INTO trials(created,label,state,config,results) VALUES(?,?,?,?,?)",
                         (time.time(), label, "running", json.dumps(config), "[]")).lastrowid

    def update_trial(self, trial_id: int, *, state: str | None = None, results: list[dict[str, Any]] | None = None) -> None:
        if state is not None:
            self._run("UPDATE trials SET state=? WHERE id=?", (state, trial_id))
        if results is not None:
            self._run("UPDATE trials SET results=? WHERE id=?", (json.dumps(results, ensure_ascii=False), trial_id))

    @staticmethod
    def _trial(row: sqlite3.Row, full: bool) -> dict[str, Any]:
        out = {"id": row["id"], "created": row["created"], "label": row["label"], "state": row["state"],
               "config": json.loads(row["config"])}
        results = json.loads(row["results"] or "[]")
        out["count"] = len(results)
        if full:
            out["results"] = results
        return out

    def trials(self) -> list[dict[str, Any]]:
        """Every saved test, newest first, without the captions."""
        return [self._trial(row, False) for row in self._all("SELECT * FROM trials ORDER BY id DESC")]

    def trial(self, trial_id: int) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM trials WHERE id=?", (trial_id,))
        return self._trial(rows[0], True) if rows else None

    def delete_trial(self, trial_id: int) -> None:
        self._run("DELETE FROM trials WHERE id=?", (trial_id,))
