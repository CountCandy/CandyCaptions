"""Build piece 6, first part: the Sorting Table (Review), the captions worth a look first, as plain paragraphs."""

import pytest
from fastapi.testclient import TestClient

from candycaption import factory, recipes, sorting

from conftest import make_image
from test_factory import open_project, run


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "set"
    folder.mkdir()
    make_image(folder / "a (1).png", (200, 60, 60), tags="1girl, apron")
    make_image(folder / "a (2).png", (60, 200, 60), tags="1girl, mermaid")
    make_image(folder / "a (3).png", (90, 90, 200), tags="1girl")
    make_image(folder / "a (10).png", (60, 60, 200), tags="1girl, mock_error")
    make_image(folder / "old.png", (90, 200, 90), tags="1girl")
    (folder / "old_nl.txt").write_text("A girl from the old run.\n", encoding="utf-8")
    make_image(folder / "none.png", (20, 20, 20), tags="1girl")
    return folder


async def written(settings, folder):
    project = open_project(folder)
    for rel in ("a (1).png", "a (2).png", "a (3).png", "old.png"):
        project.store.update_image(project.store.image_by_rel(rel)["id"], note="A hint.")
    job = factory.CaptionRun(project, settings, lambda e: None)
    job.start(factory.todo(project, "new", [i["id"] for i in project.store.images() if i["rel"] != "old.png"]), recipes.get_recipe("writing-v2"))
    await job.wait()
    return project


async def test_the_ones_worth_a_look_come_first(settings, folder):
    project = await written(settings, folder)
    one = project.store.image_by_rel("a (1).png")
    project.store.update_image(one["id"], captionrun={**one["captionrun"], "caption": "A girl seems happy."})
    two = project.store.image_by_rel("a (2).png")
    project.store.update_image(two["id"], note="A changed hint.")
    table = sorting.rows(project, [])
    assert [r["rel"] for r in table] == ["a (1).png", "a (10).png", "a (2).png", "none.png", "a (3).png", "old.png"]
    by = {r["rel"]: r for r in table}
    assert by["a (1).png"]["reasons"] == ["flagged"] and by["a (1).png"]["where"] == "app"
    assert by["a (10).png"]["reasons"] == ["failed", "no hint"] and by["a (10).png"]["text"] == ""
    assert by["a (2).png"]["reasons"] == ["out of date"]
    assert by["old.png"]["where"] == "file" and not by["old.png"]["from_run"] and by["old.png"]["text"] == "A girl from the old run."
    assert by["none.png"]["reasons"] == ["no hint"] and by["none.png"]["text"]          # written, but with no hint
    counts = sorting.counts(table)
    assert counts["all"] == 6 and counts["flagged"] == 1 and counts["out_of_date"] == 1
    # Marking one as looked at moves it to the end of the list.
    sorting.mark_looked(project, one["id"], True)
    assert sorting.rows(project, [])[-1]["rel"] == "a (1).png"
    assert [r["rel"] for r in sorting.rows(project, [], "name")][:3] == ["a (1).png", "a (2).png", "a (3).png"]


async def test_an_edit_goes_into_the_file_and_the_run_keeps_it(settings, folder):
    project = await written(settings, folder)
    one = project.store.image_by_rel("a (3).png")
    model = one["captionrun"]["caption"]
    factory.save_files(project)
    sorting.edit_caption(project, one["id"], "A girl stands  in a field.")
    assert (folder / "a (3)_nl.txt").read_text(encoding="utf-8").strip() == "A girl stands in a field."
    record = project.store.image(one["id"])["captionrun"]
    assert record["caption"] == "A girl stands in a field." and record["model_caption"] == model and record["edited"]
    assert [h["old"] for h in project.store.history(one["id"]) if h["kind"] == "caption"] == [model]
    # Saving from Candy Factory keeps the owner's edit: nothing to write.
    assert factory.save_plan(project)["replace"] == 0 and factory.save_files(project)["captions"] == 0
    # An old caption with no run record is edited in its file alone.
    old = project.store.image_by_rel("old.png")
    sorting.edit_caption(project, old["id"], "A girl, edited.")
    assert (folder / "old_nl.txt").read_text(encoding="utf-8").strip() == "A girl, edited." and not project.store.image(old["id"]).get("captionrun")
    with pytest.raises(sorting.SortingError, match="cannot be empty"):
        sorting.edit_caption(project, one["id"], "   ")


async def test_an_edit_clears_a_cut_off_mark(settings, folder):
    project = await written(settings, folder)
    one = project.store.image_by_rel("a (1).png")
    project.store.update_image(one["id"], captionrun={**one["captionrun"], "error": "The caption was cut off at the token limit."})
    assert next(r for r in sorting.rows(project, []) if r["rel"] == "a (1).png")["reasons"] == ["cut off"]
    sorting.edit_caption(project, one["id"], "A finished caption.")
    assert next(r for r in sorting.rows(project, []) if r["rel"] == "a (1).png")["reasons"] == []
    assert factory.to_save(project, project.store.image(one["id"])) == ""


def test_sorting_table_routes(settings, folder):
    import time

    from candycaption import server
    from candycaption.config import save_settings

    save_settings(settings)
    server.state.project = None
    server.state.factory = None
    with TestClient(server.app) as app:
        app.post("/api/dataset/open", json={"path": str(folder)})
        page = app.get("/api/sorting").json()
        assert [r["rel"] for r in page["rows"]] == ["old.png"]                 # only the old caption file so far
        app.put("/api/factory/settings", json={"recipe": "writing-v2"})
        old = page["rows"][0]
        assert app.post("/api/factory/start", json={"ids": [old["id"]]}).status_code == 200   # "Write it again"
        for _ in range(400):
            if app.get("/api/factory/status").json()["job"]["state"] != "running":
                break
            time.sleep(0.02)
        page = app.get("/api/sorting").json()
        row = page["rows"][0]
        assert row["from_run"] and row["file_differs"] and row["text"] == "A girl from the old run."   # the file is shown
        edited = app.put(f"/api/sorting/{row['id']}/caption", json={"text": "A girl in a field."}).json()
        assert edited["text"] == "A girl in a field." and edited["edited"] and not edited["file_differs"]
        assert app.put(f"/api/sorting/{row['id']}/caption", json={"text": ""}).status_code == 409
        assert app.post(f"/api/sorting/{row['id']}/looked", json={"looked": True}).json()["looked"]
        assert app.get("/api/sorting/count").json()["to_look"] == 0
        history = app.get(f"/api/sorting/{row['id']}/history").json()["history"]
        assert history[0]["old"] == "A girl from the old run."
    server.state.project = None
    server.state.factory = None
