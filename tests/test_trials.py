"""The new design, piece 1: recipes, the one-request caption step and recipe tests."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from candycaption import capstep, recipes, trials
from candycaption.client import ModelClient
from candycaption.dataset import Project
from candycaption.imaging import prepare_data_url

from conftest import make_image


def open_project(folder):
    project = Project(folder)
    project.scan()
    return project


# -- recipes -----------------------------------------------------------------

def test_writing_prompt_is_the_decided_text():
    v2 = recipes.get_recipe("writing-v2")
    assert "locked" not in v2 and v2["thinking"]["caption"] is True and v2["step"] == "caption" and v2["kind"] == ""
    assert v2["system"].startswith("You write captions for images that will be used to train an image model.")
    # The gaze rule is what makes this v2.
    assert "Do not assume the subject is looking at the viewer." in v2["system"]
    assert "where the subject is looking." not in v2["system"]
    assert v2["system"].endswith("When a note from the owner is given: it is true. Use it to understand the image.")
    # A recipe holds the prompts and thinking only; the model settings are Candy Shop's, shared by every recipe.
    assert "sampling" not in v2 and "max_tokens" not in v2


def test_model_settings_are_the_hand_tests_and_are_checked(settings):
    from candycaption.config import model_settings

    assert model_settings({}) == {"temperature": 0.3, "top_k": 40, "top_p": 0.95, "min_p": 0.05, "repeat_penalty": None,
                                  "max_tokens": 1000, "max_tokens_thinking": 8192, "long_side": 1536}
    changed = recipes.check_model_settings({"temperature": "0.2", "repeat_penalty": ""}, model_settings({}))
    assert changed["temperature"] == 0.2 and changed["repeat_penalty"] is None and changed["top_k"] == 40
    with pytest.raises(recipes.RecipeError, match="between"):
        recipes.check_model_settings({"top_p": 3})
    with pytest.raises(recipes.RecipeError, match="Longest answer cannot be empty"):
        recipes.check_model_settings({"max_tokens": ""})
    sampling = recipes.sampling_for(changed, True, 2)
    assert sampling == {"temperature": 0.2, "top_k": 40, "top_p": 0.95, "min_p": 0.05, "thinking": True,
                        "max_tokens_thinking": 8192, "long_side": 1536, "seed": 2}


def test_message_matches_the_design_doc():
    v2 = recipes.get_recipe("writing-v2")
    full = recipes.user_text(v2, "1girl,  red hair\nsmile", "She is a mermaid.\n")
    assert full == "Write the caption for this image.\n\nTags: 1girl, red hair, smile\n\nNote from the owner: She is a mermaid."
    assert recipes.user_text(v2, "1girl", "") == "Write the caption for this image.\n\nTags: 1girl"
    assert recipes.user_text(v2, "", "") == "Write the caption for this image."
    messages = recipes.caption_messages(v2, "data:image/png;base64,AAAA", "1girl", "")
    assert [m["role"] for m in messages] == ["system", "user"]
    kinds = [part["type"] for part in messages[1]["content"]]
    assert kinds == ["image_url", "text"]          # the image first, then the message


def test_baseline_needs_the_owners_prompt_and_keeps_it_out_of_the_repo(data_dir):
    baseline = recipes.get_recipe("old-baseline")
    assert baseline["system"] == "" and recipes.ready(baseline)
    assert recipes.user_text(baseline, "1girl, solo", "") == (
        "Please describe this image in full detail, explaining the style, the subject, and what the subject is doing "
        "and wearing.\n\nThe image is associated with the following tags: 1girl, solo")
    recipes.save_recipe("old-baseline", {"system": "You are a prompt writer."})
    saved = recipes.get_recipe("old-baseline")
    assert saved["system"] == "You are a prompt writer." and not recipes.ready(saved)
    assert "You are a prompt writer." in (data_dir / "recipes.json").read_text(encoding="utf-8")
    recipes.delete_recipe("old-baseline")              # puts the built-in one back as it came
    assert recipes.get_recipe("old-baseline")["system"] == ""


def test_writing_prompt_v2_can_be_edited_and_reset(data_dir):
    edited = recipes.save_recipe("writing-v2", {"system": "Shorter.", "name": "Renamed"})
    assert edited["system"] == "Shorter." and edited["edited"] and edited["name"] == "Writing prompt v2"
    recipes.delete_recipe("writing-v2")                 # Reset: the decided text comes back
    assert recipes.get_recipe("writing-v2")["system"].startswith("You write captions for images")


def test_a_copy_keeps_its_own_changes():
    copy = recipes.duplicate_recipe("writing-v2", "v2 without thinking")
    assert copy["id"] == "v2-without-thinking" and "locked" not in copy and not copy.get("default")
    changed = recipes.save_recipe(copy["id"], {"thinking": {"caption": False}, "sampling": {"temperature": "0.2"}})
    assert changed["thinking"]["caption"] is False and "sampling" not in changed      # settings live in Candy Shop now
    assert changed["system"] == recipes.get_recipe("writing-v2")["system"]
    with pytest.raises(recipes.RecipeError, match=r"\{tags\}"):
        recipes.save_recipe(copy["id"], {"tags_line": "Tags follow"})
    recipes.delete_recipe(copy["id"])
    assert [r["id"] for r in recipes.load_recipes()] == ["prompt-c", "audit-b", "audit-b2", "own-tags", "style-tags", "critic", "style-2step", "character-2step", "character-full-2step", "concept-2step", "style", "character", "concept", "writing-v2", "old-baseline"]


def test_each_kind_has_a_default_and_a_copy_can_take_its_place(data_dir):
    book = {r["id"]: r for r in recipes.load_recipes()}
    assert [r["id"] for r in book.values() if r["default"]] == ["prompt-c", "style-2step", "character-full-2step", "concept-2step"]
    # The kinds carry the old prefills' own rules over to writing prompt v2.
    assert "Never mention the art style" in book["style"]["system"] and "1. Style:" not in book["style"]["system"]
    assert "fixed traits" in book["character"]["system"] and "1. Style:" in book["character"]["system"]
    assert recipes.ready(book["concept"]) and "needs your concept" in recipes.ready(book["concept"])
    for kind in ("style", "character", "concept"):
        assert "nudity" not in book[kind]["system"].lower()
    mine = recipes.duplicate_recipe("concept", "Hands behind the head")
    mine = recipes.save_recipe(mine["id"], {"system": book["concept"]["system"].replace(recipes.CONCEPT_BLANK, "(both hands")})
    assert mine["kind"] == "concept" and not recipes.ready(mine)
    recipes.make_default(mine["id"])
    assert recipes.default_id("concept") == mine["id"] and not recipes.get_recipe("concept")["default"]
    # Moving it to another kind gives the Concept default back to the built-in one.
    recipes.save_recipe(mine["id"], {"kind": "style"})
    assert recipes.default_id("concept") == "concept-2step"
    with pytest.raises(recipes.RecipeError, match="any kind"):
        recipes.make_default("writing-v2")
    recipes.make_default(mine["id"])
    recipes.delete_recipe(mine["id"])
    assert recipes.default_id("style") == "style-2step"


def test_tag_check_recipes_are_prompts_only_and_stay_out_of_taste_test(settings, dataset):
    c = recipes.get_recipe("prompt-c")
    assert c["step"] == "tags" and c["thinking"] == {} and c["request"] == ""
    from candycaption import tagcheck
    assert c["system"] == tagcheck.PROMPT_C
    with pytest.raises(recipes.RecipeError, match="system prompt"):
        recipes.save_recipe("prompt-c", {"system": ""})
    copy = recipes.duplicate_recipe("prompt-c", "C, stricter")
    assert copy["step"] == "tags" and recipes.tag_recipe({"tag_recipe": copy["id"]})["id"] == copy["id"]
    assert recipes.tag_recipe({"tag_recipe": "writing-v2"})["id"] == "prompt-c"       # not a tag recipe: the default
    with pytest.raises(trials.TrialError, match="tag-check recipe"):
        trials.plan(open_project(dataset), {"arms": ["prompt-c"]})


# -- the caption step --------------------------------------------------------

def test_loop_guard_spots_a_repeat_and_leaves_prose_alone():
    assert capstep.looping("She stands in a field. " * 6)
    prose = ("A girl with long red hair stands in a field of tall grass. She holds a wooden staff in one hand and "
             "shades her eyes with the other. Behind her, low hills run to a pale sky with two thin clouds. ") * 1
    assert not capstep.looping(prose)
    assert not capstep.looping("short")


async def test_one_request_writes_the_caption(settings, dataset):
    project = open_project(dataset)
    image = project.store.image_by_rel("plain.png")
    url = prepare_data_url(project.path(image), 1536)
    client = ModelClient(settings)
    try:
        v2 = recipes.get_recipe("writing-v2")
        seen = []

        async def on_text(text):
            seen.append(text)

        one = await capstep.write_caption(client, "mock-captioner", v2, url, project.read_tags(image), "A red square.", 1, on_text=on_text)
        two = await capstep.write_caption(client, "mock-captioner", v2, url, project.read_tags(image), "", 2)
    finally:
        await client.close()
    assert one["error"] == "" and one["caption"].endswith("The owner's hint says: A red square.")
    assert "listed 3 tags" in one["caption"] and one["shown"] == {"tags": 3, "hint": True, "facts": False, "two_step": False}
    assert seen and seen[-1].strip() == one["caption"]          # the words arrived as they were written
    assert two["caption"] != one["caption"] and two["shown"] == {"tags": 3, "hint": False, "facts": False, "two_step": False}
    body = one["request"]
    assert body["seed"] == 1 and body["temperature"] == 0.3 and body["stream"] is True
    assert body["chat_template_kwargs"] == {"enable_thinking": True} and one["thought"] is True
    assert one["thinking"]                                         # the thinking is kept apart from the caption
    assert "repeat_penalty" not in body                            # left to the server, as in the hand tests
    assert len([m for m in body["messages"] if m["role"] == "user"]) == 1
    assert "data:image" not in json.dumps(body)                     # the stored request shows the image as a marker


async def test_loop_guard_stops_a_repeating_reply(settings, dataset):
    project = open_project(dataset)
    make_image(dataset / "loop.png", (10, 10, 10), tags="1girl, mock_loop")
    project.scan()
    image = project.store.image_by_rel("loop.png")
    client = ModelClient(settings)
    try:
        result = await capstep.write_caption(client, "mock-captioner", recipes.get_recipe("writing-v2"),
                                             prepare_data_url(project.path(image), 512), project.read_tags(image), "", 1)
    finally:
        await client.close()
    assert "repeating itself" in result["error"] and result["caption"] == ""
    assert result["partial"].startswith("The same sentence")


# -- recipe tests ------------------------------------------------------------

def start(project, settings, body):
    events = []
    job = trials.TrialJob(project, settings, events.append)
    trial_id = job.start("try", trials.plan(project, body))
    return job, trial_id, events


async def test_a_test_runs_every_arm_on_the_same_images_and_seeds(settings, dataset):
    project = open_project(dataset)
    project.store.update_image(project.store.image_by_rel("plain.png")["id"], note="A red square.")
    recipes.save_recipe("old-baseline", {"system": "You are a prompt writer."})
    before = sorted(p.name for p in dataset.iterdir())
    job, trial_id, events = start(project, settings, {"arms": ["old-baseline", "writing-v2"], "hints": "both", "images": "all"})
    await job.wait()
    assert job.state == "done" and job.done == job.total == 2 * 3 * 2 * 2
    assert sorted(p.name for p in dataset.iterdir()) == before          # nothing written into the dataset folder
    trial = project.store.trial(trial_id)
    assert trial["state"] == "done" and len(trial["results"]) == 24
    # Hints off comes first, then hints on; inside that, one arm over every image before the next arm.
    assert [r["hints"] for r in trial["results"]] == [False] * 12 + [True] * 12
    assert [r["arm"] for r in trial["results"][:12]] == ["old-baseline"] * 6 + ["writing-v2"] * 6
    for result in trial["results"]:
        assert result["caption"] and result["seed"] in (1, 2)
    with_hint = [r for r in trial["results"] if r["hints"] and r["rel"] == "plain.png"]
    assert all("A red square." in r["caption"] and r["shown"]["hint"] for r in with_hint)
    without = [r for r in trial["results"] if not r["hints"]]
    assert all(not r["shown"]["hint"] and "Note from the owner" not in r["message"] for r in without)
    # Thinking follows each recipe: on for v2, off for the old baseline.
    assert all(r["thought"] == (r["arm"] == "writing-v2") for r in trial["results"])
    assert any(e["type"] == "trial_progress" and e["state"] == "done" for e in events)

    view = trials.detail(trial)
    assert [a["id"] for a in view["arms"]] == ["old-baseline", "writing-v2"] and view["hint_modes"] == ["without", "with"]
    block = next(b for b in view["images"] if b["rel"] == "plain.png")
    assert block["note"] == "A red square." and len(block["cells"]["with|writing-v2"]) == 2
    assert view["same_text"] == 0
    assert {(s["arm"], s["hints"], s["captions"]) for s in view["summary"]} == {
        ("old-baseline", False, 6), ("old-baseline", True, 6), ("writing-v2", False, 6), ("writing-v2", True, 6)}

    page = trials.export_markdown(trial)
    assert "### plain.png" in page and "- Hint: A red square." in page and "You are a prompt writer." in page
    assert "**Writing prompt v2**, with hint, seed 2" in page
    assert "Not sent to this model server" not in page             # this mock takes every setting
    data = trials.export_json(trial)
    assert len(data["results"]) == 24 and data["arms"][1]["system"].startswith("You write captions")
    assert "data:image" not in json.dumps(data)


async def test_a_test_runs_with_the_candy_shop_model_settings_and_keeps_them(settings, dataset):
    project = open_project(dataset)
    settings["model_settings"] = {**settings["model_settings"], "temperature": 0.7, "max_tokens": 800}
    job, trial_id, _ = start(project, settings, {"arms": ["writing-v2"], "seeds": [1], "images": "all"})
    await job.wait()
    trial = project.store.trial(trial_id)
    sent = trial["results"][0]["request"]
    assert sent["temperature"] == 0.7 and sent["top_k"] == 40 and trial["config"]["model_settings"]["max_tokens"] == 800
    assert "- Model settings (Candy Shop): temperature 0.7, top k 40" in trials.export_markdown(trial)
    assert trials.export_json(trial)["model_settings"]["temperature"] == 0.7


async def test_export_says_which_settings_the_server_was_not_sent(settings, dataset, lmstudio_url):
    project = open_project(dataset)
    settings.update(backend="lmstudio", base_url=lmstudio_url[0])
    job, trial_id, _ = start(project, settings, {"arms": ["writing-v2"], "seeds": [1], "images": "all"})
    await job.wait()
    trial = project.store.trial(trial_id)
    assert "min_p" not in trial["results"][0]["request"] and trial["results"][0]["request"]["top_k"] == 40
    assert "- Not sent to this model server, so the server's own value applied: min p" in trials.export_markdown(trial)
    assert trials.export_json(trial)["settings_not_sent_to_this_server"] == ["min_p"]


async def test_same_text_for_both_seeds_is_pointed_out(settings, dataset):
    make_image(dataset / "same.png", (90, 90, 90), tags="1girl, mock_same")
    project = open_project(dataset)
    project.store.pin(project.store.image_by_rel("same.png")["id"], True)
    job, trial_id, _ = start(project, settings, {"arms": ["writing-v2"], "images": "pins"})
    await job.wait()
    view = trials.detail(project.store.trial(trial_id))
    assert len(view["images"]) == 1 and view["same_text"] == 1
    assert all(r["same_text"] for r in view["images"][0]["cells"]["without|writing-v2"])


async def test_cancel_keeps_what_was_written(settings, dataset):
    project = open_project(dataset)
    settings["requests_at_once"] = 1          # one at a time against the real fake server, so Cancel lands mid-test
    job, trial_id, events = start(project, settings, {"arms": ["writing-v2"], "images": "all"})
    while job.done < 2:
        await asyncio.sleep(0.01)
    job.stop()
    await job.wait()
    trial = project.store.trial(trial_id)
    assert job.state == "stopped" and trial["state"] == "stopped"
    assert 2 <= len(trial["results"]) < 6 and "kept" in job.message


def fake_writer(monkeypatch, delay=0.05):
    """Stand in for the caption step: record how many requests overlap, and when each starts and ends."""
    seen = {"now": 0, "most": 0, "log": []}

    async def write(client, model, recipe, url, tags, note, seed, **kwargs):
        seen["now"] += 1
        seen["most"] = max(seen["most"], seen["now"])
        seen["log"].append(("start", bool(note), seed))
        await asyncio.sleep(delay)
        seen["now"] -= 1
        seen["log"].append(("end", bool(note), seed))
        return {"caption": f"caption {seed}", "thinking": "", "thought": False, "seconds": delay, "words": 2,
                "error": "", "request": {}, "shown": {"tags": 0, "hint": bool(note)}}

    monkeypatch.setattr(trials, "write_caption", write)
    return seen


async def test_several_captions_are_written_at_once_and_saved_in_a_steady_order(settings, dataset, monkeypatch):
    project = open_project(dataset)
    for image in project.store.images():
        project.store.update_image(image["id"], note="A hint.")
    seen = fake_writer(monkeypatch)
    settings["requests_at_once"] = 3
    job, trial_id, events = start(project, settings, {"arms": ["writing-v2"], "hints": "both", "images": "all"})
    await job.wait()
    assert job.state == "done" and job.done == 12 and seen["most"] == 3
    # Every hints-off caption is finished before the first hints-on caption starts.
    first_on = next(i for i, (kind, hinted, _) in enumerate(seen["log"]) if kind == "start" and hinted)
    assert all(not hinted for _, hinted, _ in seen["log"][:first_on])
    assert sum(1 for kind, hinted, _ in seen["log"][:first_on] if kind == "end") == 6
    results = project.store.trial(trial_id)["results"]
    assert [(r["hints"], r["rel"], r["seed"]) for r in results] == [
        (hinted, rel, seed) for hinted in (False, True) for rel in ("clash.png", "plain.png", "unsure.png") for seed in (1, 2)]
    # The page was told about each request in flight, not just one.
    assert max(len(e["in_flight"]) for e in events if e["type"] == "trial_progress") == 3
    assert job.status()["in_flight"] == [] and project.store.trial(trial_id)["config"]["at_once"] == 3


async def test_cancel_lets_the_captions_in_flight_finish_and_starts_no_more(settings, dataset, monkeypatch):
    project = open_project(dataset)
    seen = fake_writer(monkeypatch, delay=0.1)
    settings["requests_at_once"] = 2
    job, trial_id, _ = start(project, settings, {"arms": ["writing-v2"], "images": "all"})
    while not job.in_flight:
        await asyncio.sleep(0.005)
    job.stop()
    await job.wait()
    starts = [entry for entry in seen["log"] if entry[0] == "start"]
    assert len(starts) == 2 and job.state == "stopped"            # the two in flight, and nothing after Cancel
    assert len(project.store.trial(trial_id)["results"]) == 2 and "2 of 6" in job.message


def test_requests_at_once_is_kept_between_one_and_eight(settings):
    from candycaption.config import requests_at_once

    assert requests_at_once({}) == 4
    assert requests_at_once({"requests_at_once": 12}) == 8
    assert requests_at_once({"requests_at_once": 0}) == 4      # empty or zero means the default
    assert requests_at_once({"requests_at_once": -3}) == 1
    assert requests_at_once({"requests_at_once": "two"}) == 4


def test_a_test_that_cannot_start_says_why(settings, dataset):
    project = open_project(dataset)
    for body, words in (({"arms": []}, "at least one recipe"),
                        ({"arms": ["old-baseline"]}, "prompt writer"),
                        ({"arms": ["writing-v2"], "images": "pins"}, "Sampler Box is empty"),
                        ({"arms": ["writing-v2"], "seeds": [1, 1]}, "different seeds"),
                        ({"arms": ["writing-v2"], "hints": "maybe"}, "Hints")):
        with pytest.raises(trials.TrialError, match=words):
            trials.plan(project, body)


async def test_time_limit_stops_a_slow_request(settings, dataset, monkeypatch):
    project = open_project(dataset)
    image = project.store.image_by_rel("plain.png")

    async def slow(self, route, body, on_delta=None, on_think=None):
        await asyncio.sleep(5)

    monkeypatch.setattr(ModelClient, "send", slow)
    client = ModelClient(settings)
    try:
        result = await capstep.write_caption(client, "mock-captioner", recipes.get_recipe("writing-v2"),
                                             prepare_data_url(project.path(image), 512), "", "", 1, limit=0.05)
    finally:
        await client.close()
    assert "ran longer than" in result["error"] and result["caption"] == ""


# -- through the app ---------------------------------------------------------

def test_recipe_and_test_routes(settings, dataset, mock_url):
    from candycaption import server
    from candycaption.config import save_settings

    save_settings(settings)
    server.state.project = None
    server.state.trial_job = None
    with TestClient(server.app) as app:
        assert app.post("/api/dataset/open", json={"path": str(dataset)}).status_code == 200
        assert app.put("/api/settings", json={"requests_at_once": 20}).json()["settings"]["requests_at_once"] == 8
        assert app.put("/api/settings", json={"requests_at_once": 2}).json()["settings"]["requests_at_once"] == 2
        refused = app.put("/api/settings", json={"model_settings": {"top_p": 3}})
        assert refused.status_code == 422 and "Top P has to be between 0 and 1" in refused.json()["detail"]
        kept = app.put("/api/settings", json={"model_settings": {"temperature": 0.5}}).json()["settings"]["model_settings"]
        assert kept["temperature"] == 0.5 and kept["top_k"] == 40          # only the setting named changes
        assert app.get("/api/recipes").json()["model_settings"]["temperature"] == 0.5
        listed = app.get("/api/recipes").json()
        assert [r["id"] for r in listed["recipes"]] == ["prompt-c", "audit-b", "audit-b2", "own-tags", "style-tags", "critic", "style-2step", "character-2step", "character-full-2step", "concept-2step", "style", "character", "concept", "writing-v2", "old-baseline"]
        assert listed["recipes"][-1]["not_ready"] and listed["thinking_control"] == "chat_template_kwargs"
        assert listed["dataset_kind"] == "style" and listed["tag_recipe"] == "prompt-c"
        assert app.put("/api/recipes/writing-v2", json={"request": ""}).status_code == 422
        made = app.post("/api/recipes/writing-v2/duplicate", json={"name": "v3 try"}).json()
        assert made["id"] == "v3-try" and len(made["recipes"]) == 16
        assert app.post("/api/recipes/v3-try/default").status_code == 422          # any kind: no default to take
        app.put("/api/recipes/v3-try", json={"kind": "character"})
        assert app.post("/api/recipes/v3-try/default").json()["recipes"][-1]["default"]
        assert app.delete("/api/recipes/v3-try").status_code == 200
        assert next(r for r in app.get("/api/recipes").json()["recipes"] if r["id"] == "character-full-2step")["default"]

        page = app.get("/api/trials").json()
        assert [i["rel"] for i in page["images"]] == ["clash.png", "plain.png", "unsure.png"] and page["images"][1]["tags"] == 3
        image_id = page["images"][1]["id"]
        shown = app.post("/api/trials/request", json={"id": image_id, "recipe": "writing-v2", "hints": True}).json()
        assert shown["message"].startswith("Write the caption for this image.\n\nTags: 1girl, red_hair, blue_eyes")
        assert shown["body"]["messages"][0]["role"] == "system"

        refused = app.post("/api/trials/start", json={"arms": ["old-baseline"]})
        assert refused.status_code == 409 and "prompt writer" in refused.json()["detail"]
        assert app.post("/api/trials/start", json={"arms": ["writing-v2"], "seeds": [1], "label": "first"}).status_code == 200
        for _ in range(400):
            page = app.get("/api/trials").json()
            if page["job"]["state"] != "running":
                break
            import time
            time.sleep(0.02)
        assert page["job"]["state"] == "done" and page["trials"][0]["label"] == "first" and page["trials"][0]["count"] == 3
        trial_id = page["trials"][0]["id"]
        assert len(app.get(f"/api/trials/{trial_id}").json()["images"]) == 3
        text = app.get(f"/api/trials/{trial_id}/export")
        assert text.headers["content-disposition"] == 'attachment; filename="first.md"' and "### clash.png" in text.text
        assert app.get(f"/api/trials/{trial_id}/export?format=json").json()["test"] == "first"
        assert app.delete(f"/api/trials/{trial_id}").json()["trials"] == []
    server.state.project = None
    server.state.trial_job = None
