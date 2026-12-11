"""Build piece 5: Candy Factory (Run), the caption step over a whole folder."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from candycaption import factory, recipes, tagcheck
from candycaption.dataset import Project

from conftest import make_image


def open_project(folder):
    project = Project(folder)
    project.scan()
    return project


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "set"
    folder.mkdir()
    make_image(folder / "a (1).png", (200, 60, 60), tags="kandy, 1girl, apron, mock_wrong")
    make_image(folder / "a (2).png", (60, 200, 60), tags="kandy, 1girl, mermaid")
    make_image(folder / "a (10).png", (60, 60, 200), tags="kandy, 1girl, mock_error")
    return folder


async def run(project, settings, scope="new", events=None, recipe=None):
    job = factory.CaptionRun(project, settings, (events.append if events is not None else lambda e: None))
    job.start(factory.todo(project, scope), recipe or factory.caption_recipe(project.store.settings()))
    await job.wait()
    return job


def record(project, rel):
    return project.store.image_by_rel(rel).get("captionrun") or {}


def test_the_recipe_is_the_kinds_default_unless_one_is_picked(data_dir):
    assert factory.caption_recipe({"prefill_id": "character"})["id"] == "character-full-2step" # the two-step recipes are the defaults
    assert factory.caption_recipe({})["id"] == "style-2step"
    assert factory.caption_recipe({"prefill_id": "style", "caption_recipe": "writing-v2"})["id"] == "writing-v2"
    assert factory.caption_recipe({"prefill_id": "style", "caption_recipe": "style"})["id"] == "style"          # the one-request recipe is still there
    assert factory.caption_recipe({"prefill_id": "style", "caption_recipe": "prompt-c"})["id"] == "style-2step"   # not a caption recipe


async def test_the_run_writes_every_caption_into_the_app_and_no_file(settings, folder):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy", "caption_recipe": "writing-v2"})
    project.store.update_image(project.store.image_by_rel("a (2).png")["id"], note="She is a mermaid.")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    events = []
    settings["requests_at_once"] = 2
    job = await run(project, settings, events=events)
    assert job.state == "done" and job.done == 3 and job.failed == 1
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before           # piece 4 writes the files
    one = record(project, "a (2).png")
    assert one["caption"] and one["recipe"]["id"] == "writing-v2" and one["hint"] == "She is a mermaid."
    assert one["tags"] == "1girl, mermaid" and one["tags_from"] == "tag file (not checked)"   # never the trigger word
    assert one["message"].endswith("Note from the owner: She is a mermaid.") and one["thinking_asked"] is True
    assert one["request"]["messages"][0]["content"] == recipes.get_recipe("writing-v2")["system"]
    assert "seed" not in one["request"]                                            # seeds are fixed only in tests
    failed = record(project, "a (10).png")
    assert failed["error"] and not failed["caption"]                               # marked, not retried
    assert any(e["type"] == "factory_progress" and len(e["in_flight"]) == 2 for e in events)
    # Only the failed image is left to do.
    assert [i["rel"] for i in factory.todo(project, "new")] == ["a (10).png"]
    assert len(factory.todo(project, "all")) == 3


async def test_the_caption_reads_the_reviewed_tags(settings, folder):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy", "caption_recipe": "writing-v2"})
    tag_job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    tag_job.start("check", tag_job.check_todo("new"))
    await tag_job.wait()
    await run(project, settings)
    one = record(project, "a (1).png")
    assert one["tags_from"] == "reviewed" and one["tags"] == "1girl, apron"        # the check removed mock_wrong
    # A changed tag file puts the review out of date: the caption then reads the file, and says so.
    (folder / "a (2).txt").write_text("kandy, 1girl, mermaid, tail", encoding="utf-8")
    image = project.store.image_by_rel("a (2).png")
    tags, source, _ = factory.image_input(project, image)
    assert tags == "1girl, mermaid, tail" and source.startswith("tag file (the tag check is out of date")


async def test_a_changed_hint_or_tag_marks_the_caption_out_of_date(settings, folder):
    project = open_project(folder)
    await run(project, settings)
    image = project.store.image_by_rel("a (1).png")
    assert factory.out_of_date(project, image) == ""
    project.store.update_image(image["id"], note="A new hint.")
    assert factory.out_of_date(project, project.store.image_by_rel("a (1).png")) == "the hint changed"
    (folder / "a (2).txt").write_text("kandy, 1girl", encoding="utf-8")
    rows = {r["rel"]: r for r in factory.rows(project, [])}
    assert rows["a (2).png"]["stale"] == "the tags changed" and rows["a (1).png"]["stale"]
    assert sorted(i["rel"] for i in factory.todo(project, "new")) == ["a (1).png", "a (10).png", "a (2).png"]


async def test_the_code_checks_flag_and_leave_the_caption_alone(settings, folder):
    project = open_project(folder)
    await run(project, settings)
    image = project.store.image_by_rel("a (1).png")
    caption = "A girl seems happy. A watermark is in the corner."
    project.store.update_image(image["id"], captionrun={**image["captionrun"], "caption": caption})
    row = next(r for r in factory.rows(project, ["watermark"]) if r["rel"] == "a (1).png")
    assert row["caption"] == caption and [f["kinds"] for f in row["flags"]] == [["hedge"], ["banned"]]


def slow_writer(monkeypatch, delay=0.05):
    seen = {"started": []}

    async def write(client, model, recipe, url, tags, note, seed, **kwargs):
        seen["started"].append(tags)
        await asyncio.sleep(delay)
        return {"caption": "A girl.", "thinking": "", "thought": False, "seconds": delay, "words": 2, "error": "",
                "request": {}, "shown": {"tags": 1, "hint": False}}

    monkeypatch.setattr(factory, "write_caption", write)
    return seen


async def test_pause_lets_the_captions_in_flight_finish_and_resume_goes_on(settings, folder, monkeypatch):
    project = open_project(folder)
    seen = slow_writer(monkeypatch)
    settings["requests_at_once"] = 1
    job = factory.CaptionRun(project, settings, lambda e: None)
    job.start(factory.todo(project, "new"), recipes.get_recipe("writing-v2"))
    while not job.in_flight:
        await asyncio.sleep(0.005)
    job.pause()
    assert job.status()["pausing"]
    while job.state != "paused":
        await asyncio.sleep(0.01)
    assert job.done == 1 and len(seen["started"]) == 1 and job.busy
    await asyncio.sleep(0.1)
    assert len(seen["started"]) == 1                           # nothing new starts while paused
    job.resume()
    await job.wait()
    assert job.state == "done" and job.done == 3


async def test_cancel_keeps_what_was_written(settings, folder, monkeypatch):
    project = open_project(folder)
    slow_writer(monkeypatch)
    settings["requests_at_once"] = 1
    job = factory.CaptionRun(project, settings, lambda e: None)
    job.start(factory.todo(project, "new"), recipes.get_recipe("writing-v2"))
    while not job.in_flight:
        await asyncio.sleep(0.005)
    job.pause()
    while job.state != "paused":
        await asyncio.sleep(0.01)
    job.stop()                                                 # a paused run can be cancelled too
    await job.wait()
    assert job.state == "stopped" and job.done == 1 and "1 of 3" in job.message


def test_a_run_that_cannot_start_says_why(settings, folder):
    project = open_project(folder)
    job = factory.CaptionRun(project, {**settings, "model": ""}, lambda e: None)
    with pytest.raises(factory.FactoryError, match="No model"):
        job.start(factory.todo(project, "new"), recipes.get_recipe("writing-v2"))
    job = factory.CaptionRun(project, settings, lambda e: None)
    with pytest.raises(factory.FactoryError, match="needs your concept"):
        job.start(factory.todo(project, "new"), recipes.get_recipe("concept"))
    with pytest.raises(factory.FactoryError, match="up to date"):
        job.start([], recipes.get_recipe("writing-v2"))


def test_candy_factory_routes(settings, folder):
    import time

    from candycaption import server
    from candycaption.config import save_settings

    save_settings(settings)
    server.state.project = None
    server.state.factory = None
    with TestClient(server.app) as app:
        assert app.post("/api/dataset/open", json={"path": str(folder)}).status_code == 200
        page = app.get("/api/factory").json()
        assert page["kind"] == "style" and page["recipe"] == "style-2step" and page["steps"]["to_write"] == 3
        assert page["steps"]["tagged"] == 3 and page["steps"]["to_check"] == 3 and page["job"]["state"] == "idle"
        assert all(r["step"] != "tags" for r in recipes.load_recipes() if r["id"] in [x["id"] for x in page["recipes"]])
        page = app.put("/api/factory/settings", json={"kind": "concept"}).json()
        assert page["recipe"] == "concept-2step" and "needs your concept" in page["recipe_not_ready"]
        refused = app.post("/api/factory/start", json={})
        assert refused.status_code == 409 and "needs your concept" in refused.json()["detail"]
        assert app.put("/api/factory/settings", json={"kind": "dog"}).status_code == 422
        page = app.put("/api/factory/settings", json={"recipe": "writing-v2"}).json()
        assert page["recipe"] == "writing-v2"
        assert app.post("/api/factory/pause").status_code == 409
        assert app.post("/api/factory/start", json={"scope": "new"}).status_code == 200
        for _ in range(400):
            status = app.get("/api/factory/status").json()
            if status["job"]["state"] != "running":
                break
            time.sleep(0.02)
        page = app.get("/api/factory").json()
        assert page["job"]["state"] == "done" and page["steps"]["written"] == 2 and page["steps"]["failed"] == 1
        one = next(r for r in page["images"] if r["rel"] == "a (1).png")
        sent = app.get(f"/api/factory/{one['id']}/request").json()
        assert sent["recipe"]["id"] == "writing-v2" and sent["message"].startswith("Write the caption for this image.")
        assert app.get(f"/api/factory/{one['id']}/request").status_code == 200
        assert app.post("/api/factory/jump").status_code == 404
    server.state.project = None
    server.state.factory = None


# -- piece 4: saving to the files, and the step-by-step export ------------------------------------

async def test_saving_writes_the_captions_and_reviewed_tags_and_keeps_the_old_files(settings, folder):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy", "caption_recipe": "writing-v2"})
    (folder / "a (2)_nl.txt").write_text("An old caption.\n", encoding="utf-8")
    tag_job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    tag_job.start("check", tag_job.check_todo("new"))
    await tag_job.wait()
    await run(project, settings)
    plan = factory.save_plan(project)
    assert (plan["new"], plan["replace"], plan["same"]) == (1, 1, 0) and plan["skipped"]["failed"] == ["a (10).png"]
    assert plan["tags"] == 1                                    # a (1): the check took mock_wrong out
    result = factory.save_files(project)
    assert result["captions"] == 2 and result["replaced"] == 1 and result["tags"]["saved"] == 1
    one = project.store.image_by_rel("a (1).png")
    assert (folder / "a (1)_nl.txt").read_text(encoding="utf-8").strip() == one["captionrun"]["caption"]
    assert (folder / "a (1).txt").read_text(encoding="utf-8").strip() == "kandy, 1girl, apron"   # the trigger stays first
    two = project.store.image_by_rel("a (2).png")
    assert [h["old"] for h in project.store.history(two["id"]) if h["kind"] == "caption"] == ["An old caption."]
    assert not (folder / "a (10)_nl.txt").exists()              # the failed one is left alone
    rows = {r["rel"]: r for r in factory.rows(project, [])}
    assert rows["a (1).png"]["file"] == "same" and rows["a (1).png"]["saved_at"] and not rows["a (1).png"]["stale"]
    # Saving again changes nothing; a hand edit to a file shows as other text.
    assert factory.save_files(project)["captions"] == 0
    (folder / "a (2)_nl.txt").write_text("Edited by hand.", encoding="utf-8")
    assert {r["rel"]: r for r in factory.rows(project, [])}["a (2).png"]["file"] == "other"


async def test_cut_off_and_out_of_date_captions_are_not_saved(settings, folder):
    project = open_project(folder)
    await run(project, settings)
    one = project.store.image_by_rel("a (1).png")
    project.store.update_image(one["id"], captionrun={**one["captionrun"], "error": "The caption was cut off at the token limit."})
    two = project.store.image_by_rel("a (2).png")
    project.store.update_image(two["id"], note="A new hint.")
    plan = factory.save_plan(project)
    assert plan["skipped"]["cut off"] == ["a (1).png"] and plan["skipped"]["out of date"] == ["a (2).png"]
    assert factory.save_files(project)["captions"] == 0
    assert not list(folder.glob("*_nl.txt"))


async def test_the_step_by_step_export_holds_every_step(settings, folder):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy"})
    project.store.update_image(project.store.image_by_rel("a (1).png")["id"], note="An apron.")
    tag_job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    tag_job.start("check", tag_job.check_todo("new"))
    await tag_job.wait()
    await run(project, settings, recipe=recipes.get_recipe("writing-v2"))
    data = factory.export_json(project, settings, ["watermark"])
    first = data["images"][0]
    assert first["rel"] == "a (1).png" and first["hint"] == "An apron."
    assert first["tags"]["held_back"] == ["kandy"] and "mock_wrong" not in first["tags"]["final_tags"]
    assert first["caption"]["tags_from"] == "reviewed" and first["caption"]["request"] and first["caption_file"] == "none yet"
    text = factory.export_markdown(project, settings, ["watermark"])
    assert "## a (1).png" in text and "- Held back (the trigger word): kandy" in text and "KEEP:" in text
    assert "- Caption: not written yet" not in text.split("## a (2).png")[0]


def test_save_and_export_routes(settings, folder):
    import time

    from candycaption import server
    from candycaption.config import save_settings

    save_settings(settings)
    server.state.project = None
    server.state.factory = None
    with TestClient(server.app) as app:
        app.post("/api/dataset/open", json={"path": str(folder)})
        app.put("/api/factory/settings", json={"recipe": "writing-v2"})
        app.post("/api/factory/start", json={})
        for _ in range(400):
            if app.get("/api/factory/status").json()["job"]["state"] != "running":
                break
            time.sleep(0.02)
        page = app.get("/api/factory").json()
        assert page["save"]["new"] == 2 and page["steps"]["in_files"] == 0
        saved = app.post("/api/factory/save", json={}).json()
        assert saved["result"]["captions"] == 2 and saved["steps"]["in_files"] == 2 and saved["save"]["new"] == 0
        exported = app.get("/api/factory/export")
        assert exported.headers["content-disposition"].startswith('attachment; filename="set step by step') and "## a (1).png" in exported.text
        assert app.get("/api/factory/export?format=json").json()["images"][0]["caption_file"] == "holds this caption"
    server.state.project = None
    server.state.factory = None


# -- known facts: a hint for the whole dataset (owner, 6 December) --------------------------------

async def test_known_facts_go_with_the_tag_check_and_the_caption_and_mark_them_out_of_date(settings, folder):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "known_facts": "Every image shows Senko,\n a fox girl.",
                                 "caption_recipe": "writing-v2"})
    tag_job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    tag_job.start("check", tag_job.check_todo("new"))
    await tag_job.wait()
    one = record(project, "a (1).png")
    sent = project.store.image_by_rel("a (1).png")["tagcheck"]["check"]["request"]["messages"][1]["content"][1]["text"]
    assert "Facts about every image in this dataset, from the owner: Every image shows Senko, a fox girl." in sent
    await run(project, settings)
    one = record(project, "a (1).png")
    assert one["facts"] == "Every image shows Senko, a fox girl." and one["shown"]["facts"]
    assert one["message"].split("\n\n")[2].startswith("Facts about every image")       # request, tags, facts, hint
    # Changing the facts puts both steps out of date; nothing is redone by itself.
    project.store.save_settings({**project.store.settings(), "known_facts": "Every image shows Senko."})
    image = project.store.image_by_rel("a (1).png")
    assert "the dataset hint changed" in factory.out_of_date(project, image)
    assert "the dataset hint changed" in next(r for r in tagcheck.review_rows(project) if r["rel"] == "a (1).png")["stale"]
    # The old baseline sends none, as it was run by hand; a recipe can drop the line to test without facts.
    assert "Facts about" not in recipes.user_text(recipes.get_recipe("old-baseline"), "1girl", "", "Some fact.")
    with pytest.raises(recipes.RecipeError, match=r"\{facts\}"):
        recipes.save_recipe("writing-v2", {"facts_line": "Facts follow"})
