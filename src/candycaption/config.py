"""The app's own data folder and its JSON settings files.

Everything the app remembers lives under one folder (``data/`` next to the
launcher by default, or ``CANDYCAPTION_DATA``), never inside a dataset, so the
trainer only ever sees images, tags and descriptions.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = REPO_ROOT / "static"


def data_dir() -> Path:
    root = os.environ.get("CANDYCAPTION_DATA")
    path = Path(root) if root else REPO_ROOT / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_json(name: str, default: Any) -> Any:
    path = data_dir() / name
    if not path.exists():
        return copy.deepcopy(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return copy.deepcopy(default)


def save_json(name: str, value: Any) -> None:
    path = data_dir() / name
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


# The model settings every step of the new design uses: Taste Test (Test bench), the tag check and tag notes.
# Set in Candy Shop (Connect); recipes hold only the prompts and thinking. Temperature 0.4, Top K 40, Top P 0.95
# and Min P 0.05 are what every hand test used. No repeat penalty is set, so the server's own value applies.
# Temperature 0.3 since 9 December: at 0.4, two seeds of one caption disagreed on colors, gaze and small props, and
# at 0.2 the thinking could loop. The caption critic (Bad Apples) keeps its own 0.2. Thinking room 8192: at 4096 a
# dense image used all of it and lost its answer.
MODEL_DEFAULTS: dict[str, Any] = {
    "temperature": 0.3, "top_k": 40, "top_p": 0.95, "min_p": 0.05, "repeat_penalty": None,
    "max_tokens": 1000,            # the longest answer, in tokens; about 700 words
    "max_tokens_thinking": 8192,   # extra room for thinking, on top of the answer
    "long_side": 1536,             # the picture is scaled so its longer side is this many pixels
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "backend": "lmstudio",
    "base_url": "http://localhost:1234/v1",
    "api_key": "",
    "model": "",
    # The Taste Tester: a second model for the Flavor Profile style check's yes-or-no questions. Empty: the model above.
    "verifier_model": "",
    # The Caption critic: the model Bad Apples (the caption check in Taste Test) asks. Empty: the model above, which
    # shares the caption model's blind spots; a model from another family is the point.
    "critic_model": "",
    # Candy Factory's caption check: which Bad Apples method it runs ("both", "critic" or "code") and whether the
    # critic thinks first.
    "critic_method": "both",
    "critic_thinking": True,
    # What the connected server was seen to support. Filled by Test connection.
    "caps": {},
    "request_timeout": 300,
    # How many requests the new design's steps keep in flight at once (1 to 8). It should match the model
    # server's own limit (LM Studio: Max Concurrent Predictions, default 4), or the extra ones only queue there.
    "requests_at_once": 4,
    # Label Maker (Tags): whether the model thinks during the tag check, and when it applies your tag notes.
    # On is the decided method; both off is the middle option's tag half (design doc 4, section 6.8).
    "model_settings": dict(MODEL_DEFAULTS),
    "tag_thinking_check": True,
    "tag_thinking_notes": True,
    # Sweet Talk (the review chat): thinking starts off, as the tag chat did better without it in run 7.
    "sweet_talk_thinking": False,
    "tokenizer_path": "",
    "tokenizer_repo": "Qwen/Qwen3.5-27B",
    # The trainer's caption limit in tokens: the owner's trainer takes 1024 (goals, 2 December). BluFlow's own default is 512.
    "token_limit": 1024,
    # Label Maker (auto-tagger): a local folder wins over the download.
    "tagger_path": "",
    "tagger_repo": "SmilingWolf/wd-eva02-large-tagger-v3",
    "tagger_general": 0.35,
    "tagger_character": 0.80,      # the decided method (design doc 4): 80% for character tags
    # The hybrid tagging systems (multitag.py): the owner's changes to their thresholds (empty: the defaults), and a
    # Hugging Face access token for the one tagger that asks for a login. Kept on this computer only.
    "hybrid": {},
    "hf_token": "",
    "tagger_device": "auto",      # auto: the graphics card when it works, otherwise the CPU. cpu: always the CPU.
    "recent": [],
    # Where the folder picker opens, so it does not start from the drive list every time.
    "start_folder": "",
}


# App settings the first design saved (its scoring and doubt scores). They are dropped when the settings are read,
# so they leave the file the next time it is saved.
OLD_KEYS = {"check_threshold", "score_weights", "uncertain_min_alt", "settings_version"}
# Defaults that changed on 7 December. The settings file stores every value, so a value still at the old default is
# moved to the new one, once; a value the owner chose is left alone. "defaults_moved" records that it was done.
MOVED_DEFAULTS = {"tagger_character": (0.85, 0.80), "token_limit": (512, 1024)}


def load_settings() -> dict[str, Any]:
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    saved = load_json("settings.json", {})
    for key, value in saved.items():
        if key in OLD_KEYS:
            continue
        if isinstance(value, dict) and isinstance(settings.get(key), dict) and key != "caps":
            settings[key].update(value)
        else:
            settings[key] = value
    moved = saved.get("defaults_moved")
    moved = 1 if moved is True else int(moved or 0)
    if saved and moved < 1:
        for key, (old, new) in MOVED_DEFAULTS.items():
            if key in saved and saved[key] == old:
                settings[key] = new
    # 9 December: the temperature went from 0.4 to 0.2 and then 0.3, and the thinking room from 4096 to 8192. A saved
    # value that is still an old default is moved once; any other value is the owner's.
    was = saved.get("model_settings") or {}
    if saved and moved < 3:
        if was.get("temperature") == 0.2 or (moved < 2 and was.get("temperature") == 0.4):
            settings["model_settings"]["temperature"] = 0.3
        if was.get("max_tokens_thinking") == 4096:
            settings["model_settings"]["max_tokens_thinking"] = 8192
    settings["defaults_moved"] = 3
    return settings


def save_settings(settings: dict[str, Any]) -> None:
    save_json("settings.json", settings)


def model_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """The Candy Shop's model settings, with the defaults filled in."""
    return {**MODEL_DEFAULTS, **{k: v for k, v in (settings.get("model_settings") or {}).items() if k in MODEL_DEFAULTS}}


def requests_at_once(settings: dict[str, Any]) -> int:
    """The Candy Shop's "Requests at once", kept between 1 and 8."""
    try:
        return max(1, min(8, int(settings.get("requests_at_once") or 4)))
    except (TypeError, ValueError):
        return 4
