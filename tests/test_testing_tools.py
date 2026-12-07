"""Build piece 7, the rest of the testing tools: tag-check tests with replayed tag notes, the one-change
warning, and the tagger's threshold lists."""

import pytest
from fastapi.testclient import TestClient

from candycaption import recipes, tagcheck, thresholds, trials
from candycaption.dataset import Project
from candycaption.tagger import CHARACTER, GENERAL

from conftest import make_image


def open_project(folder):
    project = Project(folder)
    project.scan()
    return project


@pytest.fixture
def tagged(tmp_path):
    folder = tmp_path / "tagged"
    folder.mkdir()
    make_image(folder / "floof (2).png", (200, 60, 60), tags="kandy, 1girl, fox ears, mock_wrong, apron")
    make_image(folder / "Yas (11).png", (60, 200, 60), tags="1girl, mermaid, mock_skip")
    make_image(folder / "untagged.png", (90, 90, 90))
    return folder


async def run_test(project, settings, body):
    events = []
    job = trials.TrialJob(project, settings, events.append)
    trial_id = job.start("try", trials.plan(project, body))
    await job.wait()
    return job, project.store.trial(trial_id)


THINKING_TEST = {"kind": "tags", "hints": "with", "seeds": [1],
                 "tag_arms": [{"recipe": "prompt-c", "check": True, "notes": True}, {"recipe": "prompt-c", "check": False, "notes": False}]}


# -- tag-check tests ----------------------------------------------------------------------------

async def test_every_arm_gets_the_same_tag_notes_and_nothing_in_label_maker_changes(settings, tagged):
    project = open_project(tagged)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy"})
    floof = project.store.image_by_rel("floof (2).png")
    # Tag notes written in Label Maker, with no check made there yet.
    project.store.update_image(floof["id"], tagcheck={"notes": "remove apron. add slit pupils"})
    job, trial = await run_test(project, settings, THINKING_TEST)
    assert job.state == "done" and len(trial["results"]) == 4            # two tagged images, two arms; the untagged one is left out
    assert trial["config"]["notes"] == {str(floof["id"]): "remove apron. add slit pupils"}
    mine = [r for r in trial["results"] if r["rel"] == "floof (2).png"]
    for r in mine:
        # The trigger word is never sent, and stays.
        assert "kandy" not in str(r["check"]["request"]) and r["held"] == ["kandy"] and "kandy" in r["after_notes"]
        assert r["by_check"]["removed"] == ["mock_wrong"]
        # The same notes, continuing that arm's own chat: its own first reply comes before them.
        messages = r["notes_round"]["request"]["messages"]
        assert messages[-1]["content"] == "remove apron. add slit pupils"
        assert messages[-2] == {"role": "assistant", "content": r["check"]["reply"]}
        assert r["by_notes"] == {"added": ["slit pupils"], "removed": ["apron"]}
    assert [r["check"]["thinking"] for r in mine] == [True, False] and [r["notes_round"]["thinking"] for r in mine] == [True, False]
    # An image without notes gets the check only.
    yas = next(r for r in trial["results"] if r["rel"] == "Yas (11).png")
    assert yas["notes_round"] is None and yas["after_notes"] is None and yas["check"]["settled"]["unplaced"] == ["mock_skip"]
    # Label Maker's own review and the tag files are untouched.
    assert project.store.image(floof["id"])["tagcheck"] == {"notes": "remove apron. add slit pupils"}
    assert (tagged / "floof (2).txt").read_text(encoding="utf-8").startswith("kandy, 1girl, fox ears, mock_wrong")
    d = trials.detail(trial)
    assert d["kind"] == "tags" and d["warnings"] == []
    row = next(s for s in d["summary"] if s["arm"] == "arm1")
    assert row["removed"] == 1 and row["notes_sent"] == 1 and row["unplaced"] == 1 and row["notes_did_nothing"] == 0
    text = trials.export_markdown(trial)
    assert "Tag notes replayed in every arm: the tag notes in Label Maker (Tags)" in text and "Removed by the notes: apron" in text
    assert trials.export_json(trial)["results"][0]["notes"] == "remove apron. add slit pupils"


async def test_a_later_test_can_replay_an_earlier_tests_notes(settings, tagged):
    project = open_project(tagged)
    floof = project.store.image_by_rel("floof (2).png")
    project.store.update_image(floof["id"], tagcheck={"notes": "remove apron"})
    _, first = await run_test(project, settings, {**THINKING_TEST, "tag_arms": THINKING_TEST["tag_arms"][:1]})
    # The box in Label Maker changes afterwards; the earlier test's notes are what is replayed.
    project.store.update_image(floof["id"], tagcheck={"notes": "add wings"})
    _, again = await run_test(project, settings, {**THINKING_TEST, "notes": str(first["id"])})
    assert again["config"]["notes"] == {str(floof["id"]): "remove apron"}
    assert again["config"]["notes_from"] == 'the notes saved with the test "try"'
    _, none = await run_test(project, settings, {**THINKING_TEST, "notes": "none"})
    assert all(r["notes_round"] is None for r in none["results"])


def test_a_tag_test_refuses_what_it_cannot_run(tagged):
    project = open_project(tagged)
    with pytest.raises(trials.TrialError, match="caption recipe"):
        trials.plan(project, {"kind": "tags", "tag_arms": [{"recipe": "writing-v2"}]})
    with pytest.raises(trials.TrialError, match="Two arms are the same"):
        trials.plan(project, {"kind": "tags", "tag_arms": [{"recipe": "prompt-c"}, {"recipe": "prompt-c"}]})
    with pytest.raises(trials.TrialError, match="is gone"):
        trials.plan(project, {**THINKING_TEST, "notes": "999"})
    # And a caption test still refuses a tag-check prompt.
    with pytest.raises(trials.TrialError, match="tag-check recipe"):
        trials.plan(project, {"arms": ["prompt-c"]})


# -- the one-change warning ------------------------------------------------------------------------

def test_arms_that_differ_in_more_than_one_thing_are_warned_about():
    v2 = recipes.get_recipe("writing-v2")
    # One change: thinking.
    copy = recipes.duplicate_recipe("writing-v2", "v2 without thinking")
    recipes.save_recipe(copy["id"], {"thinking": {"caption": False}})
    assert trials.warnings_for({"arms": ["writing-v2", copy["id"]]}) == []
    # Two changes: thinking and the request.
    recipes.save_recipe(copy["id"], {"request": "Describe this image."})
    [warning] = trials.warnings_for({"arms": ["writing-v2", copy["id"]]})
    assert "differ in 2 things (the request, thinking)" in warning and v2["name"] in warning
    # Thinking on for both against off for both is one change for tag arms: the thinking test itself.
    assert trials.warnings_for(THINKING_TEST) == []
    tag_copy = recipes.duplicate_recipe("prompt-c", "C with a request")
    recipes.save_recipe(tag_copy["id"], {"request": "Check these tags."})
    [warning] = trials.warnings_for({"kind": "tags", "tag_arms": [{"recipe": "prompt-c"}, {"recipe": tag_copy["id"], "check": False, "notes": False}]})
    assert "differ in 2 things (the request, thinking)" in warning


# -- the threshold lists -------------------------------------------------------------------------------

def test_threshold_lists_come_from_the_recorded_confidences():
    image = {"id": 1, "rel": "a.png", "tagging": {"scores": {
        "1girl": 0.98, "fox ears": 0.62, "apron": 0.41, "blurry": 0.2, "watermark": 0.9, "senko (sewayaki kitsune no senko-san)": 0.72}}}
    kinds = {"1girl": GENERAL, "fox ears": GENERAL, "apron": GENERAL, "blurry": GENERAL, "watermark": GENERAL,
             "senko (sewayaki kitsune no senko-san)": CHARACTER}
    row = thresholds.image_lists(image, kinds, ["watermark"])
    assert [t["tag"] for t in row["general"]] == ["1girl", "fox ears", "apron"]           # the never list applies; 20% is below every level
    assert [t["drops_at"] for t in row["general"]] == [None, 0.65, 0.45]
    assert row["general_counts"] == [3, 2, 2, 1, 1]
    assert row["character"] == [{"tag": "senko (sewayaki kitsune no senko-san)", "score": 0.72, "drops_at": 0.8}]
    assert row["character_counts"] == [1, 1, 1, 0] and not row["partial"]
    # A record written with only the tags that made it into the file is marked: its lower levels are not known.
    assert thresholds.image_lists({"id": 2, "rel": "b.png", "tagging": {"scores": {"1girl": 0.9, "smile": 0.4}}}, kinds, [])["partial"]
    assert not thresholds.image_lists({"id": 3, "rel": "c.png"}, kinds, [])["recorded"]


def test_threshold_routes_list_and_export(tagged):
    from candycaption import server

    project = open_project(tagged)
    floof = project.store.image_by_rel("floof (2).png")
    project.store.update_image(floof["id"], tagging={"scores": {"1girl": 0.95, "fox ears": 0.5}})
    with TestClient(server.app) as client:
        assert client.post("/api/dataset/open", json={"path": str(tagged)}).status_code == 200
        data = client.get("/api/thresholds").json()
        assert data["general_totals"] == [2, 2, 1, 1, 1] and "Yas (11).png" in data["missing"]
        text = client.get("/api/thresholds/export").text
        assert "drop out at 55%: fox ears (50%)" in text
        assert client.get("/api/thresholds/export?format=json").json()["general_levels"] == [0.35, 0.45, 0.55, 0.65, 0.75]
