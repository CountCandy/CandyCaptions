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
from .imaging import prepare_bytes, tiny_test_image, upright_filled
from .events import Broadcaster
from . import similar
from . import tagger
from . import style as flavor
from .store import STYLE_LIST, natural_key
from . import apples, factory, hintpicks, multitag, owntags, tagbook, recipes, sorting, sweettalk, tagcheck, tagsystems, tagtests, trials, thresholds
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
    broadcaster = Broadcaster()
    base_url = "http://127.0.0.1:8200"
    style_job: "flavor.StyleJob | None" = None
    tag_job: "tagger.TagJob | None" = None
    hybrid_job: "multitag.HybridJob | None" = None
    trial_job: "trials.TrialJob | None" = None
    tag_work: "tagcheck.TagWorkJob | None" = None
    factory: "factory.CaptionRun | None" = None
    check: "apples.CheckRun | None" = None
    own: "owntags.OwnTagsJob | None" = None


state = State()


@app.middleware("http")
async def remember_address(request: Request, call_next):
    # The app's own address, for servers that need images passed by URL.
    state.base_url = str(request.base_url).rstrip("/")
    return await call_next(request)


def fail(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


@app.exception_handler(ModelServerError)
async def model_error(_: Request, exc: ModelServerError):
    return JSONResponse({"detail": str(exc)}, status_code=502)


def something_running() -> str | None:
    """Plain words for whatever long job is under way, or None. Only one runs at a time."""
    if state.factory and state.factory.busy:
        return "The captions are being written in the Candy Factory (Run) tab."
    if state.trial_job and state.trial_job.busy:
        return "A taste test is running."
    if state.own and state.own.busy:
        return f"{owntags.LISTS[state.own.which]['name']} are being placed in the Label Maker (Tags) tab."
    if state.check and state.check.busy:
        return "The captions are being checked in the Candy Factory (Run) tab."
    if state.style_job and state.style_job.busy:
        return "The style check is running in the Flavor Profile tab."
    if state.tag_job and state.tag_job.busy:
        return "Tagging is running in the Label Maker (Tags) tab."
    if state.tag_work and state.tag_work.busy:
        return "The tag check is running in the Label Maker (Tags) tab."
    if state.hybrid_job and state.hybrid_job.busy:
        return "The hybrid tagging is running in the Label Maker (Tags) tab."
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
    return {"settings": settings, "backends": BACKENDS, "caps": effective_caps(settings)}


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


# -- word lists: the Leave-Out Jars and their tag groups ----------------------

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
    groups = lists.get("tag_groups") or []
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


@app.get("/api/wordlists")
async def get_wordlists():
    return {"wordlists": load_wordlists()}


@app.put("/api/wordlists")
async def put_wordlists(body: dict = Body(...)):
    if body.get("reset"):
        save_wordlists(copy.deepcopy(DEFAULT_WORDLISTS))
    else:
        lists = body.get("wordlists")
        if not isinstance(lists, dict) or not isinstance(lists.get("leave_out"), list) or not isinstance(lists.get("tag_groups"), list):
            raise fail(422, "Word lists need a \"leave_out\" list (the jars) and a \"tag_groups\" list.")
        lists = {"leave_out": lists["leave_out"], "tag_groups": lists["tag_groups"]}
        save_wordlists(lists)
    return {"wordlists": load_wordlists()}


# -- quick picks under the hint boxes ---------------------------------------

def hintpicks_payload(data: dict[str, Any]) -> dict[str, Any]:
    return {**data, "images": {tag: f"/api/hintpicks/image/{file}" for tag, file in data["images"].items()}}


@app.get("/api/hintpicks")
async def get_hintpicks():
    """The quick picks: the categories, each tag's description and the owner's example images."""
    return hintpicks_payload(hintpicks.load())


@app.put("/api/hintpicks")
async def put_hintpicks(body: dict = Body(...)):
    try:
        return hintpicks_payload(hintpicks.reset() if body.get("reset") else hintpicks.save(body))
    except hintpicks.HintPickError as exc:
        raise fail(422, str(exc)) from None


@app.put("/api/hintpicks/image")
async def put_hintpicks_image(body: dict = Body(...)):
    """The owner's example image for one tag, sent as a data URL; empty "data" removes it."""
    try:
        return hintpicks_payload(await asyncio.to_thread(hintpicks.set_image, str(body.get("tag") or ""), str(body.get("data") or "")))
    except hintpicks.HintPickError as exc:
        raise fail(422, str(exc)) from None


@app.get("/api/hintpicks/image/{file}")
async def get_hintpicks_image(file: str):
    path = hintpicks.image_path(file)
    if path is None:
        raise fail(404, "That example image is not there any more.")
    return FileResponse(path, headers={"Cache-Control": "max-age=31536000, immutable"})


# -- dataset ---------------------------------------------------------------

def dataset_payload() -> dict[str, Any]:
    if state.project is None:
        return {"open": False, "recent": load_settings().get("recent", [])}
    proj, settings = state.project, load_settings()
    images, summary = [], {key: 0 for key in HEALTH_CHECKS}
    pins = set(proj.store.testset())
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
            "has_caption": proj.has_caption(image), "has_tags": proj.tags_path(image).exists(),
            "health": badges, "note": image.get("note") or "", "pinned": image["id"] in pins,
        })
    return {
        "open": True, "id": proj.id, "folder": str(proj.folder), "settings": proj.store.settings(), "images": images,
        "health_summary": summary, "health_checks": {k: {"name": v[0], "candy": v[1], "why": v[2]} for k, v in HEALTH_CHECKS.items()},
        "tokenizer": tokens.status(settings),
        "captioned": sum(1 for i in images if i["has_caption"]), "recent": settings.get("recent", []),
        # Pantry reloads when the tagger finishes, because each image's tag count changes.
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
    state.style_job = None
    state.tag_job = None
    state.tag_work = None
    state.hybrid_job = None
    state.factory = None
    state.check = None
    state.own = None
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
        if key == "leave_out" and isinstance(value, dict):
            settings[key] = {**(settings.get(key) or {}), **value}
        elif key in settings:
            settings[key] = value
    proj.store.save_settings(settings)
    if rescan:
        await asyncio.to_thread(proj.scan)
    return {"settings": settings}


@app.post("/api/dataset/clear")
async def clear_dataset(body: dict = Body(...)):
    """Delete tags, captions, fact sheets or tagger readings across the open folder, to start over. Never a hint.
    With "dry", only count what would go."""
    proj = project()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish, or stop it, before deleting.")
    parts = body.get("parts")
    if not isinstance(parts, list) or not [part for part in parts if part in proj.CLEAR_PARTS]:
        raise fail(422, "Tick what to delete: tags, captions, fact sheets or the taggers' readings.")
    return await asyncio.to_thread(proj.clear, parts, bool(body.get("dry")))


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
    long_side = int(model_settings(load_settings())["long_side"])         # what the model is sent, from Candy Shop
    etag = f'"{proj.id}-{image_id}-{int(image["mtime"] or 0)}-{image["size"] or 0}-{size}-{ds["background"]}-{long_side}"'
    headers = {"Cache-Control": "no-cache", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    try:
        if size == "full":
            return FileResponse(proj.path(image), headers={"Cache-Control": "no-store"})
        if size == "prepared":
            data = await asyncio.to_thread(prepare_bytes, proj.path(image), long_side, ds["background"])
        elif size == "preview":
            data = await asyncio.to_thread(_thumb, proj, image, 900)
        else:
            data = await asyncio.to_thread(_thumb, proj, image)
    except Exception:
        raise fail(415, "This image cannot be read.")
    return Response(data, media_type="image/jpeg", headers=headers)


# -- the tagger -----------------------------------------------------------------

@app.post("/api/tagger/run")
async def tagger_run(body: dict = Body(default={})):
    """Tag the images. scope: missing, all, or scores (only record how sure the tagger is). The model's tag check
    is Label Maker's own step (/api/tags/check)."""
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    scope = body.get("scope") if body.get("scope") in ("missing", "all", "scores") else "missing"
    state.tag_job = tagger.TagJob(proj, settings, state.broadcaster.publish)
    state.tag_job.start(scope=scope)
    await asyncio.sleep(0)
    return state.tag_job.status()


@app.post("/api/tagger/apply")
async def tagger_apply():
    """Bring the existing tag files in line with this dataset's "always first" and "never write" lists."""
    proj = project()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    if proj.store.settings().get("tags_locked"):
        raise fail(409, "This dataset's tag files are locked, so the lists were not applied. Untick \"Lock the tag files "
                        "that are already here\" on the Label Maker card first.")
    return {"changed": await asyncio.to_thread(tagger.apply_rules, proj)}


@app.post("/api/tagger/stop")
async def tagger_stop():
    if state.tag_job:
        state.tag_job.stop()
    return state.tag_job.status() if state.tag_job else {"state": "idle"}


@app.put("/api/image/{image_id}/note")
async def set_note(image_id: int, body: dict = Body(...)):
    """What you know about one image. It is told to the model as fact the next time the image is captioned."""
    image_or_404(image_id)
    note = " ".join((body.get("text") or "").split())
    project().store.update_image(image_id, note=note)
    return {"note": note}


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


@app.post("/api/test/pin")
async def bench_pin(body: dict = Body(...)):
    image_or_404(int(body["id"]))
    project().store.pin(int(body["id"]), bool(body.get("pinned", True)))
    return {"pinned": sorted(project().store.testset())}


# -- recipes and Taste Test (Test bench) ----------------------------------------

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
            "audit_recipe": {s: recipes.audit_recipe(proj.store.settings(), s)["id"] for s in multitag.SYSTEMS} if proj else {},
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


def short_arms(config: dict[str, Any]) -> list[str]:
    """The arms as the list of tests names them. A tag-check test's arms are grouped by prompt, with their thinking."""
    if config.get("kind") != "tags":
        return [arm["name"] for arm in config["arms"]]
    grouped: dict[str, list[str]] = {}
    for arm in config["arms"]:
        check, notes = arm["thinking"]["check"], arm["thinking"]["notes"]
        grouped.setdefault(arm["recipe_name"], []).append(("on" if check else "off") if check == notes else f"{'on' if check else 'off'}/{'on' if notes else 'off'}")
    return [f"{name}, thinking {' and '.join(ways)}" for name, ways in grouped.items()]


def trials_payload() -> dict[str, Any]:
    proj = project()
    pinned = set(proj.store.testset())
    images = []
    for image in proj.store.images():
        if (image.get("health") or {}).get("unreadable"):
            continue
        images.append({"id": image["id"], "rel": image["rel"], "pinned": image["id"] in pinned,
                       "note": image.get("note") or "", "tags": len(recipes.split_tags(proj.read_tags(image))),
                       "reviewed": bool((image.get("tagcheck") or {}).get("check")), "scored": multitag.recorded(image), "saved_review": tagsystems.saved_review(proj, image),
                       "tag_notes": bool(((image.get("tagcheck") or {}).get("notes") or "").strip()),
                       "captioned": bool(proj.read_caption(image).strip())})
    images.sort(key=lambda image: natural_key(image["rel"]))
    caption_tests: list[dict[str, Any]] = []
    listed = []
    for trial in proj.store.trials():
        config = trial["config"]
        if (config.get("kind") or "caption") == "caption":
            # What Bad Apples (the caption check) can read from this test: its recipes.
            caption_tests.append({"id": trial["id"], "label": trial["label"], "arms": [{"id": a["id"], "name": a["name"]} for a in config["arms"]]})
        listed.append({"id": trial["id"], "label": trial["label"], "created": trial["created"], "state": trial["state"],
                       "count": trial["count"], "model": config.get("model"), "hints": config["hints"],
                       "seeds": config["seeds"], "arms": short_arms(config),
                       "images": len(config["image_ids"]), "kind": config.get("kind") or "caption",
                       "notes": len(config.get("notes") or {})})
    job = state.trial_job
    return {"images": images, "trials": listed, "job": job.status() if job else {"state": "idle"},
            "hybrid_installed": multitag.status()["installed"], "caption_tests": caption_tests,
            "own_tags": proj.store.settings().get("own_tags") or "", "style_tags": proj.store.settings().get("style_tags") or ""}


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


@app.post("/api/trials/warnings")
async def trials_warnings(body: dict = Body(default={})):
    """Whether the arms picked so far differ in more than one thing, before the test is run."""
    return {"warnings": trials.warnings_for(body)}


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
    if recipe.get("step") == "tags":
        return await tagtests.preview(project(), load_settings(), image, recipe, bool(body.get("hints")), bool(body.get("thinking", True)),
                                      int(body.get("seed") or 1))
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


# -- Candy Factory (Run): the batch run, step after step -------------------------------------------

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
                     "not_ready": recipes.ready(r), "thinking": bool(r["thinking"].get("caption")), "two_step": recipes.two_step(r)}
                    for r in recipes.load_recipes() if r["step"] == "caption"],
        "images": rows,
        "job": state.factory.status() if state.factory else {"state": "idle"},
        "check_job": state.check.status() if state.check else {"state": "idle"},
        # The trigger word, and whether the captions are to carry it as the character's name.
        "name": {"trigger": (ds.get("trigger") or "").strip(), "on": bool(ds.get("caption_name")), "tagged": sum(1 for r in tag_rows if r["tags_now"])},
        "critic": {"model": settings.get("critic_model") or "", "method": settings.get("critic_method") or "both",
                   "thinking": settings.get("critic_thinking", True) is not False,
                   "methods": [{"id": key, "name": name, "about": about} for key, (name, about) in apples.METHODS.items()]},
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
            # Every image whose last try failed, with or without an older caption: what "Failed only" writes again.
            "no_answer": sum(1 for r in rows if r["error"]),
            "warned": sum(1 for r in rows if r["error"] and r["caption"]),
            "stale": sum(1 for r in rows if r["stale"]),
            "to_write": sum(1 for r in rows if not r["caption"] or r["error"] or r["stale"]),
            "flagged": sum(1 for r in written if r["flags"]),
            "in_files": sum(1 for r in written if r["file"] == "same"),
            "apples_checked": sum(1 for r in rows if r["critique"] and not r["critique"]["stale"] and not r["critique"]["error"]),
            "apples_to_check": sum(1 for r in rows if (r["caption"] or r["file"] != "none") and (not r["critique"] or r["critique"]["stale"] or r["critique"]["error"])),
            "apples_flagged": sum(1 for r in rows if r["critique"] and not r["critique"]["stale"] and r["critique"]["verdict"] == "flagged"),
            "apples_glance": sum(1 for r in rows if r["critique"] and not r["critique"]["stale"] and r["critique"]["verdict"] == "glance"),
            "apples_failed": sum(1 for r in rows if r["critique"] and not r["critique"]["stale"] and r["critique"]["error"]),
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
            "check_job": state.check.status() if state.check else {"state": "idle"},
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
    images = await asyncio.to_thread(factory.todo, proj, body.get("scope") if body.get("scope") in ("all", "failed") else "new", ids)
    job = factory.CaptionRun(proj, settings, state.broadcaster.publish, image_base_url=state.base_url)
    # A run of chosen images ("Write it again") makes their fact sheets again too; so does "Every image" when asked.
    job.start(images, factory.run_recipe(proj), fresh_sheets=ids is not None or bool(body.get("fresh_sheets")))
    state.factory = job
    return await asyncio.to_thread(factory_payload)


@app.exception_handler(apples.AppleError)
async def apple_error(_: Request, exc: apples.AppleError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.post("/api/factory/check")
async def factory_check(body: dict = Body(default={})):
    """Bad Apples over the captions: scope "new" (never checked, failed, or the caption changed since) or "all"."""
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    ids = [int(i) for i in body["ids"]] if isinstance(body.get("ids"), list) else None
    images = await asyncio.to_thread(apples.to_check, proj, "all" if body.get("scope") == "all" else "new", ids)
    job = apples.CheckRun(proj, settings, state.broadcaster.publish, image_base_url=state.base_url)
    job.start(images, str(settings.get("critic_method") or "both"))
    state.check = job
    return await asyncio.to_thread(factory_payload)


@app.post("/api/factory/check/stop")
async def factory_check_stop():
    if not state.check or not state.check.busy:
        raise fail(409, "No captions are being checked right now.")
    state.check.stop()
    return {"check_job": state.check.status()}


@app.get("/api/factory/{image_id}/check")
async def factory_check_detail(image_id: int):
    """One image's caption check as it ran: what the critic was sent, its reply and its thinking."""
    record = image_or_404(image_id).get("critique") or {}
    if not record.get("at"):
        raise fail(404, "This image's caption has not been checked yet.")
    return {k: record.get(k) for k in ("at", "caption", "method", "model", "prompt", "verdict", "flags", "error", "seconds", "reply", "reasoning", "message")}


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
    image = image_or_404(image_id)
    record = image.get("captionrun") or {}
    if not record.get("at"):
        raise fail(404, "This image has no caption from the run yet.")
    out = {k: record.get(k) for k in ("request", "message", "thinking", "thought", "thinking_asked", "recipe", "tags",
                                      "tags_from", "hint", "model", "settings", "seconds", "error", "partial")}
    sheet = image.get("factsheet") or {}
    if recipes.two_step(record.get("recipe") or {}) and sheet.get("at"):
        # Step 1, as it was sent: the image and the hints, no tags. `current` is false when the fact sheet has been
        # made again since this caption was written.
        out["sheet"] = {k: sheet.get(k) for k in ("text", "request", "message", "thinking", "thought", "thinking_asked", "seconds",
                                                  "error", "model", "at")} | {"current": (record.get("sheet") or {}).get("at") == sheet.get("at")}
    return out


# -- Sorting Table (Review): the captions, the ones worth a look first -------------------------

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


# -- Taste Test (Test bench): the tagger's threshold lists ------------------------------------------

@app.get("/api/thresholds")
async def thresholds_get(images: str = "all"):
    """Every image's tags at the tagger's other thresholds, from the confidences already recorded."""
    return thresholds.view(project(), load_settings(), "pins" if images == "pins" else "all")


@app.get("/api/thresholds/export")
async def thresholds_export(images: str = "all", format: str = "md"):
    proj = project()
    data = thresholds.view(proj, load_settings(), "pins" if images == "pins" else "all")
    name = re.sub(r"[^A-Za-z0-9 ._-]+", "", f"{proj.folder.name} tagger thresholds").strip() or "tagger thresholds"
    if format == "json":
        text, kind, suffix = json.dumps(data, indent=2, ensure_ascii=False), "application/json", "json"
    else:
        text, kind, suffix = thresholds.export_markdown(data, proj.folder.name), "text/markdown", "md"
    return Response(text.encode("utf-8"), media_type=f"{kind}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.{suffix}"'})


# -- Label Maker (Tags): the tag check, tag notes and the batch review ----

@app.exception_handler(tagcheck.TagWorkError)
async def tag_work_error(_: Request, exc: tagcheck.TagWorkError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


def tags_payload() -> dict[str, Any]:
    proj, settings = project(), load_settings()
    ds = proj.store.settings()
    rows = tagcheck.review_rows(proj)
    keys = {which: owntags.list_key(owntags.parse_list(ds.get(kind["setting"]) or "")) for which, kind in owntags.LISTS.items()}
    for r in rows:
        for which, part in (("own", "mass_run"), ("style", "style_run")):
            if r.get(part):
                r[part]["stale"] = r[part].get("key") != keys[which]
    job_now = state.own.status() if state.own else {"state": "idle"}

    def mass_list(which: str) -> dict[str, Any]:
        # One list of the mass stage: how many checked images have no answer for it as it is written now, the
        # prompts it can use, and its run (the two lists share one runner, so only one is ever running).
        kind = owntags.LISTS[which]
        return {"job": job_now if job_now.get("which", "own") == which else {"state": "idle"}, "busy": job_now.get("state") == "running",
                "items": owntags.parse_list(ds.get(kind["setting"]) or ""),
                "to_do": len(owntags.todo(proj, "new", None, which)), "votes": multitag.config(settings)["audit_votes"],
                "recipes": [{"id": r["id"], "name": r["name"], "edited": bool(r.get("edited"))} for r in recipes.load_recipes() if r["step"] == kind["step"]],
                "recipe": owntags.own_recipe(ds.get(kind["recipe"]) or "", which)["id"]}
    return {
        "images": rows,
        "job": state.tag_work.status() if state.tag_work else {"state": "idle"},
        "tag_job": state.tag_job.status() if state.tag_job else None,
        "thinking": {"check": bool(settings.get("tag_thinking_check", True)), "notes": bool(settings.get("tag_thinking_notes", True)),
                     "mass": owntags.mass_thinking(settings)},
        "thinking_control": effective_caps(settings).get("thinking_control"),
        "at_once": requests_at_once(settings),
        "tagger": tagger.status(settings),
        # The tagging system this dataset uses, and the hybrid systems' taggers, thresholds and progress.
        "system": "classic" if ds.get("tag_system") == "classic" else "hybrid-b",
        "hybrid": {"systems": multitag.SYSTEMS, **multitag.status(), "config": multitag.config(settings),
                   "defaults": {**multitag.DEFAULTS, **multitag.AUDIT_DEFAULTS, **multitag.FLAGS}, "job": state.hybrid_job.status() if state.hybrid_job else {"state": "idle"},
                   "token": bool(settings.get("hf_token")),
                   "scored": sum(1 for r in rows if r.get("scored")),
                   "to_do": {s: sum(1 for r in rows if not (r["checked"] and r.get("system") == s and not r.get("stale"))) for s in multitag.SYSTEMS}},
        "jars": [{k: p.get(k) for k in ("id", "name", "why", "tags", "active")} for p in presets_for(load_wordlists(), ds)],
        "lists": {k: ds.get(k) for k in ("trigger", "tags_trigger_first", "tags_first", "tags_never", "tags_drop_general",
                                         "tags_locked", "own_tags", "own_recipe", "style_tags", "style_recipe")},
        # The mass stage: the model placing your own tags, and the style tags from the Styles list.
        "own": mass_list("own"), "styles": {**mass_list("style"), "starting_list": STYLE_LIST},
        "recipes": [{"id": r["id"], "name": r["name"], "default": r["default"], "edited": bool(r.get("edited"))}
                    for r in recipes.load_recipes() if r["step"] == "tags"],
        "recipe": recipes.tag_recipe(ds)["id"],
        # The audit prompts the hybrid systems can use, and the one each uses on this dataset.
        "audit_recipes": [{"id": r["id"], "name": r["name"], "edited": bool(r.get("edited"))}
                          for r in recipes.load_recipes() if r["step"] == "audit"],
        "audit_recipe": {s: recipes.audit_recipe(ds, s)["id"] for s in multitag.SYSTEMS},
        "counts": {"images": len(rows), "tagged": sum(1 for r in rows if r["tags_now"]),
                   # Pictures replaced under the same name since they were tagged: "missing" tags them again.
                   "replaced": sum(1 for i in proj.store.images() if (i.get("tagging") or {}).get("stale")
                                   and not (i.get("health") or {}).get("unreadable")),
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
    for key, name in (("check", "tag_thinking_check"), ("notes", "tag_thinking_notes"), ("mass", "tag_thinking_mass")):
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
    return _tag_work("check", body.get("scope") if body.get("scope") in ("all", "failed") else "new")


@app.post("/api/tags/adjust")
async def tags_adjust():
    """Step 3: "Review and adjust tags" sends each image's new tag notes to that image's own tag-check chat."""
    return _tag_work("notes")


@app.get("/api/tags/status")
async def tags_status():
    """Only the progress of the tag check or tag notes, and of the tagger."""
    return {"job": state.tag_work.status() if state.tag_work else {"state": "idle"},
            "tag_job": state.tag_job.status() if state.tag_job else {"state": "idle"},
            "hybrid_job": state.hybrid_job.status() if state.hybrid_job else {"state": "idle"},
            "own_job": state.own.status() if state.own else {"state": "idle"}}


@app.exception_handler(owntags.OwnTagError)
async def own_tag_error(_: Request, exc: owntags.OwnTagError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.post("/api/tags/mass")
async def tags_mass(body: dict = Body(...)):
    """The owner's mass add: put these tags on every image listed, or take mass tags back off them. With action
    "replace", find and replace: where an image's list holds the tag in "find", it is taken out and the tags are put
    in its place (no tags: it is only taken out). Only reviewed images take part, and no tag file changes."""
    proj = project()
    tags = tagcheck.typed_tags(str(body.get("tags") or ""))
    replace = body.get("action") == "replace"
    find = tagcheck.typed_tags(str(body.get("find") or "")) if replace else []
    if replace and len(find) != 1:
        raise fail(400, "Type the one tag to find.")
    if not tags and not replace:
        raise fail(400, "Type the tags to add, with a comma between them.")
    held = tagcheck.held_tags(proj)
    if replace and tagcheck.same(find[0]) in {tagcheck.same(t) for t in held}:
        raise fail(400, "That is the trigger word. Change it in the trigger word box instead.")
    ids = {int(i) for i in body.get("ids") or []}
    changed = touched = 0
    for image in proj.store.images():
        record = image.get("tagcheck") or {}
        if image["id"] not in ids or not record.get("check"):
            continue
        if replace:
            record, had = tagcheck.replace_tag(dict(record), find[0], tags, held)
            moved = [find[0]] if had else []
        elif body.get("action") == "remove":
            record, moved = tagcheck.mass_remove(dict(record), tags)
        else:
            record, moved = tagcheck.mass_add(dict(record), tags, "you", held)
        if moved:
            proj.store.update_image(image["id"], tagcheck=record)
            changed += len(moved)
            touched += 1
    return {**await asyncio.to_thread(tags_payload), "mass_result": {"tags": tags, "changes": changed, "images": touched,
                                                                      "find": find[0] if replace else "",
                                                                      "action": "replace" if replace else "remove" if body.get("action") == "remove" else "add"}}


@app.post("/api/tags/collapse")
async def tags_collapse(body: dict = Body(...)):
    """Collapse again: on the reviewed images listed, take out a general tag that a more specific tag now covers,
    after the owner's edits. The same rule as the audit's collapse, once over each image; no tag file changes."""
    proj = project()
    pairs = multitag.collapse_pairs(multitag.config(load_settings()).get("collapse_list") or "")
    held = tagcheck.held_tags(proj)
    ids = {int(i) for i in body.get("ids") or []}
    changed = touched = 0
    for image in proj.store.images():
        record = image.get("tagcheck") or {}
        if image["id"] not in ids or not record.get("check"):
            continue
        record, dropped = multitag.collapse_again(record, pairs, held)
        if dropped:
            proj.store.update_image(image["id"], tagcheck=record)
            changed += len(dropped)
            touched += 1
    return {**await asyncio.to_thread(tags_payload), "collapse_result": {"changes": changed, "images": touched}}


@app.post("/api/tags/own")
async def tags_own(body: dict = Body(default={})):
    """The model places your own tags, or with "list": "style" the style tags: scope "new" (no answer for the list
    as it is now) or "all", or the ids given."""
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    ids = [int(i) for i in body["ids"]] if isinstance(body.get("ids"), list) else None
    which = owntags.which_list(body.get("list"))
    job = owntags.OwnTagsJob(proj, settings, state.broadcaster.publish, image_base_url=state.base_url, which=which)
    job.start(owntags.todo(proj, "all" if body.get("scope") == "all" else "new", ids, which))
    state.own = job
    return await asyncio.to_thread(tags_payload)


@app.get("/api/tags/{image_id}/own")
async def tags_own_detail(image_id: int, list: str = "own"):
    """One image's answer about your own tags (or, with list=style, the style tags): what was sent and each vote's
    reply and thinking."""
    which = owntags.which_list(list)
    run = ((image_or_404(image_id).get("tagcheck") or {}).get("mass") or {}).get(owntags.LISTS[which]["run"])
    if not run:
        raise fail(404, f"The model has not been asked about {'the style tags' if which == 'style' else 'your own tags'} on this image yet.")
    return run


@app.post("/api/tags/stop")
async def tags_stop():
    if state.tag_work and state.tag_work.busy:
        state.tag_work.stop()
    if state.hybrid_job and state.hybrid_job.busy:
        state.hybrid_job.stop()
    if state.own and state.own.busy:
        state.own.stop()
    return await asyncio.to_thread(tags_payload)


@app.post("/api/tags/hybrid")
async def tags_hybrid(body: dict = Body(default={})):
    """Run a hybrid tagging system: the three taggers over the batch, then the model's audit of each image.
    scope "new" (no review from this system yet, or out of date) or "all"; "again" runs the taggers again too."""
    proj, settings = project(), load_settings()
    if (busy := something_running()):
        raise fail(409, f"{busy} Wait for it to finish first.")
    system = str(body.get("system") or proj.store.settings().get("tag_system") or "")
    job = multitag.HybridJob(proj, settings, state.broadcaster.publish, image_base_url=state.base_url)
    try:
        job.start(system, job.todo(body.get("scope") if body.get("scope") in ("all", "failed") else "new", system), again=bool(body.get("again")))
    except multitag.MultiTagError as exc:
        raise fail(409, str(exc)) from None
    state.hybrid_job = job
    return tags_payload()


@app.put("/api/tags/hybrid/settings")
async def tags_hybrid_settings(body: dict = Body(...)):
    """Change the hybrid systems' thresholds ({"reset": true} puts the defaults back)."""
    settings = load_settings()
    try:
        checked = {} if body.get("reset") else multitag.check_config(body, multitag.config(settings))
        # Only what differs from the starting values is saved, so a later change to those reaches you.
        start = {**multitag.DEFAULTS, **multitag.AUDIT_DEFAULTS, **multitag.FLAGS, "keep_meta": multitag.KEEP_META_DEFAULT,
                 "collapse_list": multitag.COLLAPSE_LIST}
        settings["hybrid"] = {key: value for key, value in checked.items() if value != start.get(key)}
        if settings["hybrid"]:
            settings["hybrid"]["_v"] = 2
    except multitag.MultiTagError as exc:
        raise fail(422, str(exc)) from None
    save_settings(settings)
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
    action = str(body.get("action") or "")
    # A typed line can hold several tags with commas between them; a click on one tag is that tag whole.
    typed = tagcheck.typed_tags(str(body.get("tag") or "")) if action == "add" else [str(body.get("tag") or "")]
    if not typed:
        raise fail(400, "Type the tag to add.")
    for one in typed:
        record = tagcheck.hand_edit(record, action, one, tagcheck.held_tags(project()))
    project().store.update_image(image_id, tagcheck=record)
    return tagcheck.view(project().store.image(image_id), tagger.split_tags(project().read_tags(image)), tagcheck.first_tags(project()),
                         tagcheck.held_tags(project()), tagcheck.known_facts(project()))


@app.get("/api/tags/suggest")
async def tags_suggest(q: str = "", id: int = 0):
    """Danbooru tags for what has been typed so far, for the "add a tag by hand" box. Tags the image's reviewed
    list already has are left out."""
    have: set[str] = set()
    if id and state.project and (image := state.project.store.image(id)):
        have = {t.lower() for t in ((image.get("tagcheck") or {}).get("check") or {}).get("keep", []) if isinstance(t, str)}
    return {"tags": await asyncio.to_thread(tagbook.suggest, q, 10, have)}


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
    # A hybrid review keeps the model's own JSON beside the four lines the app wrote from it.
    return {"body": sent.get("request") or {}, "reply": sent.get("audit_reply") or sent.get("reply") or "", "reasoning": sent.get("reasoning") or "",
            "asked": sent.get("request") is not None,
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
