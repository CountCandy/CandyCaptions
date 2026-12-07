"""The app server: everything the browser page talks to.

The browser never talks to the model server directly. Every model request
goes through here and holds exactly one image.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import logging
import os
import re
import string
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from . import tokens
from .backends import BACKENDS, effective_caps
from .client import ModelClient, ModelServerError, normalize_base_url
from .config import STATIC_DIR, data_dir, load_settings, model_settings, requests_at_once, save_settings
from .connect import test_connection
from .dataset import HEALTH_CHECKS, Project
from .filters import FilterError, compile_filter
from .imaging import prepare_bytes, tiny_test_image, upright_filled
from .autopilot import auto_settings
from .pipeline import CaptionError, Captioner, build_snapshot, refresh_tag_signals, refresh_template
from .prefills import (BASE_FIELDS, DEFAULT_SAMPLING, default_prefill, get_prefill, load_prefills, load_presets,
                       save_prefills, save_presets)
from .runner import Broadcaster, Runner
from . import similar
from . import tagger
from . import style as flavor
from .signals import combine, parse_tags, unmentioned_tags
from .store import natural_key
from . import factory, recipes, sorting, sweettalk, tagcheck, trials
from .wordlists import DEFAULT_WORDLISTS, edit_jar, leave_out_phrases, load_wordlists, presets_for, save_wordlists

logger = logging.getLogger(__name__)
app = FastAPI(title="CandyCaption")
class FreshStatic(StaticFiles):
    """Static files the browser must check back for, so an update is never hidden by an old copy."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", FreshStatic(directory=str(STATIC_DIR)), name="static")


def static_version() -> str:
    """Changes whenever any page file does. It goes in every script and stylesheet address."""
    return str(int(max(p.stat().st_mtime for p in STATIC_DIR.iterdir() if p.is_file())))


class State:
    project: Project | None = None
    runner: Runner | None = None
    broadcaster = Broadcaster()
    base_url = "http://127.0.0.1:8200"
    style_job: "flavor.StyleJob | None" = None
    tag_job: "tagger.TagJob | None" = None
    auto_run: "AutoRun | None" = None
    trial_job: "trials.TrialJob | None" = None
    tag_work: "tagcheck.TagWorkJob | None" = None
    factory: "factory.CaptionRun | None" = None


state = State()


@app.middleware("http")
async def remember_address(request: Request, call_next):
    # The app's own address, for servers that need images passed by URL.
    state.base_url = str(request.base_url).rstrip("/")
    if state.runner:
        state.runner.image_base_url = state.base_url
    return await call_next(request)


def fail(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


@app.exception_handler(ModelServerError)
async def model_error(_: Request, exc: ModelServerError):
    return JSONResponse({"detail": str(exc)}, status_code=502)


@app.exception_handler(CaptionError)
async def caption_error(_: Request, exc: CaptionError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


def something_running() -> str | None:
    """Plain words for whatever long job is under way, or None. Only one runs at a time."""
    if state.factory and state.factory.busy:
        return "The captions are being written in the Candy Factory (Run) tab."
    if state.runner and state.runner.busy:
        return "An old batch is running."
    if state.trial_job and state.trial_job.busy:
        return "A taste test is running."
    if state.style_job and state.style_job.busy:
        return "The style check is running in the Flavor Profile tab."
    if state.tag_job and state.tag_job.busy:
        return "Tagging is running in the Label Maker (Tags) tab."
    if state.tag_work and state.tag_work.busy:
        return "The tag check is running in the Label Maker (Tags) tab."
    if state.auto_run and state.auto_run.busy:
        return "The Conveyor Belt is running in the Candy Factory tab."
    return None


def project() -> Project:
    if state.project is None:
        raise fail(409, "No dataset is open. Point me at a folder of images in the Pantry tab.")
    return state.project


def image_or_404(image_id: int) -> dict[str, Any]:
    image = project().store.image(image_id)
    if not image:
        raise fail(404, "That image is not in this dataset.")
    return image


def field_names() -> dict[str, str]:
    names = {key: name for key, name, _ in BASE_FIELDS}
    if state.project:
        prefill = get_prefill(state.project.store.settings()["prefill_id"])
        names.update({f["key"]: f["name"] for f in prefill["fields"]})
    return names


def captioner(client: ModelClient, settings: dict[str, Any]) -> Captioner:
    return Captioner(project(), client, settings, build_snapshot(project(), settings), load_wordlists(), state.base_url)


# -- page ------------------------------------------------------------------

@app.get("/")
async def index():
    # Each script address carries a version, so a browser holding last week's copy asks for the new one.
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = re.sub(r'(/static/[\w.-]+\.(?:js|css))"', rf'\1?v={static_version()}"', html)
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/styleguide")
async def styleguide():
    """The style and layout reference: every part of the screens, drawn in both themes."""
    html = (STATIC_DIR / "styleguide.html").read_text(encoding="utf-8")
    html = re.sub(r'(/static/[\w.-]+\.(?:js|css))"', rf'\1?v={static_version()}"', html)
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/health")
async def health():
    return {"status": "ok", "page_version": static_version()}


@app.get("/api/events")
async def events(request: Request):
    queue = state.broadcaster.subscribe()

    async def stream():
        try:
            if state.runner:
                yield f"data: {json.dumps({'type': 'state', **state.runner.status()})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=3)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    # A ping the page can see, so it knows live updates are arriving. When they stop arriving (some
                    # security software holds back a stream like this one), the page asks for progress itself.
                    yield 'data: {"type": "ping"}\n\n'
                if await request.is_disconnected():
                    break
        finally:
            state.broadcaster.unsubscribe(queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# -- connect ---------------------------------------------------------------

def settings_payload(settings: dict[str, Any]) -> dict[str, Any]:
    return {"settings": settings, "backends": BACKENDS, "caps": effective_caps(settings),
            "default_sampling": DEFAULT_SAMPLING}


@app.get("/api/settings")
async def get_settings():
    return settings_payload(load_settings())


@app.put("/api/settings")
async def put_settings(body: dict = Body(...)):
    settings = load_settings()
    connection_changed = any(body.get(k, settings.get(k)) != settings.get(k) for k in ("backend", "base_url"))
    tokenizer_changed = any(body.get(k, settings.get(k)) != settings.get(k) for k in ("tokenizer_path", "tokenizer_repo"))
    for key, value in body.items():
        if key == "model_settings":
            # Only the settings named change, each checked; the rest keep their values.
            settings[key] = recipes.check_model_settings(value or {}, model_settings(settings))
        elif key in settings and key != "caps":
            settings[key] = value
    settings["base_url"] = normalize_base_url(settings["base_url"])
    settings["requests_at_once"] = requests_at_once(settings)
    if connection_changed:
        settings["caps"] = {}  # what one server supports says nothing about another
    save_settings(settings)
    if tokenizer_changed:
        tokens.reset()
        if state.project:
            state.project._token_cache.clear()
    return settings_payload(settings)


@app.post("/api/connect/models")
async def connect_models():
    client = ModelClient(load_settings())
    try:
        return {"models": await client.list_models()}
    finally:
        await client.close()


@app.get("/api/probe-image")
async def probe_image():
    import base64
    return Response(base64.b64decode(tiny_test_image().split(",", 1)[1]), media_type="image/jpeg")


@app.post("/api/connect/test")
async def connect_test():
    settings = load_settings()
    result = await test_connection(settings, f"{state.base_url}/api/probe-image")
    if result["ok"]:
        settings["caps"] = result["caps"]
        if not settings.get("model") and result["models"]:
            settings["model"] = result["models"][0]
        save_settings(settings)
    return {**result, **settings_payload(settings)}


@app.get("/api/tokenizer")
async def tokenizer_status():
    return await asyncio.to_thread(tokens.status, load_settings())


# -- prefills, presets, word lists -----------------------------------------

@app.get("/api/prefills")
async def get_prefills():
    return {"prefills": load_prefills(), "presets": load_presets(), "wordlists": load_wordlists()}


@app.put("/api/prefills/{prefill_id}")
async def put_prefill(prefill_id: str, body: dict = Body(...)):
    keys = [f.get("key") for f in body.get("fields") or []]
    if not keys or any(not re.fullmatch(r"[a-z][a-z0-9_]*", k or "") for k in keys) or len(set(keys)) != len(keys):
        raise fail(422, "Every field needs its own key made of lowercase letters, digits or underscores.")
    prefills = load_prefills()
    body["id"] = prefill_id
    for index, prefill in enumerate(prefills):
        if prefill["id"] == prefill_id:
            body["builtin"] = prefill.get("builtin", False)
            prefills[index] = body
            break
    else:
        prefills.append(body)
    save_prefills(prefills)
    return {"prefills": prefills}


@app.post("/api/prefills/{prefill_id}/duplicate")
async def duplicate_prefill(prefill_id: str, body: dict = Body(...)):
    prefills = load_prefills()
    source = copy.deepcopy(get_prefill(prefill_id, prefills))
    name = (body.get("name") or f"{source['name']} copy").strip()
    new_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "variant"
    while any(p["id"] == new_id for p in prefills):
        new_id += "-2"
    source.update(id=new_id, name=name, builtin=False)
    prefills.append(source)
    save_prefills(prefills)
    return {"prefills": prefills, "id": new_id}


@app.post("/api/prefills/{prefill_id}/reset")
async def reset_prefill(prefill_id: str, body: dict = Body(default={})):
    default = default_prefill(prefill_id)
    if default is None:
        raise fail(404, "Only the Style, Character and Concept prefills have defaults to reset to.")
    current = get_prefill(prefill_id)
    if body.get("keep_lengths", True):
        # A reset is for getting the latest wording; the word range and preset you chose stay.
        for key in ("min_words", "max_words", "preset"):
            default[key] = current.get(key, default[key])
    prefills = [default if p["id"] == prefill_id else p for p in load_prefills()]
    save_prefills(prefills)
    return {"prefills": prefills}


@app.delete("/api/prefills/{prefill_id}")
async def delete_prefill(prefill_id: str):
    prefills = load_prefills()
    if get_prefill(prefill_id, prefills).get("builtin"):
        raise fail(409, "The built-in prefills can be reset but not deleted.")
    prefills = [p for p in prefills if p["id"] != prefill_id]
    save_prefills(prefills)
    return {"prefills": prefills}


@app.put("/api/wordlists/jars/{jar_id}")
async def put_jar(jar_id: str, body: dict = Body(...)):
    """Change one Leave-Out Jar (its tags, its caption words), or put it back as it came with "reset"."""
    try:
        lists = edit_jar(load_wordlists(), jar_id, body)
    except KeyError:
        raise fail(404, "That Leave-Out Jar is gone. Reload the page.")
    save_wordlists(lists)
    return {"wordlists": load_wordlists(), "jars": jar_view(lists)}


def jar_view(lists: dict[str, Any]) -> list[dict[str, Any]]:
    """Each Leave-Out Jar as Recipe Box shows it: its own tags and words, the tag groups it also takes in, and
    whether it differs from how it came."""
    groups = (lists.get("tag_map") or {}).get("tag_groups") or []
    defaults = {j["id"]: j for j in DEFAULT_WORDLISTS["leave_out"]}
    out = []
    for jar in lists.get("leave_out") or []:
        default = defaults.get(jar.get("id"))
        out.append({**jar, "builtin": default is not None,
                    "changed": default is not None and any(jar.get(k) != default.get(k) for k in ("tags", "phrases", "name", "why")),
                    "group_tags": [p for name in jar.get("tag_groups") or [] for g in groups if g.get("field") == name for p in g.get("patterns") or []],
                    "starts": "every dataset" if jar.get("on") == "all" else "no dataset" if not jar.get("on") else
                              ", ".join(str(x) for x in jar.get("on")) + " datasets"})
    return out


@app.get("/api/wordlists/jars")
async def get_jars():
    return {"jars": jar_view(load_wordlists())}


@app.put("/api/presets")
async def put_presets(body: dict = Body(...)):
    save_presets(body.get("presets") or [])
    return {"presets": load_presets()}


@app.put("/api/wordlists")
async def put_wordlists(body: dict = Body(...)):
    if body.get("reset"):
        save_wordlists(copy.deepcopy(DEFAULT_WORDLISTS))
    else:
        lists = body.get("wordlists")
        if not isinstance(lists, dict) or "categories" not in lists or "tag_map" not in lists:
            raise fail(422, "Word lists need a \"categories\" part and a \"tag_map\" part.")
        save_wordlists(lists)
    return {"wordlists": load_wordlists()}


@app.get("/api/share/export")
async def share_export():
    payload = {"candycaption": 1, "prefills": load_prefills(), "presets": [p for p in load_presets() if not p.get("builtin")],
               "wordlists": load_wordlists()}
    return Response(json.dumps(payload, indent=2, ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="candycaption-recipes.json"'})


@app.post("/api/share/import")
async def share_import(body: dict = Body(...)):
    if "prefills" not in body and "presets" not in body and "wordlists" not in body:
        raise fail(422, "That file has no prefills, presets or word lists in it.")
    if body.get("prefills"):
        merged = {p["id"]: p for p in load_prefills()}
        for prefill in body["prefills"]:
            if isinstance(prefill, dict) and prefill.get("id") and prefill.get("fields"):
                prefill["builtin"] = merged.get(prefill["id"], {}).get("builtin", False)
                merged[prefill["id"]] = prefill
        save_prefills(list(merged.values()))
    if body.get("presets"):
        names = {p["name"] for p in body["presets"]}
        save_presets([p for p in load_presets() if p["name"] not in names] + body["presets"])
    if isinstance(body.get("wordlists"), dict) and "categories" in body["wordlists"]:
        save_wordlists(body["wordlists"])
    return await get_prefills()


# -- dataset ---------------------------------------------------------------

def _tag_changes(image: dict[str, Any]) -> dict[str, Any] | None:
    """What the model did to this image's tags, when it did anything worth showing."""
    record = image.get("tagging") or {}
    if not (record.get("removed") or record.get("replaced") or record.get("added") or record.get("refused")):
        return None
    return {"removed": record.get("removed") or [], "replaced": record.get("replaced") or [],
            "added": record.get("added") or [], "refused": record.get("refused") or ""}


def dataset_payload() -> dict[str, Any]:
    if state.project is None:
        return {"open": False, "recent": load_settings().get("recent", [])}
    proj, settings = state.project, load_settings()
    images, summary = [], {key: 0 for key in HEALTH_CHECKS}
    pins = proj.store.testset()
    all_images = proj.store.images()
    proj.refresh_expectations(all_images)
    for image in all_images:
        badges = proj.health(image, settings)
        for check in {b["check"] for b in badges}:
            summary[check] += 1
        images.append({
            "id": image["id"], "rel": image["rel"], "width": image["width"], "height": image["height"],
            # Changes whenever the file does; the page puts it in every picture address.
            "v": f"{int(image['mtime'] or 0)}-{image['size'] or 0}",
            "status": image["status"], "has_caption": proj.has_caption(image), "has_tags": proj.tags_path(image).exists(),
            "health": badges, "note": image.get("note") or "", "pinned": image["id"] in pins, "reviewed": bool(image["reviewed"]),
            "tagging": _tag_changes(image),
        })
    return {
        "open": True, "id": proj.id, "folder": str(proj.folder), "settings": proj.store.settings(), "images": images,
        "health_summary": summary, "health_checks": {k: {"name": v[0], "candy": v[1], "why": v[2]} for k, v in HEALTH_CHECKS.items()},
        "tokenizer": tokens.status(settings), "token_limit": settings.get("token_limit", 512),
        "captioned": sum(1 for i in images if i["has_caption"]), "recent": settings.get("recent", []),
        "tagged": sum(1 for i in images if i["has_tags"]),
        "tags_changed": sum(1 for i in all_images if any((i.get("tagging") or {}).get(k) for k in ("removed", "replaced", "added"))),
        "auto": auto_settings(proj.store.settings()),
        "tags_unchecked": sum(1 for i in all_images if proj.tags_path(i).exists() and not (i.get("tagging") or {}).get("checked_by")),
        "opening": proj.opening(),
        "opening_missing": sum(1 for i in all_images if proj.has_caption(i) and proj.opening() and not proj.read_caption(i).startswith(proj.opening())),
        "tags_unscored": sum(1 for i in all_images if proj.tags_path(i).exists() and not (i.get("tagging") or {}).get("scores")),
        "tags_locked": bool(proj.store.settings().get("tags_locked")),
        "tags_stale": sum(1 for i in all_images if (i.get("tagging") or {}).get("stale")),
        "report": auto_report(proj),
        "auto_run": state.auto_run.status() if state.auto_run else None,
        "tagger": tagger.status(settings),
        "tag_job": state.tag_job.status() if state.tag_job else None,
    }


@app.get("/api/dataset")
async def get_dataset():
    return await asyncio.to_thread(dataset_payload)


@app.post("/api/dataset/open")
async def open_dataset(body: dict = Body(...)):
    if (running := something_running()):
        raise fail(409, f"{running} Wait for it to finish before opening another dataset.")
    folder = (body.get("path") or "").strip().strip('"')
    if not folder:
        raise fail(422, "Type or paste the path of a folder of images.")
    try:
        proj = Project(folder)
    except FileNotFoundError as exc:
        raise fail(404, str(exc))
    await asyncio.to_thread(proj.scan)
    if state.project:
        state.project.store.close()
    state.project = proj
    state.runner = Runner(proj, load_settings(), publish=state.broadcaster.publish, image_base_url=state.base_url)
    state.style_job = None
    state.tag_job = None
    state.tag_work = None
    state.factory = None
    state.auto_run = None
    settings = load_settings()
    settings["recent"] = ([str(proj.folder)] + [r for r in settings.get("recent", []) if r != str(proj.folder)])[:5]
    save_settings(settings)
    return await asyncio.to_thread(dataset_payload)


@app.post("/api/dataset/rescan")
async def rescan_dataset():
    await asyncio.to_thread(project().scan)
    return await asyncio.to_thread(dataset_payload)


@app.put("/api/dataset/settings")
async def put_dataset_settings(body: dict = Body(...)):
    proj = project()
    settings = proj.store.settings()
    rescan = body.get("recursive", settings["recursive"]) != settings["recursive"]
    for key, value in body.items():
        if key in ("sampling", "auto", "leave_out") and isinstance(value, dict):
            settings[key] = {**(settings.get(key) or {}), **value}
        elif key in settings:
            settings[key] = value
    settings["parallel"] = max(1, min(8, int(settings["parallel"])))
    proj.store.save_settings(settings)
    if rescan:
        await asyncio.to_thread(proj.scan)
    return {"settings": settings}


@app.post("/api/dataset/fix")
async def fix_images(body: dict = Body(...)):
    proj, settings = project(), load_settings()
    kind = body.get("kind")
    if kind not in ("sideways", "transparency"):
        raise fail(422, "Only sideways and transparency have a one-click fix.")
    if body.get("id") is not None:
        targets = [image_or_404(int(body["id"]))]
    else:
        targets = [i for i in proj.store.images() if any(b["check"] == kind for b in proj.health(i, settings))]
    fixed, errors = 0, []
    for image in targets:
        try:
            await asyncio.to_thread(proj.fix, image, kind)
            fixed += 1
        except Exception as exc:
            errors.append(f"{image['rel']}: {exc}")
    _clear_thumbs(proj)
    return {"fixed": fixed, "errors": errors, "backup": str(data_dir() / "backups" / proj.id)}


@app.get("/api/browse")
async def browse(path: str = "", roots: bool = False):
    """Folders under a path, for the folder picker."""
    start = load_settings().get("start_folder") or ""
    if not path and not roots and start and Path(start).is_dir():
        path = start
    if not path:
        places = [str(Path.home())]
        if os.name == "nt":
            places += [f"{letter}:\\" for letter in string.ascii_uppercase if Path(f"{letter}:\\").exists()]
        else:
            places.append("/")
        return {"path": "", "parent": None, "start_folder": start, "folders": [{"name": r, "path": r} for r in places]}
    here = Path(path).expanduser()
    if not here.is_dir():
        raise fail(404, f"{here} is not a folder.")
    folders = []
    try:
        for child in sorted(here.iterdir(), key=lambda p: natural_key(p.name)):
            if child.is_dir() and not child.name.startswith((".", "$")):
                folders.append({"name": child.name, "path": str(child)})
    except PermissionError:
        pass
    parent = str(here.parent) if here.parent != here else ""
    return {"path": str(here), "parent": parent, "start_folder": start, "folders": folders}


def _thumb_dir(proj: Project) -> Path:
    path = data_dir() / "thumbs" / proj.id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _clear_thumbs(proj: Project) -> None:
    for thumb in _thumb_dir(proj).glob("*.jpg"):
        thumb.unlink(missing_ok=True)


def _thumb(proj: Project, image: dict[str, Any], side: int = 360) -> bytes:
    """A small copy of the image, kept in the app's data folder. `side` 360 for thumbnails, 900 for the large list."""
    cached = _thumb_dir(proj) / f"{image['id']}-{int(image['mtime'] or 0)}-{image['size'] or 0}{'' if side == 360 else f'-{side}'}.jpg"
    if cached.exists():
        return cached.read_bytes()
    with Image.open(proj.path(image)) as opened:
        img = upright_filled(opened, proj.store.settings().get("background", "#ffffff"))
    img.thumbnail((side, side), Image.LANCZOS)
    buffer = io.BytesIO()
    img.save(buffer, "JPEG", quality=85)
    cached.write_bytes(buffer.getvalue())
    return buffer.getvalue()


@app.get("/api/image/{image_id}")
async def get_image(image_id: int, request: Request, size: str = "thumb"):
    proj = project()
    image = image_or_404(image_id)
    ds = proj.store.settings()
    # Image numbers start again in every dataset and a file can be replaced under the same name, so the
    # browser must check back each time; the tag changes whenever the dataset or the file does.
    etag = f'"{proj.id}-{image_id}-{int(image["mtime"] or 0)}-{image["size"] or 0}-{size}-{ds["background"]}-{ds["sampling"].get("long_side")}"'
    headers = {"Cache-Control": "no-cache", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    try:
        if size == "full":
            return FileResponse(proj.path(image), headers={"Cache-Control": "no-store"})
        if size == "prepared":
            data = await asyncio.to_thread(prepare_bytes, proj.path(image), int(ds["sampling"].get("long_side", 1536)), ds["background"])
        elif size == "preview":
            data = await asyncio.to_thread(_thumb, proj, image, 900)
        else:
            data = await asyncio.to_thread(_thumb, proj, image)
    except Exception:
        raise fail(415, "This image cannot be read.")
    return Response(data, media_type="image/jpeg", headers=headers)


# -- run -------------------------------------------------------------------

def runner() -> Runner:
    project()
    assert state.runner is not None
    return state.runner


@app.get("/api/run")
async def run_status():
    if state.runner is None:
        return {"state": "idle", "model": None, "verifier_model": None, "total": 0, "done": 0, "failed": 0, "skipped": 0, "in_flight": [], "recent": [], "message": ""}
    return state.runner.status()


@app.post("/api/run/start")
async def run_start(body: dict = Body(default={})):
    run = runner()
    settings = load_settings()
    if not settings.get("model"):
        raise fail(409, "No model is chosen. Pick one in the Candy Shop tab first.")
    if (running := something_running()):
        raise fail(409, f"{running} Wait for it to finish first.")
    run.app = settings
    ids = body.get("image_ids")
    run.start(mode=body.get("mode", "caption"), image_ids=set(ids) if ids else None,
              extra=body.get("extra") or None, resume=bool(body.get("resume")))
    await asyncio.sleep(0)
    return run.status()


@app.post("/api/run/{action}")
async def run_control(action: str):
    run = runner()
    if action == "pause":
        run.pause()
    elif action == "resume":
        run.resume()
    elif action == "stop":
        run.stop()
    elif action == "forget":
        project().store.set_meta("open_run", None)
    else:
        raise fail(404, "Unknown run control.")
    return run.status()


# -- review ----------------------------------------------------------------

def review_row(proj: Project, image: dict[str, Any], settings: dict[str, Any], names: dict[str, str],
               detail: bool = False) -> dict[str, Any]:
    caption, tags = proj.read_caption(image), proj.read_tags(image)
    score, reasons = combine(image["signals"] or {}, settings.get("score_weights") or {})
    for reason in reasons:
        reason["field_name"] = names.get(reason["field"]) if reason["field"] else None
    row = {
        "id": image["id"], "rel": image["rel"], "caption": caption, "tags": tags, "score": score, "reasons": reasons,
        "reviewed": bool(image["reviewed"]), "auto_approved": image["reviewed"] == 2,
        "auto": (image["signals"] or {}).get("auto") or None,
        "status": image["status"], "error": image["error"],
        "words": len(caption.split()), "tokens": proj.token_count(image, settings, tags, caption),
        "fields": image["fields"], "note": image.get("note") or "", "tagging": image.get("tagging") or None,
        # Things the tagger named that the caption and fields do not seem to mention.
        "unmentioned": unmentioned_tags(
            parse_tags(tags), caption + " " + " ".join(str(v) for v in (image["fields"] or {}).values()),
            {t.replace(" ", "_").lower() for t in tagger.tag_rules(proj.store.settings())[0]}
            | set((load_wordlists()["tag_map"].get("absence_skip") or [])) | {"solo"}) if tags and caption else [],
    }
    if detail:
        snapshot = proj.store.snapshot(image["snapshot_id"])
        prefill = (snapshot or {}).get("prefill") or get_prefill(proj.store.settings()["prefill_id"])
        row.update(
            field_defs=prefill["fields"], signals=image["signals"], history=proj.store.history(image["id"]),
            health=proj.health(image, settings), width=image["width"], height=image["height"],
            snapshot={"prefill": prefill["name"], "model": (snapshot or {}).get("model"),
                      "verifier_model": (snapshot or {}).get("verifier_model"), "preset": (snapshot or {}).get("preset"),
                      "extra_instructions": (snapshot or {}).get("extra_instructions", "")} if snapshot else None,
            token_limit=settings.get("token_limit", 512), tokenizer=tokens.status(settings),
        )
    return row


@app.get("/api/review")
async def review_list(q: str = "", sort: str = "name"):
    proj, settings, names = project(), load_settings(), field_names()
    try:
        matches = compile_filter(q)
    except FilterError as exc:
        raise fail(422, str(exc))

    def build() -> dict[str, Any]:
        rows, totals = [], {"done": 0, "reviewed": 0, "flagged": 0, "failed": 0}
        show_reviewed = "reviewed:" in q.lower()
        show_all = "status:" in q.lower()
        want_health = "health:" in q.lower()
        for image in proj.store.images():
            has_caption = proj.has_caption(image)
            if image["status"] == "failed" and has_caption:
                # A description exists on disk, and the files are the source of truth.
                proj.store.update_image(image["id"], status="done", error=None)
                image.update(status="done", error=None)
            if image["status"] == "failed":
                totals["failed"] += 1
            if not has_caption and not (show_all or image["status"] == "failed"):
                continue
            row = review_row(proj, image, settings, names)
            if want_health:
                row["health"] = proj.health(image, settings)      # only worked out when a filter asks for it
            if has_caption:
                totals["done"] += 1
                totals["reviewed"] += row["reviewed"]
                totals["flagged"] += bool(row["reasons"]) and not row["reviewed"]
            try:
                if not matches(row):
                    continue
            except FilterError:
                continue
            if row["reviewed"] and not show_reviewed:
                continue
            row.pop("fields")
            row.pop("tags")
            row.pop("health", None)
            rows.append(row)
        if sort == "name":
            rows.sort(key=lambda r: natural_key(r["rel"]))
        else:
            rows.sort(key=lambda r: (r["status"] != "failed", -r["score"], natural_key(r["rel"])))
        return {"rows": rows, "totals": totals}

    return await asyncio.to_thread(build)


@app.get("/api/review/{image_id}")
async def review_detail(image_id: int):
    return review_row(project(), image_or_404(image_id), load_settings(), field_names(), detail=True)


def _rescore(proj: Project, image: dict[str, Any], settings: dict[str, Any], signals: dict[str, Any], **extra: Any) -> None:
    proj.store.update_image(image["id"], signals=signals, score=combine(signals, settings.get("score_weights") or {})[0], **extra)


@app.put("/api/review/{image_id}/caption")
async def edit_caption(image_id: int, body: dict = Body(...)):
    proj = project()
    image = image_or_404(image_id)
    text = " ".join((body.get("text") or "").split())
    if not text:
        raise fail(422, "A caption cannot be empty. Delete the file by hand if you really want none.")
    proj.write_caption(image, text, "edited by hand")
    if image["status"] != "done":
        proj.store.update_image(image_id, status="done", error=None)
    return await review_detail(image_id)


@app.put("/api/review/{image_id}/tags")
async def edit_tags(image_id: int, body: dict = Body(...)):
    proj, settings = project(), load_settings()
    image = image_or_404(image_id)
    before = {t.lower() for t in tagger.split_tags(proj.read_tags(image))}
    proj.write_tags(image, body.get("text") or "", "edited by hand")
    # A tag typed in by a person is remembered as such: the captioner is shown it without a tagger percentage.
    now = tagger.split_tags(body.get("text") or "")
    record = dict(image.get("tagging") or {})
    kept = [t for t in record.get("by_hand") or [] if t.lower() in {n.lower() for n in now}]
    record["by_hand"] = kept + [t for t in now if t.lower() not in before and t.lower() not in {k.lower() for k in kept}]
    proj.store.update_image(image_id, tagging=record)
    image = proj.store.image(image_id)
    if image["fields"]:
        cap = Captioner(proj, None, settings, build_snapshot(proj, settings), load_wordlists())  # type: ignore[arg-type]
        _rescore(proj, image, settings, cap.signals_for(image, image["fields"], None, None, image["signals"]))
    return await review_detail(image_id)


@app.post("/api/review/{image_id}/tags/undo")
async def undo_tag_change(image_id: int, body: dict = Body(...)):
    """Put back a tag the model struck, or the original of one it corrected."""
    proj, settings = project(), load_settings()
    tagger.undo_change(proj, image_or_404(image_id), str(body.get("tag") or ""))
    await asyncio.to_thread(refresh_tag_signals, proj, settings, load_wordlists())
    return await review_detail(image_id)


@app.post("/api/tagger/run")
async def tagger_run(body: dict = Body(default={})):
    """Tag the images, let the model check the tags, or both. scope: missing, all, or none (check only)."""
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    scope = body.get("scope") if body.get("scope") in ("missing", "all", "none", "scores") else "missing"
    check = bool(body.get("check"))
    if scope == "none" and not check:
        raise fail(400, "Nothing to do: choose to tag images, to check tags, or both.")
    if check and not settings.get("model"):
        raise fail(400, "Pick a Captioner model in the Candy Shop tab first. It is the model that checks the tags.")
    state.tag_job = tagger.TagJob(proj, settings, state.broadcaster.publish)
    state.tag_job.start(scope=scope, check=check)
    await asyncio.sleep(0)
    return state.tag_job.status()


def auto_report(proj: Project) -> dict[str, int]:
    """Where the dataset stands after a run: how much settled itself, and how much is waiting for a person."""
    images = proj.store.images()
    done = [i for i in images if i["status"] == "done" and proj.has_caption(i)]
    auto = [(i["signals"] or {}).get("auto") or {} for i in done]
    return {
        "images": len(images), "captioned": len(done),
        "auto_approved": sum(1 for i in done if i["reviewed"] == 2),
        "approved_by_you": sum(1 for i in done if i["reviewed"] == 1),
        "need_you": sum(1 for i in done if not i["reviewed"]),
        "repaired": sum(1 for a in auto if a.get("repaired")),
        "sentences_removed": sum(len(a.get("removed") or []) for a in auto),
        "failed": sum(1 for i in images if i["status"] == "failed"),
    }


class AutoRun:
    """Run everything: tag what has no tags and check them, then caption with the dataset's stages."""

    def __init__(self, proj: Project):
        self.proj = proj
        self.state, self.stage, self.message = "idle", "", ""
        self._task: asyncio.Task | None = None
        self._stop = False

    @property
    def busy(self) -> bool:
        return self.state == "running"

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "stage": self.stage, "message": self.message}

    def _tell(self) -> None:
        state.broadcaster.publish({"type": "auto_run", **self.status()})

    def start(self) -> None:
        self.state, self._stop = "running", False
        self._task = asyncio.create_task(self._run())

    async def wait(self) -> None:
        if self._task:
            await self._task

    def stop(self) -> None:
        self._stop = True
        if state.tag_job and state.tag_job.busy:
            state.tag_job.stop()
        if state.runner and state.runner.busy:
            state.runner.stop()

    async def _run(self) -> None:
        proj, settings = self.proj, load_settings()
        try:
            self.stage = "tags"
            self._tell()
            state.tag_job = tagger.TagJob(proj, settings, state.broadcaster.publish)
            state.tag_job.start(scope="missing", check=True)
            await state.tag_job.wait()
            if state.tag_job.state == "failed":
                # Tags help the captions but are not needed for them. Say so and carry on.
                self.message = f"Tagging did not finish ({state.tag_job.message}) Captioning went ahead without it. "
            if not self._stop:
                self.stage = "captions"
                self._tell()
                run = state.runner
                assert run is not None
                run.app = settings
                run.start(mode="caption")
                await run.wait()
                if run.state == "paused":
                    self.state, self.message = "failed", self.message + run.message
                    return
            report = auto_report(proj)
            self.state = "stopped" if self._stop else "done"
            self.message += ("Stopped. " if self._stop else "") + (
                f"{report['captioned']} of {report['images']} captioned: {report['auto_approved']} approved by the autopilot, "
                f"{report['need_you']} waiting for you" + (f", {report['failed']} failed" if report["failed"] else "") + ".")
        except Exception as exc:  # noqa: BLE001
            self.state, self.message = "failed", f"The run stopped on an unexpected error ({type(exc).__name__}: {exc})."
        finally:
            self.stage = ""
            self._tell()


@app.post("/api/autopilot/start")
async def autopilot_start():
    proj, settings = project(), load_settings()
    if not settings.get("model"):
        raise fail(409, "No model is chosen. Pick one in the Candy Shop tab first.")
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    state.auto_run = AutoRun(proj)
    state.auto_run.start()
    await asyncio.sleep(0)
    return state.auto_run.status()


@app.post("/api/autopilot/stop")
async def autopilot_stop():
    if state.auto_run:
        state.auto_run.stop()
    return state.auto_run.status() if state.auto_run else {"state": "idle"}


@app.post("/api/opening/apply")
async def opening_apply():
    """Put the dataset's caption opening on every description that exists, replacing an earlier opening."""
    proj = project()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    changed = await asyncio.to_thread(proj.apply_opening)
    return {"changed": changed, "opening": proj.opening()}


SUGGEST_SYSTEM = (
    "You are given style notes written about many images that belong to one training set. Find what most of "
    "the notes agree on about the style and the medium, and ignore what only a few say. Reply with one JSON object:\n"
    "- \"descriptors\": two to four short phrases of one to three plain lowercase words each, for the look the "
    "set shares (for example \"painterly\", \"soft shading\", \"flat colors\"). No subject matter, no artist "
    "names, no quality words such as \"beautiful\".\n"
    "- \"tags\": up to six Danbooru-style tags that say the same things (for example \"watercolor (medium)\", "
    "\"flat color\", \"sketch\"). Only tags you are confident exist."
)
SUGGEST_SCHEMA = {
    "type": "object",
    "properties": {"descriptors": {"type": "array", "items": {"type": "string"}},
                   "tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["descriptors", "tags"], "additionalProperties": False,
}
SUGGEST_MIN = 5


@app.post("/api/opening/suggest")
async def opening_suggest():
    """Have the model propose style words for the caption opening, from this dataset's own style notes.

    Nothing is changed. The proposal comes back for the user to edit, accept or ignore.
    """
    proj, settings = project(), load_settings()
    if not settings.get("model"):
        raise fail(400, "Pick a Captioner model in the Candy Shop tab first.")
    notes = [str((i.get("fields") or {}).get("style") or "").strip() for i in proj.store.images()]
    notes = [n[:240] for n in notes if n and n.lower().strip(". ") not in ("none", "n/a")]
    if len(notes) < SUGGEST_MIN:
        raise fail(400, f"This needs the Style and medium notes of at least {SUGGEST_MIN} captioned images, and "
                        f"there are {len(notes)}. Caption the dataset first; the notes are written during captioning.")
    step = max(1, len(notes) // 80)
    sample = notes[::step][:80]
    snapshot = build_snapshot(proj, settings)
    client = ModelClient(settings)
    try:
        reply = await client.complete(
            snapshot["model"],
            [{"role": "system", "content": SUGGEST_SYSTEM},
             {"role": "user", "content": "\n".join(f"- {n}" for n in sample)}],
            sampling={**snapshot["sampling"], "temperature": 0.0}, max_tokens=200, schema=("opening_suggestion", SUGGEST_SCHEMA))
        start, end = reply.text.find("{"), reply.text.rfind("}")
        data = json.loads(reply.text[start:end + 1])
    except ModelServerError as exc:
        raise fail(502, str(exc)) from exc
    except ValueError as exc:
        raise fail(502, "The model's suggestion could not be read. Try again.") from exc
    finally:
        await client.close()
    words = [" ".join(str(d).lower().split()).strip(" .,") for d in (data.get("descriptors") or [])]
    words = [w for w in dict.fromkeys(words) if w and len(w.split()) <= 4][:4]
    if not words:
        raise fail(502, "The model found nothing the style notes agree on.")
    known = await asyncio.to_thread(tagger.known_tags, settings)
    asked = [tagger.tidy(" ".join(str(t).lower().split())) for t in (data.get("tags") or [])]
    asked = [t for t in dict.fromkeys(asked) if t][:6]
    trigger = (proj.store.settings().get("trigger") or "").strip()
    phrase = ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]
    return {
        "opening": f"{trigger}, {phrase}" if trigger else phrase, "descriptors": words,
        # Only tags the tagger knows are offered as real tags; the rest are shown as not found.
        "tags": [t for t in asked if known is None or t in known],
        "unknown_tags": [t for t in asked if known is not None and t not in known],
        "tags_checked": known is not None, "based_on": len(notes), "sampled": len(sample),
    }


@app.post("/api/tagger/apply")
async def tagger_apply():
    """Bring the existing tag files in line with this dataset's "always first" and "never write" lists."""
    proj = project()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    if proj.store.settings().get("tags_locked"):
        raise fail(409, "This dataset's tag files are locked, so the lists were not applied. Untick \"Lock the tag files "
                        "that are already here\" on the Label Maker card first.")
    changed = await asyncio.to_thread(tagger.apply_rules, proj)
    if changed:
        await asyncio.to_thread(refresh_tag_signals, proj, load_settings(), load_wordlists())
    return {"changed": changed}


@app.post("/api/tagger/stop")
async def tagger_stop():
    if state.tag_job:
        state.tag_job.stop()
    return state.tag_job.status() if state.tag_job else {"state": "idle"}


@app.put("/api/review/{image_id}/fields")
async def edit_fields(image_id: int, body: dict = Body(...)):
    """Editing a field recomposes the description."""
    proj, settings = project(), load_settings()
    image = image_or_404(image_id)
    old = image["fields"] or {}
    fields = {**old, **{k: str(v).strip() or "none" for k, v in (body.get("fields") or {}).items()}}
    changed = {k for k in fields if fields[k] != old.get(k)}
    if not changed:
        return await review_detail(image_id)
    signals = image["signals"] or {}
    checks = signals.get("checks") or {}
    if checks.get("values"):
        # A check answered a claim that no longer stands.
        checks["values"] = {k: v for k, v in checks["values"].items() if k not in changed}
        checks["items"] = [i for i in checks.get("items", []) if i["field"] not in changed]
    image["signals"] = signals
    proj.store.add_history(image_id, "fields", json.dumps(old, ensure_ascii=False), "edited by hand")
    client = ModelClient(settings)
    try:
        await captioner(client, settings).recompose(image, fields, reason="field edited by hand")
    finally:
        await client.close()
    return await review_detail(image_id)


@app.post("/api/review/{image_id}/approve")
async def approve(image_id: int, body: dict = Body(default={})):
    image_or_404(image_id)
    project().store.update_image(image_id, reviewed=int(body.get("reviewed", True)))
    return {"ok": True}


@app.put("/api/image/{image_id}/note")
async def set_note(image_id: int, body: dict = Body(...)):
    """What you know about one image. It is told to the model as fact the next time the image is captioned."""
    image_or_404(image_id)
    note = " ".join((body.get("text") or "").split())
    project().store.update_image(image_id, note=note)
    return {"note": note}


@app.post("/api/review/{image_id}/regenerate")
async def regenerate(image_id: int, body: dict = Body(default={})):
    run = runner()
    image_or_404(image_id)
    if (running := something_running()):
        raise fail(409, f"{running} Regenerate once it has finished.")
    run.app = load_settings()
    # The note is kept with the image; sending an empty one clears it.
    note = " ".join((body.get("extra") or "").split())
    project().store.update_image(image_id, note=note)
    run.start(image_ids={image_id})
    await run.wait()
    image = image_or_404(image_id)
    if image["status"] == "failed":
        raise fail(422, image["error"] or "The image could not be captioned.")
    if run.state == "paused":
        raise fail(502, run.message)
    return await review_detail(image_id)


@app.post("/api/review/{image_id}/chat")
async def review_chat(image_id: int, body: dict = Body(...)):
    """One turn of review chat. The conversation lives in the browser and is gone when the chat closes."""
    settings = load_settings()
    image = image_or_404(image_id)
    if not image["fields"]:
        raise fail(409, "This image has no stored fields yet. Regenerate it first.")
    client = ModelClient(settings)
    try:
        return await captioner(client, settings).chat(image, image["fields"], project().read_caption(image), body.get("messages") or [])
    finally:
        await client.close()


@app.post("/api/review/{image_id}/chat/accept")
async def chat_accept(image_id: int, body: dict = Body(...)):
    """Save the corrected fields and caption, then rerun this image's field checks."""
    proj, settings = project(), load_settings()
    image = image_or_404(image_id)
    fields, caption = body.get("fields"), " ".join((body.get("caption") or "").split())
    if not isinstance(fields, dict) or not caption:
        raise fail(422, "There is no proposed correction to accept.")
    proj.store.add_history(image_id, "fields", json.dumps(image["fields"] or {}, ensure_ascii=False), "review chat")
    proj.write_caption(image, caption, "review chat")
    client = ModelClient(settings)
    try:
        cap = captioner(client, settings)
        checks = None
        if proj.store.settings().get("field_checks") != "off":
            try:
                checks = await cap.check(await asyncio.to_thread(cap.image_url, image), fields)
            except ModelServerError:
                checks = None
        signals = cap.signals_for(image, fields, None, checks, image["signals"])
        if checks is None:
            signals["checks"] = {"available": False, "items": [], "values": {}}
        _rescore(proj, image, settings, signals, fields=fields, caption=caption)
    finally:
        await client.close()
    return await review_detail(image_id)


@app.post("/api/rules/promote")
async def promote_rule(body: dict = Body(...)):
    """Turn a correction into a dataset rule. This is the only way information moves between images."""
    proj = project()
    line = " ".join((body.get("line") or "").split())
    if not line:
        raise fail(422, "Write the rule first.")
    settings = proj.store.settings()
    lines = [l for l in settings["extra_instructions"].splitlines() if l.strip()]
    if line not in lines:
        lines.append(line)
    settings["extra_instructions"] = "\n".join(lines)
    proj.store.save_settings(settings)
    return {"settings": settings}


@app.post("/api/rules/matches")
async def rule_matches(body: dict = Body(...)):
    word = (body.get("word") or "").strip()
    if not word:
        return {"matches": []}
    pattern = re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)", re.I)
    matches = []
    for image in project().store.images():
        if any(pattern.search(str(v)) for v in (image["fields"] or {}).values()):
            matches.append({"id": image["id"], "rel": image["rel"]})
    return {"matches": matches}


# -- flavor profile (style) -------------------------------------------------

def _style_payload() -> dict[str, Any]:
    data = flavor.profile(project())
    data["job"] = state.style_job.status() if state.style_job else {"state": "idle", "message": "", "step": "", "done": 0, "total": 0, "steps": 0, "step_number": 0, "step_done": 0, "step_total": 0}
    return data


@app.get("/api/style")
async def style_get():
    return await asyncio.to_thread(_style_payload)


@app.post("/api/style/run")
async def style_run(body: dict = Body(default={})):
    proj, settings = project(), load_settings()
    if not settings.get("model"):
        raise fail(409, "No model is chosen. Pick one in the Candy Shop tab first.")
    if (running := something_running()):
        raise fail(409, f"{running} Wait for it to finish first.")
    if not flavor.profile(proj)["can_run"]:
        raise fail(409, f"A set needs at least {flavor.MIN_SET} images before anything can be called the odd one out, "
                        "unless you mark target images to compare with.")
    state.style_job = flavor.StyleJob(proj, settings, state.broadcaster.publish)
    state.style_job.start(redo=bool(body.get("redo")))
    await asyncio.sleep(0)
    return state.style_job.status()


@app.put("/api/style/{which}")
async def style_choice(which: str, body: dict = Body(...)):
    """Choose which images are checked ("selection") or which show the style you are aiming for ("targets")."""
    if which not in ("selection", "targets"):
        raise fail(404, "Unknown choice.")
    if state.style_job and state.style_job.busy:
        raise fail(409, "The style check is running. Change this once it has finished.")
    flavor.set_choice(project(), f"style_{which}", body.get("ids"))
    return await asyncio.to_thread(_style_payload)


@app.get("/api/similar")
async def similar_get():
    """Pairs of images or captions that are too alike. Measured from the files; no model is used."""
    return await asyncio.to_thread(similar.find, project())


@app.put("/api/similar/fine")
async def similar_fine(body: dict = Body(...)):
    """The user looked at a pair and it is not a problem, so stop listing it."""
    similar.dismiss(project(), int(body["a"]), int(body["b"]))
    return {"ok": True}


@app.delete("/api/similar/fine")
async def similar_restore():
    similar.restore(project())
    return await asyncio.to_thread(similar.find, project())


@app.post("/api/style/explain")
async def style_explain(body: dict = Body(...)):
    settings = load_settings()
    image = image_or_404(int(body["id"]))
    client = ModelClient(settings)
    try:
        return {"why": await flavor.explain_image(project(), settings, image, client)}
    finally:
        await client.close()


@app.post("/api/style/ringer")
async def style_ringer(body: dict = Body(...)):
    """Test the check with an image you know does not belong. It is never added to the dataset."""
    settings = load_settings()
    path = Path((body.get("path") or "").strip().strip('"')).expanduser()
    if not path.is_file():
        raise fail(404, "Type or paste the full path of an image file.")
    client = ModelClient(settings)
    try:
        result = await flavor.ringer(project(), settings, path, client)
    except (OSError, ValueError) as exc:
        raise fail(415, f"That file could not be read as an image ({exc}).")
    finally:
        await client.close()
    return result


# -- find and replace ------------------------------------------------------

def _replace_args(body: dict[str, Any]) -> dict[str, Any]:
    return {"regex": bool(body.get("regex")), "case": bool(body.get("case")), "whole": bool(body.get("whole"))}


@app.post("/api/replace/preview")
async def replace_preview(body: dict = Body(...)):
    try:
        changes = await asyncio.to_thread(project().replace_preview, body.get("find") or "", body.get("replace") or "", **_replace_args(body))
    except re.error as exc:
        raise fail(422, f"That pattern is not valid: {exc}")
    return {"changes": changes}


@app.post("/api/replace/apply")
async def replace_apply(body: dict = Body(...)):
    proj = project()
    try:
        changes = proj.replace_preview(body.get("find") or "", body.get("replace") or "", **_replace_args(body))
    except re.error as exc:
        raise fail(422, f"That pattern is not valid: {exc}")
    only = set(body["ids"]) if body.get("ids") is not None else None
    done = proj.replace_apply(changes, only)
    await asyncio.to_thread(refresh_template, proj, load_settings())
    return {"changed": done}


# -- the Sampler Box: images pinned for tests --------------------------------

@app.post("/api/test/pin")
async def bench_pin(body: dict = Body(...)):
    image_or_404(int(body["id"]))
    project().store.pin(int(body["id"]), bool(body.get("pinned", True)))
    return {"pinned": sorted(project().store.testset())}


# -- recipes and recipe tests (the new design) -----------------------------------

@app.exception_handler(recipes.RecipeError)
async def recipe_error(_: Request, exc: recipes.RecipeError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(trials.TrialError)
async def trial_error(_: Request, exc: trials.TrialError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


def recipes_payload() -> dict[str, Any]:
    settings = load_settings()
    caps = effective_caps(settings)
    sent = set(BACKENDS.get(settings.get("backend"), BACKENDS["other"])["sampling"])
    proj = state.project
    kind = proj.store.settings().get("prefill_id") if proj else None
    return {"recipes": [dict(r, not_ready=recipes.ready(r)) for r in recipes.load_recipes()],
            "kinds": recipes.KINDS, "dataset_kind": kind if kind in recipes.KINDS else None,
            "tag_recipe": recipes.tag_recipe(proj.store.settings())["id"] if proj else None,
            # Which settings this server is sent, and whether the app can switch thinking for each request.
            "sent": sorted(sent), "thinking_control": caps.get("thinking_control"), "backend": settings.get("backend"),
            "model_settings": model_settings(settings)}


@app.get("/api/recipes")
async def recipes_get():
    return recipes_payload()


@app.put("/api/recipes/{recipe_id}")
async def recipes_put(recipe_id: str, body: dict = Body(...)):
    recipes.save_recipe(recipe_id, body)
    return recipes_payload()


@app.post("/api/recipes/{recipe_id}/duplicate")
async def recipes_duplicate(recipe_id: str, body: dict = Body(default={})):
    new = recipes.duplicate_recipe(recipe_id, str(body.get("name") or ""))
    return {"id": new["id"], **recipes_payload()}


@app.post("/api/recipes/{recipe_id}/default")
async def recipes_default(recipe_id: str):
    """Make a recipe the default for its kind of dataset, or the default tag check."""
    recipes.make_default(recipe_id)
    return recipes_payload()


@app.delete("/api/recipes/{recipe_id}")
async def recipes_delete(recipe_id: str):
    recipes.delete_recipe(recipe_id)
    return recipes_payload()


def trials_payload() -> dict[str, Any]:
    proj = project()
    pinned = set(proj.store.testset())
    images = []
    for image in proj.store.images():
        if (image.get("health") or {}).get("unreadable"):
            continue
        images.append({"id": image["id"], "rel": image["rel"], "pinned": image["id"] in pinned,
                       "note": image.get("note") or "", "tags": len(recipes.split_tags(proj.read_tags(image))),
                       "reviewed": bool((image.get("tagcheck") or {}).get("check"))})
    images.sort(key=lambda image: natural_key(image["rel"]))
    listed = []
    for trial in proj.store.trials():
        config = trial["config"]
        listed.append({"id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
                       "count": trial["count"], "model": config.get("model"), "hints": config["hints"],
                       "seeds": config["seeds"], "arms": [arm["name"] for arm in config["arms"]],
                       "images": len(config["image_ids"])})
    job = state.trial_job
    return {"images": images, "trials": listed, "job": job.status() if job else {"state": "idle"}}


@app.get("/api/trials")
async def trials_get():
    return trials_payload()


@app.post("/api/trials/start")
async def trials_start(body: dict = Body(default={})):
    proj, settings = project(), load_settings()
    if (running := something_running()):
        raise fail(409, f"{running} Wait for it to finish first.")
    config = trials.plan(proj, body)
    label = " ".join(str(body.get("label") or "").split()) or time.strftime("Test %Y-%m-%d %H:%M")
    state.trial_job = trials.TrialJob(proj, settings, state.broadcaster.publish, image_base_url=state.base_url)
    trial_id = state.trial_job.start(label, config)
    return {"trial_id": trial_id, **trials_payload()}


@app.get("/api/trials/status")
async def trials_status():
    """Only the running test's progress: what the page asks for when live updates are not reaching it."""
    return state.trial_job.status() if state.trial_job else {"state": "idle"}


@app.post("/api/trials/stop")
async def trials_stop():
    if state.trial_job and state.trial_job.busy:
        state.trial_job.stop()
    return trials_payload()


@app.post("/api/trials/request")
async def trials_request(body: dict = Body(...)):
    image = image_or_404(int(body["id"]))
    recipe = recipes.get_recipe(str(body.get("recipe") or ""))
    return await trials.preview(project(), load_settings(), image, recipe, bool(body.get("hints")), int(body.get("seed") or 1),
                                "reviewed" if body.get("tags") == "reviewed" else "files")


def trial_or_404(trial_id: int) -> dict[str, Any]:
    trial = project().store.trial(trial_id)
    if not trial:
        raise fail(404, "That test is gone.")
    return trial


def banned_words() -> list[str]:
    """The words the code checks flag in a caption: the ones this dataset's ticked Leave-Out Jars keep out."""
    return leave_out_phrases(load_wordlists(), project().store.settings())


# -- Candy Factory (Run): the batch run, step after step (the new design, piece 5) ---------------

@app.exception_handler(factory.FactoryError)
async def factory_error(_: Request, exc: factory.FactoryError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


def factory_payload() -> dict[str, Any]:
    """Where every step stands for this dataset, the captions written so far, and the run's progress."""
    proj, settings = project(), load_settings()
    ds = proj.store.settings()
    rows = factory.rows(proj, banned_words())
    tag_rows = tagcheck.review_rows(proj)
    recipe = factory.caption_recipe(ds)
    kind = factory.dataset_kind(ds)
    written = [r for r in rows if r["caption"]]
    return {
        "kind": kind, "kinds": {k: v for k, v in recipes.KINDS.items() if k},
        "recipe": recipe["id"], "recipe_not_ready": recipes.ready(recipe),
        "recipes": [{"id": r["id"], "name": r["name"], "kind": r["kind"], "default": r["default"] and r["kind"] == kind,
                     "not_ready": recipes.ready(r), "thinking": bool(r["thinking"].get("caption"))}
                    for r in recipes.load_recipes() if r["step"] == "caption"],
        "images": rows,
        "job": state.factory.status() if state.factory else {"state": "idle"},
        "tag_job": state.tag_work.status() if state.tag_work else {"state": "idle"},
        "tagger_job": state.tag_job.status() if state.tag_job else {"state": "idle"},
        "model": settings.get("model") or "", "at_once": requests_at_once(settings),
        "banned": banned_words(),
        "steps": {
            "images": len(rows),
            "hints": sum(1 for r in rows if r["hint"]),
            "tagged": sum(1 for r in tag_rows if r["tags_now"]),
            "checked": sum(1 for r in tag_rows if r["checked"] and not r.get("stale")),
            "to_check": sum(1 for r in tag_rows if r["tags_now"] and (not r["checked"] or r.get("stale"))),
            "notes_waiting": sum(1 for r in tag_rows if r["checked"] and r["notes_state"] in ("unsent", "changed")),
            "need_look": sum(1 for r in tag_rows if r["checked"] and (r["failed"] or r["notes_failed"] or r["unplaced"])),
            "not_saved": sum(1 for r in tag_rows if r["checked"] and not r.get("stale") and not r.get("in_file")),
            "written": len(written),
            "failed": sum(1 for r in rows if r["error"] and not r["caption"]),
            "warned": sum(1 for r in rows if r["error"] and r["caption"]),
            "stale": sum(1 for r in rows if r["stale"]),
            "to_write": sum(1 for r in rows if not r["caption"] or r["error"] or r["stale"]),
            "flagged": sum(1 for r in written if r["flags"]),
            "in_files": sum(1 for r in written if r["file"] == "same"),
        },
        "save": factory.save_plan(proj), "lists_locked": bool(ds.get("tags_locked")),
    }


@app.get("/api/factory")
async def factory_get():
    return await asyncio.to_thread(factory_payload)


@app.get("/api/factory/status")
async def factory_status():
    """Only the progress of the caption run, and of the tag check it can start."""
    return {"job": state.factory.status() if state.factory else {"state": "idle"},
            "tag_job": state.tag_work.status() if state.tag_work else {"state": "idle"}}


@app.put("/api/factory/settings")
async def factory_settings(body: dict = Body(...)):
    """The dataset's kind (Style, Character, Concept) and the caption recipe its run uses ("" for the kind's default)."""
    proj = project()
    ds = proj.store.settings()
    if "kind" in body:
        if body["kind"] not in ("style", "character", "concept"):
            raise fail(422, "The kind is Style, Character or Concept.")
        ds["prefill_id"] = body["kind"]
    if "recipe" in body:
        chosen = str(body["recipe"] or "")
        if chosen and not any(r["id"] == chosen and r["step"] == "caption" for r in recipes.load_recipes()):
            raise fail(422, "That recipe is gone, or it is not a caption recipe.")
        ds["caption_recipe"] = chosen
    proj.store.save_settings(ds)
    return await asyncio.to_thread(factory_payload)


@app.post("/api/factory/start")
async def factory_start(body: dict = Body(default={})):
    """Write the captions: scope "new" (no caption yet, failed or out of date) or "all"."""
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    ids = [int(i) for i in body["ids"]] if isinstance(body.get("ids"), list) else None
    images = await asyncio.to_thread(factory.todo, proj, "all" if body.get("scope") == "all" else "new", ids)
    job = factory.CaptionRun(proj, settings, state.broadcaster.publish, image_base_url=state.base_url)
    job.start(images, factory.caption_recipe(proj.store.settings()))
    state.factory = job
    return await asyncio.to_thread(factory_payload)


@app.post("/api/factory/save")
async def factory_save(body: dict = Body(default={})):
    """Piece 4: write the captions into the picture_nl.txt files and the reviewed tags into the tag files."""
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    ids = [int(i) for i in body["ids"]] if isinstance(body.get("ids"), list) else None
    result = await asyncio.to_thread(factory.save_files, project(), ids)
    return {"result": result, **(await asyncio.to_thread(factory_payload))}


@app.get("/api/factory/export")
async def factory_export(format: str = "md"):
    """Every image, step by step: tags, tag check, notes, the reviewed list, the caption and its checks."""
    proj, settings = project(), load_settings()
    name = f"{proj.folder.name} step by step {time.strftime('%Y-%m-%d %H-%M')}"
    name = re.sub(r"[^A-Za-z0-9 ._-]+", "", name).strip()
    if format == "json":
        text, kind, suffix = json.dumps(factory.export_json(proj, settings, banned_words()), indent=2, ensure_ascii=False), "application/json", "json"
    else:
        text, kind, suffix = factory.export_markdown(proj, settings, banned_words()), "text/markdown", "md"
    return Response(text.encode("utf-8"), media_type=f"{kind}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.{suffix}"'})


@app.post("/api/factory/{action}")
async def factory_control(action: str):
    """pause, resume or stop (cancel) the caption run."""
    job = state.factory
    if action not in ("pause", "resume", "stop"):
        raise fail(404, "That is not something the run can do.")
    if not job or not job.busy:
        raise fail(409, "No captions are being written right now.")
    getattr(job, action)()
    return {"job": job.status()}


@app.get("/api/factory/{image_id}/request")
async def factory_request(image_id: int):
    """One image's caption request exactly as it was sent, with the model's thinking."""
    record = image_or_404(image_id).get("captionrun") or {}
    if not record.get("at"):
        raise fail(404, "This image has no caption from the run yet.")
    return {k: record.get(k) for k in ("request", "message", "thinking", "thought", "thinking_asked", "recipe", "tags",
                                       "tags_from", "hint", "model", "settings", "seconds", "error", "partial")}


# -- Sorting Table (Review): the captions, the ones worth a look first (the new design, piece 6) -------

@app.exception_handler(sorting.SortingError)
async def sorting_error(_: Request, exc: sorting.SortingError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


def sorting_payload(order: str = "look") -> dict[str, Any]:
    table = sorting.rows(project(), banned_words(), "name" if order == "name" else "look")
    return {"rows": table, "counts": sorting.counts(table), "banned": banned_words(),
            "sweet_talk_thinking": bool(load_settings().get("sweet_talk_thinking", False)), "model": load_settings().get("model") or "",
            "job": state.factory.status() if state.factory else {"state": "idle"}}


@app.get("/api/sorting")
async def sorting_get(order: str = "look"):
    return await asyncio.to_thread(sorting_payload, order)


@app.get("/api/sorting/count")
async def sorting_count():
    """How many captions are worth a look and not looked at yet, for the tab's badge."""
    if not state.project:
        return {"to_look": 0}
    return {"to_look": (await asyncio.to_thread(sorting_payload))["counts"]["to_look"]}


@app.put("/api/sorting/{image_id}/caption")
async def sorting_caption(image_id: int, body: dict = Body(...)):
    """The owner's edit to a caption: into picture_nl.txt at once, the old text kept in history."""
    reason = "changed with Sweet Talk in the Sorting Table (Review)" if body.get("from") == "sweet talk" else "edited in the Sorting Table (Review)"
    await asyncio.to_thread(sorting.edit_caption, project(), image_id, str(body.get("text") or ""), reason)
    return sorting.row(project(), image_or_404(image_id), banned_words())


@app.exception_handler(sweettalk.SweetTalkError)
async def sweet_talk_error(_: Request, exc: sweettalk.SweetTalkError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.post("/api/sweettalk/{image_id}")
async def sweet_talk(image_id: int, body: dict = Body(...)):
    """One turn of Sweet Talk: {turns: [{says, reply}], says}. The page keeps the chat; nothing is saved here."""
    image_or_404(image_id)
    turns = [{"says": str(t.get("says") or ""), "reply": str(t.get("reply") or "")} for t in body.get("turns") or [] if isinstance(t, dict)]
    return await sweettalk.reply(project(), load_settings(), image_id, turns, str(body.get("says") or ""), banned_words(), state.base_url)


@app.put("/api/sweettalk/settings")
async def sweet_talk_settings(body: dict = Body(...)):
    settings = load_settings()
    settings["sweet_talk_thinking"] = bool(body.get("thinking"))
    save_settings(settings)
    return {"thinking": settings["sweet_talk_thinking"]}


@app.post("/api/sorting/{image_id}/looked")
async def sorting_looked(image_id: int, body: dict = Body(...)):
    sorting.mark_looked(project(), image_id, bool(body.get("looked")))
    return sorting.row(project(), image_or_404(image_id), banned_words())


@app.get("/api/sorting/{image_id}/history")
async def sorting_history(image_id: int):
    """The earlier versions of this image's caption file, newest first."""
    image_or_404(image_id)
    return {"history": [h for h in project().store.history(image_id) if h["kind"] == "caption"]}


@app.get("/api/trials/{trial_id}")
async def trials_detail(trial_id: int):
    return trials.detail(trial_or_404(trial_id), banned_words())


@app.delete("/api/trials/{trial_id}")
async def trials_delete(trial_id: int):
    if state.trial_job and state.trial_job.busy and state.trial_job.trial_id == trial_id:
        raise fail(409, "This test is still running. Cancel it first.")
    project().store.delete_trial(trial_id)
    return trials_payload()


@app.get("/api/trials/{trial_id}/export")
async def trials_export(trial_id: int, format: str = "md"):
    trial = trial_or_404(trial_id)
    name = re.sub(r"[^A-Za-z0-9 ._-]+", "", trial["label"]).strip() or f"test {trial_id}"
    if format == "json":
        text, kind, suffix = json.dumps(trials.export_json(trial, banned_words()), indent=2, ensure_ascii=False), "application/json", "json"
    else:
        text, kind, suffix = trials.export_markdown(trial, banned_words()), "text/markdown", "md"
    return Response(text.encode("utf-8"), media_type=f"{kind}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.{suffix}"'})


# -- Label Maker (Tags): the tag check, tag notes and the batch review (the new design, piece 2) ----

@app.exception_handler(tagcheck.TagWorkError)
async def tag_work_error(_: Request, exc: tagcheck.TagWorkError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


def tags_payload() -> dict[str, Any]:
    proj, settings = project(), load_settings()
    ds = proj.store.settings()
    rows = tagcheck.review_rows(proj)
    return {
        "images": rows,
        "job": state.tag_work.status() if state.tag_work else {"state": "idle"},
        "tag_job": state.tag_job.status() if state.tag_job else None,
        "thinking": {"check": bool(settings.get("tag_thinking_check", True)), "notes": bool(settings.get("tag_thinking_notes", True))},
        "thinking_control": effective_caps(settings).get("thinking_control"),
        "at_once": requests_at_once(settings),
        "tagger": tagger.status(settings),
        "jars": [{k: p.get(k) for k in ("id", "name", "why", "tags", "active")} for p in presets_for(load_wordlists(), ds)],
        "lists": {k: ds.get(k) for k in ("trigger", "tags_trigger_first", "tags_first", "tags_never", "tags_drop_general",
                                         "tags_locked")},
        "recipes": [{"id": r["id"], "name": r["name"], "default": r["default"], "edited": bool(r.get("edited"))}
                    for r in recipes.load_recipes() if r["step"] == "tags"],
        "recipe": recipes.tag_recipe(ds)["id"],
        "counts": {"images": len(rows), "tagged": sum(1 for r in rows if r["tags_now"]),
                   "checked": sum(1 for r in rows if r["checked"]),
                   "to_check": sum(1 for r in rows if r["tags_now"] and (not r["checked"] or r.get("stale"))),
                   "notes_waiting": sum(1 for r in rows if r["checked"] and r["notes_state"] in ("unsent", "changed")),
                   "need_look": sum(1 for r in rows if r["checked"] and (r["failed"] or r["notes_failed"] or r["unplaced"])),
                   "stale": sum(1 for r in rows if r.get("stale")),
                   "to_save": sum(1 for r in rows if r["checked"] and not r.get("stale") and not r.get("in_file"))},
    }


@app.get("/api/tags")
async def tags_get():
    return await asyncio.to_thread(tags_payload)


@app.put("/api/tags/trigger")
async def tags_trigger(body: dict = Body(...)):
    """Set the trigger word. With "files", also swap it in the tag files and the tag reviews."""
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    result = await asyncio.to_thread(tagcheck.change_trigger, project(), str(body.get("trigger") or ""), bool(body.get("files")))
    return {**result, **(await asyncio.to_thread(tags_payload))}


@app.put("/api/tags/settings")
async def tags_settings(body: dict = Body(...)):
    settings = load_settings()
    for key, name in (("check", "tag_thinking_check"), ("notes", "tag_thinking_notes")):
        if key in body:
            settings[name] = bool(body[key])
    save_settings(settings)
    return await asyncio.to_thread(tags_payload)


def _tag_work(kind: str, scope: str = "new") -> dict[str, Any]:
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    job = tagcheck.TagWorkJob(proj, settings, state.broadcaster.publish, image_base_url=state.base_url)
    images = job.check_todo(scope) if kind == "check" else job.notes_todo()
    job.start(kind, images)
    state.tag_work = job
    return tags_payload()


@app.post("/api/tags/check")
async def tags_check(body: dict = Body(default={})):
    """Step 2: the model checks every image's tags. scope "new" (not checked yet, or out of date) or "all"."""
    return _tag_work("check", "all" if body.get("scope") == "all" else "new")


@app.post("/api/tags/adjust")
async def tags_adjust():
    """Step 3: "Review and adjust tags" sends each image's new tag notes to that image's own tag-check chat."""
    return _tag_work("notes")


@app.get("/api/tags/status")
async def tags_status():
    """Only the progress of the tag check or tag notes, and of the tagger."""
    return {"job": state.tag_work.status() if state.tag_work else {"state": "idle"},
            "tag_job": state.tag_job.status() if state.tag_job else {"state": "idle"}}


@app.post("/api/tags/stop")
async def tags_stop():
    if state.tag_work and state.tag_work.busy:
        state.tag_work.stop()
    return await asyncio.to_thread(tags_payload)


def _record(image_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    image = image_or_404(image_id)
    return image, dict(image.get("tagcheck") or {})


@app.put("/api/tags/{image_id}/notes")
async def tags_notes(image_id: int, body: dict = Body(...)):
    image, record = _record(image_id)
    record["notes"] = str(body.get("text") or "").replace("\r\n", "\n").strip()
    project().store.update_image(image_id, tagcheck=record)
    return tagcheck.view(project().store.image(image_id), tagger.split_tags(project().read_tags(image)), tagcheck.first_tags(project()),
                         tagcheck.held_tags(project()), tagcheck.known_facts(project()))


@app.post("/api/tags/{image_id}/hand")
async def tags_hand(image_id: int, body: dict = Body(...)):
    """Undo one of the model's changes, take a tag out, or add one by hand. No tag file changes."""
    image, record = _record(image_id)
    if not record.get("check"):
        raise fail(409, "Check this image's tags first. Hand edits are made on top of the model's check.")
    record = tagcheck.hand_edit(record, str(body.get("action") or ""), str(body.get("tag") or ""), tagcheck.held_tags(project()))
    project().store.update_image(image_id, tagcheck=record)
    return tagcheck.view(project().store.image(image_id), tagger.split_tags(project().read_tags(image)), tagcheck.first_tags(project()),
                         tagcheck.held_tags(project()), tagcheck.known_facts(project()))


@app.post("/api/tags/save")
async def tags_save(body: dict = Body(default={})):
    """Write the reviewed lists into the tag files: every reviewed image, or only the ones named in "ids"."""
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    ids = [int(i) for i in body["ids"]] if isinstance(body.get("ids"), list) else None
    result = await asyncio.to_thread(tagcheck.save_tags, project(), ids)
    return {**result, **(await asyncio.to_thread(tags_payload))}


@app.get("/api/tags/{image_id}/request")
async def tags_request(image_id: int, which: str = "check"):
    """The exact request of an image's tag check or tag notes, as it was sent, with the model's thinking."""
    _, record = _record(image_id)
    sent = record.get("notes_round" if which == "notes" else "check")
    if not sent:
        raise fail(404, "That request has not been sent yet.")
    return {"body": sent.get("request") or {}, "reply": sent.get("reply") or "", "reasoning": sent.get("reasoning") or "",
            "thinking": sent.get("thinking"), "thought": sent.get("thought")}


@app.get("/api/tags/export")
async def tags_export(format: str = "md"):
    proj, settings = project(), load_settings()
    name = f"tag review {time.strftime('%Y-%m-%d %H-%M')}"
    if format == "json":
        text, kind, suffix = json.dumps(tagcheck.export_json(proj, settings), indent=2, ensure_ascii=False), "application/json", "json"
    else:
        text, kind, suffix = tagcheck.export_markdown(proj, settings), "text/markdown", "md"
    return Response(text.encode("utf-8"), media_type=f"{kind}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.{suffix}"'})
