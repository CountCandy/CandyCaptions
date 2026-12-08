"""The hybrid tagging systems: three taggers, a vote, and the model's audit of what they did not agree on.
The taggers are faked here (the real ones are PyTorch models); the audit goes to the mock model server."""

import pytest

from candycaption import multitag, tagcheck
from candycaption.dataset import Project

from conftest import make_image

CFG = multitag.config({})


def models(**by):
    """{"pixai": {tag: score or (score, kind)}, ...} as the store keeps it."""
    return {m: {"seconds": 0.5, "tags": {t: list(v) if isinstance(v, tuple) else [v, "general"] for t, v in tags.items()}}
            for m, tags in by.items()}


# What each fake tagger says about the two test images, told apart by their color.
RED = models(
    pixai={"1girl": 0.99, "solo": 0.95, "fox_ears": 0.9, "blue_eyes": 0.5, "green_eyes": 0.3, "mock_wrong_hat": 0.3, "paper": 0.4,
           "holding_paper": 0.35, "senko_(sewayaki_kitsune_no_senko-san)": (0.9, "character"), "artist_name": (0.5, "style"),
           "sensitive": (0.6, "rating"), "general": (0.5, "rating"), "watermark": 0.9},
    canary={"1girl": 0.98, "solo": 0.9, "fox_ears": 0.8, "blue_eyes": 0.6, "mock_wrong_hat": 0.5, "wind": 0.3, "upper_body": 0.5,
            "watermark": 0.9, "kandy": 0.9},
    convnext={"1girl": 0.97, "solo": 0.9, "blue_eyes": 0.4, "starfish": 0.31, "apron": 0.2, "watermark": 0.9})
GREEN = models(pixai={"1girl": 0.9, "mock_json": 0.5}, canary={"1girl": 0.9}, convnext={"1girl": 0.9})


class FakeTagger:
    device = "cpu"

    def __init__(self, key):
        self.key = key

    def vocabulary(self):
        return [tagcheck.same(t) for t in RED[self.key]["tags"]] + ["wind"]

    def scores(self, image):
        source = RED if image.getpixel((0, 0))[0] > 150 else GREEN
        return {multitag.tidy(t): (v[0], v[1]) for t, v in source[self.key]["tags"].items()}


def loader(key, settings):
    return FakeTagger(key)


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "hybrid"
    path.mkdir()
    make_image(path / "red.png", (200, 60, 60))
    make_image(path / "green.png", (60, 200, 60))
    return path


def open_project(path):
    project = Project(path)
    project.scan()
    project.store.save_settings({**project.store.settings(), "trigger": "kandy", "tags_never": "watermark"})
    return project


async def run(project, settings, system, scope="new"):
    job = multitag.HybridJob(project, settings, lambda e: None, loader=loader)
    job.start(system, job.todo(scope, system))
    await job.wait()
    return job


def status_of(pool):
    return {pool["names"][k]: s for k, s in pool["status"].items()}


# -- the vote --------------------------------------------------------------------------------

def test_version_a_keeps_what_is_agreed_and_audits_the_rest():
    pool = multitag.sort_pool(RED, "hybrid-a", CFG, never=["watermark"])
    got = status_of(pool)
    assert got["1girl"] == "keep" and got["blue eyes"] == "keep"                 # 3 of 3
    assert got["fox ears"] == "audit" and "same family" in pool["why"]["fox ears"]     # PixAI and Canary only
    assert got["starfish"] == "audit" and got["mock wrong hat"] == "audit"       # one tagger; and an EVA02-only pair
    assert "wind" not in got and "apron" not in got and "green eyes" in got      # below their thresholds; 0.3 is above PixAI's
    assert "watermark" not in got                                                # the never list
    assert got["senko (sewayaki kitsune no senko-san)"] == "meta" and got["artist name"] == "meta"
    assert got["sensitive"] == "meta" and "general" not in got                   # only the surest rating
    # A tag the owner's hint states is kept, and never sent for removal.
    stated = multitag.sort_pool(RED, "hybrid-a", CFG, stated_text="A fox girl with fox ears and a starfish.")
    assert status_of(stated)["starfish"] == "keep" and status_of(stated)["fox ears"] == "keep"
    # Metadata the owner unticks is left out.
    assert "artist name" not in status_of(multitag.sort_pool(RED, "hybrid-a", {**CFG, "keep_meta": ["character"]}))


def test_version_b_drops_weak_lone_tags_and_groups_what_cannot_all_be_true():
    vocab = {m: {tagcheck.same(t) for t in RED[m]["tags"]} | {"wind", "starfish", "apron"} for m in multitag.MODELS}
    pool = multitag.sort_pool(RED, "hybrid-b", CFG, never=["watermark"], vocab=vocab)
    got = status_of(pool)
    assert got["wind"] == "drop" and "Canary alone at 0.30" in pool["why"]["wind"]      # 0.30 is under Canary's weak floor
    assert got["apron"] == "drop"                                                # ConvNeXtV2 alone at 0.20, the others silent
    assert got["starfish"] == "audit"                                            # 0.31 is not weak for ConvNeXtV2
    assert got["upper body"] == "framing"                                        # waits for the framing pick
    assert pool["conflicts"] == {"eye color": ["blue eyes", "green eyes"]} and got["green eyes"] == "conflict" and got["blue eyes"] == "keep"
    assert pool["line"]["mock wrong hat"] == "mock wrong hat [2/3 EVA02-only: PixAI 0.30, Canary 0.50]"
    # A lone weak tag the other two taggers do not even know is not dropped; a protected kind is not either.
    lonely = multitag.sort_pool(models(canary={"new 2026 tag": 0.3, "holding fan": 0.3}), "hybrid-b", CFG,
                                vocab={"pixai": {"x"}, "convnext": {"x", "holding fan"}})
    assert status_of(lonely) == {"new 2026 tag": "audit", "holding fan": "audit"}
    assert "do not know this tag" in lonely["why"]["new 2026 tag"]
    # All three leaning the same way agree, even under their own thresholds.
    # A character only the Canary knows is kept at its own threshold, and dropped below it.
    names = multitag.sort_pool(models(canary={"new girl (2026 show)": (0.7, "character"), "faint girl (show)": (0.55, "character")}), "hybrid-a", CFG)
    assert names["status"]["new girl (2026 show)"] == "meta" and "faint girl (show)" not in names["status"]
    assert multitag.sort_pool(models(canary={"faint girl (show)": (0.55, "character")}), "hybrid-b", CFG)["status"]["faint girl (show)"] == "meta"
    lean = multitag.sort_pool(models(pixai={"smile": 0.16}, canary={"smile": 0.2}, convnext={"smile": 0.16}), "hybrid-b", CFG)
    assert status_of(lean) == {"smile": "keep"}


# -- the model's answer ------------------------------------------------------------------------

def test_settling_version_a():
    pool = multitag.sort_pool(RED, "hybrid-a", CFG)
    settled = multitag.settle("hybrid-a", pool, {"remove": ["mock_wrong_hat", "1girl", "not a tag"]})
    assert settled["remove"] == ["mock wrong hat"] and "1girl" in settled["keep"]       # an agreed tag cannot be removed
    assert "not up for audit" in settled["notes"][0] and settled["whole"]
    # No readable answer: every tag stays.
    lost = multitag.settle("hybrid-a", pool, None)
    assert not lost["whole"] and not lost["remove"] and "mock wrong hat" in lost["keep"]
    assert multitag.read_json('Sure!\n```json\n{"remove": ["a"]}\n```') == {"remove": ["a"]} and multitag.read_json("no json") is None


def test_settling_version_b_picks_menus_and_cascades():
    pool = multitag.sort_pool(RED, "hybrid-b", CFG)
    settled = multitag.settle("hybrid-b", pool, {
        "objects_setting": {"remove": ["paper"]}, "pose_hands_expression": {"remove": []}, "clothing_attributes": {"remove": ["mock wrong hat"]},
        "conflicts": {"Eye Color": ["blue eyes"]}, "viewpoint": ["from above", "sideways", "pov", "from behind"], "framing": "full body"})
    assert set(settled["remove"]) == {"paper", "holding paper", "mock wrong hat", "green eyes", "upper body"}
    assert settled["by"]["holding paper"] == 'went with "paper"' and "blue eyes" in settled["by"]["green eyes"]
    assert settled["add"] == ["full body", "from above", "pov"]                  # the menu only, and two viewpoints at most
    assert any("sideways" in n for n in settled["notes"])
    # A framing outside the menu is left out, and the taggers' own framing tag then stays.
    odd = multitag.settle("hybrid-b", pool, {"framing": "extreme close-up", "conflicts": {}})
    assert "upper body" in odd["keep"] and odd["add"] == [] and any("not in the menu" in n for n in odd["notes"])
    assert any('picked nothing for "eye color"' in n for n in odd["notes"]) and "green eyes" in odd["keep"]


# -- the batch ---------------------------------------------------------------------------------

async def test_a_hybrid_run_makes_a_review_the_rest_of_the_app_understands(settings, folder):
    project = open_project(folder)
    job = await run(project, settings, "hybrid-a")
    assert job.state == "done" and job.done == 2 and job.failed == 1, job.message         # green's reply was not JSON
    red = project.store.image_by_rel("red.png")
    assert multitag.recorded(red) and red["multitag"]["models"]["canary"]["tags"]["fox ears"] == [0.8, "general"]
    record = red["tagcheck"]
    assert record["system"] == "hybrid-a" and record["held"] == ["kandy"] and record["original"][0] == "kandy"
    check = record["check"]
    assert check["settled"]["remove"] == ["mock wrong hat"] and "watermark" not in record["original"]
    request = str(check["request"])
    assert "kandy" not in request and "1girl" not in request and "fox ears" in request     # only the audit queue is sent; never the trigger
    assert check["reply"].startswith("KEEP: ") and check["audit_reply"].startswith("{")
    # No tag file was written, and the review is not out of date for lacking one.
    assert not (folder / "red.txt").exists()
    first, held = tagcheck.first_tags(project), tagcheck.held_tags(project)
    row = tagcheck.view(red, [], first, held, "")
    assert row["checked"] and row["system"] == "hybrid-a" and not row["stale"] and not row["in_file"]
    assert {"tag": "kandy", "how": "held"} in row["keep"] and [r["tag"] for r in row["remove"]] == ["mock wrong hat"]
    assert row["hybrid"]["why"]["fox ears"].startswith("PixAI and Canary only")
    # The reply that was not JSON kept everything and marked the image.
    green = tagcheck.view(project.store.image_by_rel("green.png"), [], first, held, "")
    assert green["failed"] and "not the JSON" in green["check"]["error"] and "mock json" in green["final"]
    # Tag notes continue from the result, as after a tag check.
    project.store.update_image(red["id"], tagcheck={**record, "notes": "remove starfish. add slit pupils"})
    notes = tagcheck.TagWorkJob(project, settings, lambda e: None)
    notes.start("notes", notes.notes_todo())
    await notes.wait()
    after = project.store.image_by_rel("red.png")["tagcheck"]
    final = tagcheck.final_tags(after, first, held)
    assert "starfish" not in final and "slit pupils" in final and final[0] == "kandy"
    assert after["notes_round"]["request"]["messages"][2] == {"role": "assistant", "content": check["reply"]}
    # Saving is the owner's step; afterwards the file holds the list and nothing is out of date.
    saved = tagcheck.save_tags(project)
    assert saved["saved"] == 2 and (folder / "red.txt").read_text(encoding="utf-8").startswith("kandy, ")
    assert not tagcheck.view(project.store.image_by_rel("red.png"), tagcheck.split_tags(project.read_tags(red)), first, held, "")["stale"]
    # A changed hint marks it out of date; nothing is redone by itself.
    project.store.update_image(red["id"], note="She holds a fan.")
    again = multitag.HybridJob(project, settings, lambda e: None, loader=loader)
    assert [i["rel"] for i in again.todo("new", "hybrid-a")] == ["red.png"]
    assert len(again.todo("new", "hybrid-b")) == 2                               # the other system has reviewed nothing yet


async def test_version_b_runs_from_the_same_tagger_scores(settings, folder):
    project = open_project(folder)
    await run(project, settings, "hybrid-a")
    calls = []

    def counting(key, s):
        calls.append(key)
        return FakeTagger(key)

    job = multitag.HybridJob(project, settings, lambda e: None, loader=counting)
    job.start("hybrid-b", job.todo("new", "hybrid-b"))
    await job.wait()
    assert job.state == "done" and calls == []                                   # the taggers are not run again
    record = project.store.image_by_rel("red.png")["tagcheck"]
    settled = record["check"]["settled"]
    assert record["system"] == "hybrid-b" and settled["add"] == ["full body", "from above"]
    assert {"mock wrong hat", "green eyes", "upper body"} <= set(settled["remove"])
    assert {"tag": "wind", "why": "weak: Canary alone at 0.30"} in record["check"]["hybrid"]["dropped"]
    assert "wind" not in record["original"]
    assert "Viewpoint menu (pick 0 to 2)" in str(record["check"]["request"]) and "eye color: blue eyes, green eyes" in str(record["check"]["request"])


def test_thresholds_are_checked_and_missing_pytorch_is_said_plainly(monkeypatch):
    changed = multitag.check_config({"a.canary.general": 0.5, "keep_meta": ["character", "nonsense"]}, CFG)
    assert changed["a.canary.general"] == 0.5 and changed["keep_meta"] == ["character"] and changed["b.consensus"] == 0.15
    with pytest.raises(multitag.MultiTagError, match="0.01 to 0.99"):
        multitag.check_config({"a.canary.general": 3}, CFG)
    monkeypatch.setattr(multitag.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(multitag.MultiTagError, match="uv sync --extra taggers"):
        multitag.load_tagger("canary", {})
    assert multitag.status()["installed"] is False


# -- the tagging-system test in Taste Test -------------------------------------------------------------

async def test_taste_test_compares_the_tagging_systems_side_by_side(settings, folder, monkeypatch):
    from candycaption import trials

    project = open_project(folder)
    with pytest.raises(trials.TrialError, match="uv sync --extra taggers"):       # PyTorch is not installed where the tests run
        trials.plan(project, {"kind": "tagging", "systems": ["hybrid-a", "hybrid-b"]})
    monkeypatch.setattr(multitag, "status", lambda: {"installed": True, "models": []})
    (folder / "red.txt").write_text("kandy, 1girl, fox ears, mock_wrong, apron", encoding="utf-8")
    with pytest.raises(trials.TrialError, match="at least two"):
        trials.plan(project, {"kind": "tagging", "systems": ["classic"]})
    config = trials.plan(project, {"kind": "tagging", "systems": ["classic", "hybrid-a", "hybrid-b"], "hints": "with", "seeds": [1]})
    job = trials.TrialJob(project, settings, lambda e: None, tagger_loader=loader)
    trial_id = job.start("systems", config)
    await job.wait()
    assert job.state == "done", job.message
    trial = project.store.trial(trial_id)
    by = {(r["rel"], r["arm"]): r for r in trial["results"]}
    assert len(by) == 6
    classic, a, b = by[("red.png", "classic")], by[("red.png", "hybrid-a")], by[("red.png", "hybrid-b")]
    assert classic["removed"] == ["mock_wrong"] and classic["final"] == ["kandy", "1girl", "apron", "fox ears"]
    assert a["removed"] == ["mock wrong hat"] and "kandy" in a["final"] and a["asked"]
    assert b["added"] == ["full body", "from above"] and {"tag": "wind", "why": "weak: Canary alone at 0.30"} in b["dropped"]
    assert "No tag file" not in classic["error"] and "no tag file" in by[("green.png", "classic")]["error"]
    # Nothing in Label Maker changed, and no tag file was written.
    assert project.store.image_by_rel("red.png").get("tagcheck") is None and not (folder / "green.txt").exists()
    d = trials.detail(trial)
    red = next(block for block in d["images"] if block["rel"] == "red.png")
    assert d["kind"] == "tagging" and red["only"]["with|classic"] == [] and "from above" in red["only"]["with|hybrid-b"]
    row = next(s for s in d["summary"] if s["arm"] == "hybrid-b")
    assert row["added"] == 2 and row["dropped"] >= 1 and row["asked"] == 2
    text = trials.export_markdown(trial)
    assert "## Totals" in text and "Dropped by code as weak: wind (weak: Canary alone at 0.30)" in text and "- Only here:" in text
    assert any(r["final"] for r in trials.export_json(trial)["results"])
