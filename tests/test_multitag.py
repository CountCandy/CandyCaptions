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

# The rules as they were through round 3: agreed tags skip the model, no rescue, gaze tags in the audit list.
ROUND3 = {**CFG, "gate": False, "rescue": False, "gaze_menu": False}
# Version B as it was before round 1 loosened less: the weak-tag rule needs room under the thresholds to show.
LOOSE = {**CFG, "b.canary.general": 0.28, "b.convnext.general": 0.18}


def test_version_a_keeps_what_is_agreed_and_audits_the_rest():
    pool = multitag.sort_pool(RED, "hybrid-b", CFG, never=["watermark"])
    got = status_of(pool)
    assert got["1girl"] == "keep" and pool["route"]["1girl"] == "3/3"
    assert got["fox ears"] == "audit" and "same family" in pool["why"]["fox ears"] and pool["route"]["fox ears"] == "2/3 eva"
    assert got["starfish"] == "audit" and pool["route"]["starfish"] == "1/3:convnext" and got["mock wrong hat"] == "audit"
    assert "wind" not in got and "apron" not in got                              # below their thresholds
    # Two eye colors cannot both be true on a solo image, so neither is kept by code, however many taggers agreed.
    assert got["blue eyes"] == "conflict" and got["green eyes"] == "conflict" and pool["route"]["blue eyes"] == "conflict:eye color"
    assert pool["conflicts"] == {"eye color": ["blue eyes", "green eyes"]}       # version A asks the model to pick too
    assert got["upper body"] == "framing"                                        # waits for the framing menu
    # The never list takes a tag out before the vote, and says so.
    assert "watermark" not in got and pool["filtered"][-1]["tag"] == "watermark" and pool["filtered"][-1]["votes"]["pixai"] == 0.9
    assert got["senko (sewayaki kitsune no senko-san)"] == "meta" and pool["route"]["senko (sewayaki kitsune no senko-san)"] == "name sure"
    # Artists and the rating are no longer kept (9 December): they are listed as taken out by that rule.
    assert "artist name" not in got and "sensitive" not in got and "general" not in got
    assert {"artist name", "sensitive"} <= {f["tag"] for f in pool["filtered"]}
    # Ticked again, they are kept without a vote, and only the surest rating.
    on = status_of(multitag.sort_pool(RED, "hybrid-b", {**CFG, "keep_meta": ["character", "style", "rating"]}))
    assert on["artist name"] == "meta" and on["sensitive"] == "meta" and "general" not in on


def test_a_hint_never_keeps_or_drops_a_tag_by_itself():
    # Round 1: "folded dark tail, not wings or pants" had promoted wings and pants past the model.
    hinted = models(pixai={"wings": 0.5, "pants": 0.5, "tail": 0.5}, canary={"wings": 0.6, "pants": 0.6, "tail": 0.6},
                    convnext={"wings": 0.5, "pants": 0.5, "tail": 0.5})
    for system in ("hybrid-b", "hybrid-b"):
        pool = multitag.sort_pool(hinted, system, CFG, stated_text="A folded dark tail, not wings or pants.")
        assert status_of(pool) == {"wings": "audit", "pants": "audit", "tail": "audit"} and pool["route"]["wings"] == "hint"
        assert "the model decides" in pool["why"]["wings"]
    # A weak lone tag the hint mentions is not dropped by code either.
    weak = multitag.sort_pool(models(canary={"wind": 0.3}), "hybrid-b", LOOSE, stated_text="Wind in her hair.", vocab={})
    assert status_of(weak) == {"wind": "audit"}


def test_a_name_needs_convnext_or_a_sure_tagger():
    names = models(pixai={"chainsaw man": (0.6, "copyright"), "touhou": (0.9, "copyright"), "komano aunn": (0.6, "character"),
                          "senko": (0.6, "character"), "faint series": (0.4, "copyright"), "original": (0.6, "copyright")},
                   canary={"komano aunn": (0.82, "character"), "faint girl": (0.7, "character")},
                   convnext={"senko": (0.55, "character"), "sure girl": (0.85, "character"), "lone girl": (0.6, "character")})
    pool = multitag.sort_pool(names, "hybrid-b", CFG)
    got = status_of(pool)
    assert got["senko"] == "meta" and pool["route"]["senko"] == "name 2/3"          # PixAI and ConvNeXtV2 name her
    assert got["sure girl"] == "meta" and pool["route"]["sure girl"] == "name sure"  # one tagger, very sure
    assert got["lone girl"] == "audit" and "only ConvNeXtV2 named" in pool["why"]["lone girl"]
    assert "faint girl" not in got and "faint series" not in got                   # under the character and series thresholds
    # Round 2: komano aunn was kept on PixAI 0.36 and Canary 0.78. Two taggers of the same family are not enough...
    pair = multitag.sort_pool(models(pixai={"komano aunn": (0.6, "character")}, canary={"komano aunn": (0.79, "character")}),
                              "hybrid-b", {**CFG, "b.canary.character": 0.7})
    assert status_of(pair) == {"komano aunn": "audit"} and pair["route"]["komano aunn"] == "name 2/3 eva"
    assert "character name, 2/3 EVA02-only" in pair["line"]["komano aunn"]
    # ...unless one of them is sure.
    assert got["komano aunn"] == "meta" and pool["route"]["komano aunn"] == "name sure"
    # Three series cannot all be kept by code: the model picks, in both versions.
    for system in ("hybrid-b", "hybrid-b"):
        both = multitag.sort_pool(names, system, CFG)
        assert status_of(both)["touhou"] == "conflict" and sorted(both["conflicts"]["series"]) == ["chainsaw man", "original", "touhou"]
        assert "series name" in both["line"]["touhou"]
    # One sure series alone is kept; one unsure series alone goes to the model.
    assert status_of(multitag.sort_pool(models(pixai={"touhou": (0.9, "copyright")}), "hybrid-b", CFG)) == {"touhou": "meta"}
    assert status_of(multitag.sort_pool(models(pixai={"touhou": (0.6, "copyright")}), "hybrid-b", CFG)) == {"touhou": "audit"}


def test_gaze_tags_go_to_the_model_unless_all_three_agree():
    # Round 2: "looking at viewer" was kept on PixAI 0.18 and ConvNeXtV2 0.37 while the hint said "not at viewer".
    two = models(pixai={"looking at viewer": 0.3}, convnext={"looking at viewer": 0.4, "smile": 0.4}, canary={"smile": 0.5})
    pool = multitag.sort_pool(two, "hybrid-b", ROUND3)
    assert status_of(pool) == {"looking at viewer": "audit", "smile": "keep"} and pool["route"]["looking at viewer"] == "gaze"
    three = models(pixai={"looking at viewer": 0.9}, canary={"looking at viewer": 0.9}, convnext={"looking at viewer": 0.9})
    assert status_of(multitag.sort_pool(three, "hybrid-b", ROUND3)) == {"looking at viewer": "keep"}
    # With a hint that speaks of where she looks, even three votes go to the model.
    hinted = multitag.sort_pool(three, "hybrid-b", ROUND3, stated_text="She looks at her monitor, not at viewer.")
    assert status_of(hinted) == {"looking at viewer": "audit"} and "your hint" in hinted["why"]["looking at viewer"]


def test_version_b_drops_weak_lone_tags_and_groups_what_cannot_all_be_true():
    vocab = {m: {tagcheck.same(t) for t in RED[m]["tags"]} | {"wind", "starfish", "apron"} for m in multitag.MODELS}
    pool = multitag.sort_pool(RED, "hybrid-b", LOOSE, never=["watermark"], vocab=vocab)
    got = status_of(pool)
    assert got["wind"] == "drop" and "Canary alone at 0.30" in pool["why"]["wind"]      # 0.30 is under Canary's weak floor
    assert got["apron"] == "drop" and pool["route"]["apron"] == "weak 1/3:convnext"     # ConvNeXtV2 alone at 0.20, the others silent
    assert got["starfish"] == "audit"                                            # 0.31 is not weak for ConvNeXtV2
    assert got["upper body"] == "framing"                                        # waits for the framing pick
    # Every member of a group that fired is pulled out of "agreed", so the model's pick replaces the others.
    assert pool["conflicts"] == {"eye color": ["blue eyes", "green eyes"]} and got["green eyes"] == "conflict" and got["blue eyes"] == "conflict"
    assert pool["line"]["mock wrong hat"] == "mock wrong hat [2/3 EVA02-only: PixAI 0.30, Canary 0.50]"
    # With the thresholds as they start now, the two weak ones are not candidates at all.
    assert "wind" not in status_of(multitag.sort_pool(RED, "hybrid-b", CFG, vocab=vocab))
    # A lone weak tag the other two taggers do not even know is not dropped; a protected kind is not either.
    lonely = multitag.sort_pool(models(canary={"new 2026 tag": 0.3, "holding fan": 0.3}), "hybrid-b", LOOSE,
                                vocab={"pixai": {"x"}, "convnext": {"x", "holding fan"}})
    assert status_of(lonely) == {"new 2026 tag": "audit", "holding fan": "audit"}
    assert "do not know this tag" in lonely["why"]["new 2026 tag"]
    # All three leaning the same way agree, even under their own thresholds.
    lean = multitag.sort_pool(models(pixai={"smile": 0.2}, canary={"smile": 0.25}, convnext={"smile": 0.2}), "hybrid-b", ROUND3)
    assert status_of(lean) == {"smile": "keep"} and lean["route"]["smile"] == "3/3 lean"
    # Round 2: hair tubes was kept on a lean of 0.22, 0.44 and 0.19. Under 0.20 it now goes to the model.
    tubes = multitag.sort_pool(models(pixai={"hair tubes": 0.22}, canary={"hair tubes": 0.44}, convnext={"hair tubes": 0.19}), "hybrid-b", CFG)
    assert status_of(tubes) == {"hair tubes": "audit"}
    # Round 2: the weak rule had nothing left to drop. A lone Canary tag at 0.40 is dropped again.
    weak = multitag.sort_pool(models(canary={"binder": 0.40, "skirt suit": 0.45}), "hybrid-b", CFG, vocab={})
    assert status_of(weak) == {"binder": "drop", "skirt suit": "audit"}
    # Two characters: no eye or hair group is forced, because more than one answer can be right.
    duo = models(pixai={"2girls": 0.9, "long hair": 0.9, "short hair": 0.9}, canary={"2girls": 0.9, "long hair": 0.9, "short hair": 0.9},
                 convnext={"2girls": 0.9, "long hair": 0.9, "short hair": 0.9})
    assert multitag.sort_pool(duo, "hybrid-b", CFG)["conflicts"] == {}
    # An old starting value in settings saved whole (before only changes were saved) moves to the new one; a value
    # the owner chose stays; and settings saved as changes are taken as they are, so an old value can be set on purpose.
    moved = multitag.config({"hybrid": {"b.canary.general": 0.28, "b.pixai.general": 0.2, "b.weak.canary": 0.35}})
    assert moved["b.canary.general"] == 0.34 and moved["b.pixai.general"] == 0.2 and moved["b.weak.canary"] == 0.44
    assert multitag.config({"hybrid": {"b.weak.canary": 0.35, "_v": 2}})["b.weak.canary"] == 0.35
    # The audit has its own temperature and thinking room.
    assert CFG["audit_temperature"] == 0.25 and CFG["audit_thinking"] == 4096 and CFG["audit_votes"] == 3
    assert multitag.check_config({"audit_temperature": 0, "audit_thinking": 1536}, CFG)["audit_thinking"] == 1536
    with pytest.raises(multitag.MultiTagError, match="thinking room"):
        multitag.check_config({"audit_thinking": 10}, CFG)


# -- the model's answer ------------------------------------------------------------------------

def test_settling_version_a():
    pool = multitag.sort_pool(RED, "hybrid-b", CFG)
    # Round 2: version A ignored the model's "conflicts". It is applied now, as in version B.
    settled = multitag.settle("hybrid-b", pool, {"remove": ["mock_wrong_hat", "1girl", "not a tag"], "conflicts": {"eye color": ["blue eyes"]},
                                                 "viewpoint": ["from below"], "framing": "close-up"})
    assert set(settled["remove"]) == {"mock wrong hat", "green eyes", "upper body"} and "1girl" in settled["keep"]     # an agreed tag cannot be removed
    assert "blue eyes" in settled["keep"] and settled["add"] == ["close-up", "from below"]      # version A has the menus too
    assert "not up for audit" in settled["notes"][0] and settled["whole"]
    # No readable answer: every tag stays.
    lost = multitag.settle("hybrid-b", pool, None)
    assert not lost["whole"] and not lost["remove"] and "mock wrong hat" in lost["keep"]
    assert multitag.read_json('Sure!\n```json\n{"remove": ["a"]}\n```') == {"remove": ["a"]} and multitag.read_json("no json") is None


def test_settling_version_b_picks_menus_and_cascades():
    pool = multitag.sort_pool(RED, "hybrid-b", CFG)
    settled = multitag.settle("hybrid-b", pool, {
        "remove": ["paper", "mock wrong hat"],
        "conflicts": {"Eye Color": ["green eyes"]}, "viewpoint": ["from above", "sideways", "pov", "from behind"], "framing": "full body"})
    # The model's pick replaces the other eye color, although all three taggers had agreed on blue.
    assert set(settled["remove"]) == {"paper", "holding paper", "mock wrong hat", "blue eyes", "upper body"}
    assert settled["by"]["holding paper"] == 'went with "paper"' and "green eyes" in settled["by"]["blue eyes"]
    assert settled["add"] == ["full body", "from above", "pov"]                  # the menu only, and two viewpoints at most
    assert any("sideways" in n for n in settled["notes"])
    # A reply in sections (an older or a custom prompt) is read the same way.
    old = multitag.settle("hybrid-b", pool, {"objects_setting": {"remove": ["paper"]}, "clothing_attributes": {"remove": ["mock wrong hat"]},
                                             "conflicts": {"eye color": ["blue eyes"]}, "viewpoint": [], "framing": "full body"})
    assert {"paper", "mock wrong hat", "green eyes"} <= set(old["remove"])
    # A framing outside the menu is left out, and the taggers' own framing tag then stays.
    odd = multitag.settle("hybrid-b", pool, {"framing": "extreme close-up", "conflicts": {}})
    assert "upper body" in odd["keep"] and odd["add"] == [] and any("not in the menu" in n for n in odd["notes"])
    assert any('picked nothing for "eye color"' in n for n in odd["notes"]) and "green eyes" in odd["keep"]


def test_straight_on_is_left_out_beside_a_tilt():
    # Round 1: "straight-on" was appended beside an agreed "from below".
    below = models(pixai={"from below": 0.6}, canary={"from below": 0.7}, convnext={"from below": 0.5})
    settled = multitag.settle("hybrid-b", multitag.sort_pool(below, "hybrid-b", CFG), {"viewpoint": ["straight-on"], "framing": "portrait"})
    assert "from below" in settled["keep"] and settled["add"] == ["portrait"] and any("straight-on" in n for n in settled["notes"])
    # The same when the model picks both itself; alone, straight-on stands.
    plain = multitag.sort_pool(models(pixai={"1girl": 0.9}, canary={"1girl": 0.9}, convnext={"1girl": 0.9}), "hybrid-b", CFG)
    assert multitag.settle("hybrid-b", plain, {"viewpoint": ["straight-on", "from above"], "framing": ""})["add"] == ["from above"]
    assert multitag.settle("hybrid-b", plain, {"viewpoint": ["straight-on"], "framing": ""})["add"] == ["straight-on"]


def test_the_audit_uses_the_prompt_picked_for_it():
    from candycaption import recipes
    pool = multitag.sort_pool(RED, "hybrid-b", CFG)
    own = {"system": "My own auditor.", "facts_line": "Always true: {facts}", "note_line": ""}
    chat = multitag.audit_chat("hybrid-b", "data:image/png;base64,AA==", pool, "a hint", "a fact", recipe=own)
    text = chat[1]["content"][1]["text"]
    assert chat[0]["content"] == "My own auditor." and "Always true: a fact" in text and "a hint" not in text      # no hint line, no hint
    assert "Viewpoint menu (pick 0 to 2)" in text and "The taggers suggested: upper body" in text
    # The built-in prompts are recipes: listed, editable, and picked per dataset and system.
    book = {r["id"]: r for r in recipes.load_recipes()}
    assert book["audit-b"]["step"] == "audit" and "one eye covered" in book["audit-b"]["system"]
    assert recipes.audit_recipe({}, "hybrid-b")["id"] == "audit-b" and recipes.audit_recipe({"audit_recipe_b": "audit-b"}, "hybrid-b")["id"] == "audit-b"
    made = recipes.duplicate_recipe("audit-b", "Audit A, shorter")
    assert made["step"] == "audit" and recipes.audit_recipe({}, "hybrid-b", made["id"])["id"] == made["id"]
    with pytest.raises(recipes.RecipeError, match="picked for each dataset"):
        recipes.make_default(made["id"])
    recipes.delete_recipe(made["id"])


# -- the batch ---------------------------------------------------------------------------------

async def test_a_hybrid_run_makes_a_review_the_rest_of_the_app_understands(settings, folder):
    project = open_project(folder)
    job = await run(project, settings, "hybrid-b")
    assert job.state == "done" and job.done == 2 and job.failed == 1, job.message         # green's reply was not JSON
    red = project.store.image_by_rel("red.png")
    assert multitag.recorded(red) and red["multitag"]["models"]["canary"]["tags"]["fox ears"] == [0.8, "general"]
    record = red["tagcheck"]
    assert record["system"] == "hybrid-b" and record["held"] == ["kandy"] and record["original"][0] == "kandy"
    check = record["check"]
    assert set(check["settled"]["remove"]) == {"mock wrong hat", "upper body", "green eyes"} and "watermark" not in record["original"]
    assert check["request"]["temperature"] == 0.25                               # the audit's own setting, not Candy Shop's 0.4
    assert len(check["votes"]) == 3 and check["audit_reply"].startswith("Vote 1:") and "Asked 3 times" in check["settled"]["notes"][0]
    assert check["settled"]["add"] == ["full body", "from above"] and check["audit_recipe"]["id"] == "audit-b"
    request = str(check["request"])
    assert "kandy" not in request and "1girl" not in request and "fox ears" in request     # only the audit queue is sent; never the trigger
    assert check["reply"].startswith("KEEP: ") and "\"remove\"" in check["audit_reply"]
    # No tag file was written, and the review is not out of date for lacking one.
    assert not (folder / "red.txt").exists()
    first, held = tagcheck.first_tags(project), tagcheck.held_tags(project)
    row = tagcheck.view(red, [], first, held, "")
    assert row["checked"] and row["system"] == "hybrid-b" and not row["stale"] and not row["in_file"]
    assert {"tag": "kandy", "how": "held"} in row["keep"] and {r["tag"] for r in row["remove"]} == {"mock wrong hat", "upper body", "green eyes"}
    assert row["hybrid"]["why"]["fox ears"].startswith("PixAI and Canary only") and row["hybrid"]["route"]["fox ears"] == "2/3 eva"
    assert any(f["tag"] == "watermark" for f in row["hybrid"]["filtered"])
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
    assert [i["rel"] for i in again.todo("new", "hybrid-b")] == ["red.png"]


async def test_a_changed_threshold_marks_an_unsaved_hybrid_list_out_of_date(settings, folder, monkeypatch):
    project = open_project(folder)
    await run(project, settings, "hybrid-b")
    red = project.store.image_by_rel("red.png")
    assert not tagcheck.view(red, [], [], [], "")["stale"]
    monkeypatch.setattr("candycaption.config.load_settings", lambda: {"hybrid": {"b.canary.general": 0.6}})
    assert tagcheck.view(red, [], [], [], "")["stale"] == "the hybrid thresholds changed"
    # Once the reviewed list is saved, the tag file is what counts.
    monkeypatch.undo()
    tagcheck.save_tags(project)
    monkeypatch.setattr("candycaption.config.load_settings", lambda: {"hybrid": {"b.canary.general": 0.6}})
    red = project.store.image_by_rel("red.png")
    assert not tagcheck.view(red, tagcheck.split_tags(project.read_tags(red)), [], [], "")["stale"]


async def test_version_b_runs_from_the_same_tagger_scores(settings, folder):
    project = open_project(folder)
    settings = {**settings, "hybrid": {"b.canary.general": 0.29}}               # loose enough for the weak-tag rule to show
    await run(project, settings, "hybrid-b")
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
    assert {"mock wrong hat", "green eyes", "upper body"} <= set(settled["remove"]) and "blue eyes" in settled["keep"]
    assert {"tag": "wind", "why": "weak: Canary alone at 0.30"} in record["check"]["hybrid"]["dropped"]
    assert record["check"]["audit_recipe"]["id"] == "audit-b"
    assert "wind" not in record["original"]
    assert "Viewpoint menu (pick 0 to 2)" in str(record["check"]["request"]) and "eye color: blue eyes, green eyes" in str(record["check"]["request"])


def test_thresholds_are_checked_and_missing_pytorch_is_said_plainly(monkeypatch):
    changed = multitag.check_config({"b.canary.general": 0.5, "keep_meta": ["character", "nonsense"]}, CFG)
    assert changed["b.canary.general"] == 0.5 and changed["keep_meta"] == ["character"] and changed["b.consensus"] == 0.2
    with pytest.raises(multitag.MultiTagError, match="0.01 to 0.99"):
        multitag.check_config({"b.canary.general": 3}, CFG)
    monkeypatch.setattr(multitag.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(multitag.MultiTagError, match="uv sync --extra taggers"):
        multitag.load_tagger("canary", {})
    assert multitag.status()["installed"] is False


# -- the tagging-system test in Taste Test -------------------------------------------------------------

async def test_taste_test_compares_the_tagging_systems_side_by_side(settings, folder, monkeypatch):
    from candycaption import recipes, trials

    project = open_project(folder)
    (folder / "red.txt").write_text("kandy, 1girl, fox ears, mock_wrong, apron", encoding="utf-8")
    with pytest.raises(trials.TrialError, match="uv sync --extra taggers"):       # PyTorch is not installed where the tests run
        trials.plan(project, {"kind": "tagging", "systems": ["classic", "hybrid-b"]})
    monkeypatch.setattr(multitag, "status", lambda: {"installed": True, "models": []})
    with pytest.raises(trials.TrialError, match="at least two"):
        trials.plan(project, {"kind": "tagging", "systems": ["classic"]})
    with pytest.raises(trials.TrialError, match="in the test twice"):
        trials.plan(project, {"kind": "tagging", "arms": [{"system": "hybrid-b"}, {"system": "hybrid-b", "recipe": "audit-b"}]})
    with pytest.raises(trials.TrialError, match="not a tag-check prompt"):
        trials.plan(project, {"kind": "tagging", "arms": [{"system": "classic", "recipe": "audit-b"}, {"system": "hybrid-b"}]})
    with pytest.raises(trials.TrialError, match="Hybrid A was retired"):
        trials.plan(project, {"kind": "tagging", "arms": [{"system": "classic"}, {"system": "hybrid-a"}]})
    # One system with two prompts is a test too, and the prompt goes into each arm's name.
    mine = recipes.duplicate_recipe("audit-b", "Audit B, shorter")
    two = trials.plan(project, {"kind": "tagging", "arms": [{"system": "hybrid-b"}, {"system": "hybrid-b", "recipe": mine["id"]}]})
    assert [a["id"] for a in two["arms"]] == ["hybrid-b", f"hybrid-b~{mine['id']}"]
    assert [a["name"] for a in two["arms"]] == ["Hybrid B · Audit B", "Hybrid B · Audit B, shorter"]
    config = trials.plan(project, {"kind": "tagging", "arms": [{"system": "classic"}, {"system": "hybrid-b"}, {"system": "hybrid-b", "recipe": mine["id"]}],
                                   "hints": "with", "seeds": [1]})
    recipes.delete_recipe(mine["id"])                                             # the test keeps its own copy of the prompt
    job = trials.TrialJob(project, settings, lambda e: None, tagger_loader=loader)
    trial_id = job.start("systems", config)
    await job.wait()
    assert job.state == "done", job.message
    trial = project.store.trial(trial_id)
    by = {(r["rel"], r["arm"]): r for r in trial["results"]}
    assert len(by) == 6
    classic, b, copy = by[("red.png", "classic")], by[("red.png", "hybrid-b")], by[("red.png", f"hybrid-b~{mine['id']}")]
    assert classic["removed"] == ["mock_wrong"] and classic["final"] == ["kandy", "1girl", "apron", "fox ears"]
    assert set(b["removed"]) == {"mock wrong hat", "upper body", "green eyes"} and "kandy" in b["final"] and b["asked"]
    assert b["added"] == ["full body", "from above"] and copy["final"] == b["final"]
    assert b["route"]["fox ears"] == "2/3 eva" and b["votes"]["fox ears"] == {"pixai": 0.9, "canary": 0.8}
    assert "blue eyes" in b["final"]                                             # the model's pick for the eye color
    assert "No tag file" not in classic["error"] and "no tag file" in by[("green.png", "classic")]["error"]
    # Nothing in Label Maker changed, and no tag file was written.
    assert project.store.image_by_rel("red.png").get("tagcheck") is None and not (folder / "green.txt").exists()
    d = trials.detail(trial)
    red = next(block for block in d["images"] if block["rel"] == "red.png")
    assert d["kind"] == "tagging" and red["only"]["with|classic"] == ["apron"] and red["only"]["with|hybrid-b"] == []
    assert d["arms"][1]["recipe"] == {"id": "audit-b", "name": "Audit B"} and d["arms"][0]["system"] == "classic"
    row = next(s for s in d["summary"] if s["arm"] == "hybrid-b")
    assert row["added"] == 2 and row["asked"] == 2 and row["system"] == "hybrid-b"
    text = trials.export_markdown(trial)
    assert "## Totals" in text and "- Only here:" in text and "fox ears [2/3 eva; px 0.90, ca 0.80]" in text
    assert "Taken out by a rule before the vote: " in text and "watermark (your never-write list" in text and "<summary>Prompt: Audit B<" in text
    assert "- Cannot all be true (eye color): blue eyes, green eyes" in text
    assert any(r["final"] for r in trials.export_json(trial)["results"])


def test_hybrid_a_is_retired_but_what_it_made_still_opens(folder):
    from candycaption import recipes
    from candycaption.store import DEFAULT_DATASET

    assert list(multitag.SYSTEMS) == ["hybrid-b"] and DEFAULT_DATASET["tag_system"] == "hybrid-b"       # the default for a new dataset
    assert not any(key.startswith("a.") for key in CFG)
    assert [r["id"] for r in recipes.load_recipes() if r["step"] == "audit"] == ["audit-b", "audit-b2"]
    # A review Hybrid A made still shows, under its old name; the next Hybrid B run takes the image again.
    project = open_project(folder)
    red = project.store.image_by_rel("red.png")
    project.store.update_image(red["id"], tagcheck={"system": "hybrid-a", "original": ["1girl"], "held": [], "check": {
        "at": 1.0, "reply": "KEEP: 1girl\nREMOVE: none\nADD: none\nUNSURE: none", "error": "", "seconds": 1.0, "thinking": False,
        "fields": {"KEEP": ["1girl"], "REMOVE": [], "ADD": [], "UNSURE": []},
        "settled": {"keep": ["1girl"], "remove": [], "add": [], "unsure": [], "unplaced": [], "notes": [], "whole": True}}})
    red = project.store.image_by_rel("red.png")
    assert tagcheck.view(red, [], [], [], "")["system"] == "hybrid-a"
    job = multitag.HybridJob(project, {"model": "m"}, lambda e: None, loader=loader)
    assert red["id"] in [i["id"] for i in job.todo("new", "hybrid-b")]
    with pytest.raises(multitag.MultiTagError, match="retired"):
        job.start("hybrid-a", [red])
    # An edited "Audit A" is kept as a recipe of the owner's own.
    saved = recipes._saved()
    recipes._save({**saved[0], "audit-a": {"system": "My audit A.", "facts_line": "Facts: {facts}", "note_line": "Note: {note}"}}, saved[1], saved[2])
    kept = next(r for r in recipes.load_recipes() if r["id"] == "audit-a-yours")
    assert kept["system"] == "My audit A." and kept["step"] == "audit" and not kept["builtin"] and "audit-a" not in recipes._saved()[0]
    recipes.delete_recipe("audit-a-yours")


def test_the_four_lines_are_read_however_the_model_dresses_them():
    want = {"KEEP": ["a", "b"], "REMOVE": ["c"], "ADD": [], "UNSURE": []}
    for reply in ("KEEP: a, b\nREMOVE: c\nADD: none\nUNSURE: none",
                  "1. KEEP: a, b\n2. REMOVE: c\n3. ADD: none\n4. UNSURE: none",
                  "### KEEP\na, b\n### REMOVE\nc\n### ADD\nnone\n### UNSURE\nnone",
                  "**KEEP:**\na, b\n**REMOVE:**\nc\n**ADD:**\nnone\n**UNSURE:**\nnone",
                  '```json\n{"keep": ["a", "b"], "remove": ["c"], "add": [], "unsure": "none"}\n```'):
        assert tagcheck.parse(reply)[0] == want, reply
    # A reply that is something else says how it began, so the cause shows without opening anything.
    fields, why = tagcheck.parse("I looked at the image and the tags all seem fine to me.")
    assert fields is None and "KEEP, REMOVE, ADD, UNSURE are missing" in why and 'The reply began: "I looked at the image' in why
    assert tagcheck.parse("")[1].endswith("The reply was empty.")


# -- v4, after round 3 ---------------------------------------------------------------------------

def test_only_three_sure_votes_skip_the_model():
    scores = models(pixai={"1girl": 0.98, "flower": 0.5, "black pantyhose": 0.3, "smile": 0.2},
                    canary={"1girl": 0.99, "flower": 0.6, "smile": 0.25},
                    convnext={"1girl": 0.97, "flower": 0.4, "black pantyhose": 0.35, "smile": 0.2})
    pool = multitag.sort_pool(scores, "hybrid-b", CFG)
    assert status_of(pool) == {"1girl": "keep", "flower": "audit", "black pantyhose": "audit", "smile": "audit"}
    assert pool["route"] == {"1girl": "3/3", "flower": "3/3", "black pantyhose": "2/3+cn", "smile": "3/3 lean"}
    assert "not all surely" in pool["why"]["flower"]                              # ConvNeXtV2's 0.40 is under the floor of 0.45
    # The model is told the votes, so it keeps these unless the image contradicts them.
    assert pool["line"]["black pantyhose"] == "black pantyhose [2/3: PixAI 0.30, ConvNeXtV2 0.35]"
    assert pool["line"]["smile"].startswith("smile [3/3 lean: ")
    # Switched off, they are kept without the model, as in round 3.
    assert set(status_of(multitag.sort_pool(scores, "hybrid-b", ROUND3)).values()) == {"keep"}


def test_a_tag_the_hint_states_is_rescued_as_a_candidate():
    scores = models(pixai={"ruins": 0.08, "wings": 0.07, "leg up": 0.06}, canary={"1girl": 0.9}, convnext={"ruins": 0.1})
    vocab = {"pixai": {"ruins", "wings", "leg up", "mermaid tail", "pointy ears"}, "canary": {"1girl", "black bag"}, "convnext": {"ruins"}}
    hint = "She sits in the ruins with her mermaid tail folded, a black bag beside her. Not wings, and no pointy ears."
    pool = multitag.sort_pool(scores, "hybrid-b", CFG, stated_text=hint, vocab=vocab)
    got = status_of(pool)
    # A tag a tagger gave a little, and a phrase of two words that is a real tag, become candidates. Never kept by code.
    assert got["ruins"] == "audit" and got["mermaid tail"] == "audit" and got["black bag"] == "audit"
    assert pool["route"]["ruins"] == "hint-rescue" and pool["line"]["ruins"] == "ruins [hint-rescue, 0/3: PixAI 0.08, ConvNeXtV2 0.10]"
    assert pool["line"]["mermaid tail"] == "mermaid tail [hint-rescue, 0/3: no tagger above 0.05]"
    # What follows "not" or "no" is not stated; a tag the hint does not speak of is not rescued either.
    assert "wings" not in got and "pointy ears" not in got and "leg up" not in got
    # The never list still wins, and the switch turns it off.
    assert "mermaid tail" not in status_of(multitag.sort_pool(scores, "hybrid-b", CFG, never=["mermaid *"], stated_text=hint, vocab=vocab))
    assert set(status_of(multitag.sort_pool(scores, "hybrid-b", {**CFG, "rescue": False}, stated_text=hint, vocab=vocab))) == {"1girl"}
    # The model removes a rescued tag like any candidate.
    settled = multitag.settle("hybrid-b", pool, {"remove": ["black bag"], "viewpoint": [], "framing": "", "gaze": []})
    assert "black bag" in settled["remove"] and "mermaid tail" in settled["keep"]


def test_the_gaze_is_picked_from_its_menu():
    scores = models(pixai={"looking to the side": 0.6, "looking at viewer": 0.2}, canary={"looking to the side": 0.7},
                    convnext={"looking to the side": 0.5, "looking at viewer": 0.4})
    pool = multitag.sort_pool(scores, "hybrid-b", CFG)
    assert status_of(pool) == {"looking to the side": "gaze", "looking at viewer": "gaze"}       # even three sure votes wait for the pick
    text = multitag.audit_text("hybrid-b", pool, "", "")
    assert 'Gaze menu (pick 0 to 2): ["looking at viewer", "looking ahead"' in text
    assert "The taggers suggested:\nlooking to the side [3/3: PixAI 0.60, Canary 0.70, ConvNeXtV2 0.50]" in text
    assert "looking to the side" not in text.split("Viewpoint menu")[0]                           # not in the audit list
    # Round 3's one false positive: "looking to the side" where she looks ahead. The pick replaces the taggers' tags.
    settled = multitag.settle("hybrid-b", pool, {"gaze": ["looking ahead", "sideways"], "viewpoint": [], "framing": ""})
    assert set(settled["remove"]) == {"looking to the side", "looking at viewer"} and settled["add"] == ["looking ahead"]
    assert "looking ahead" in settled["by"]["looking to the side"] and any("sideways" in n for n in settled["notes"])
    assert multitag.settle("hybrid-b", pool, {"gaze": [], "framing": ""})["by"]["looking at viewer"] == "the model picked no gaze"
    # A reply with no "gaze" (a prompt copied before v4) keeps the taggers' gaze tags and says so.
    old = multitag.settle("hybrid-b", pool, {"remove": [], "framing": ""})
    assert "looking to the side" in old["keep"] and any('had no "gaze"' in n for n in old["notes"])


def test_the_majority_of_three_replies_decides():
    replies = [{"remove": ["pointing", "lips"], "conflicts": {"eye color": ["blue eyes"]}, "viewpoint": ["from above"], "framing": "portrait", "gaze": ["looking ahead"]},
               {"remove": ["lips"], "conflicts": {"Eye Color": ["blue eyes", "aqua eyes"]}, "viewpoint": ["straight-on"], "framing": "portrait", "gaze": ["looking ahead"]},
               {"remove": ["Lips", "bag"], "conflicts": {"eye color": ["aqua eyes"]}, "viewpoint": ["from above"], "framing": "upper body", "gaze": []}]
    got = multitag.majority(replies)
    assert got["remove"] == ["lips"]                                              # "pointing" and "bag" were one reply's slip each
    assert sorted(got["conflicts"]["eye color"]) == ["aqua eyes", "blue eyes"] and got["viewpoint"] == ["from above"]
    assert got["framing"] == "portrait" and got["gaze"] == ["looking ahead"]
    # With no majority for a framing there is none, and the taggers' own framing tags then stay.
    assert multitag.majority([{"framing": "portrait"}, {"framing": "upper body"}, {"framing": "close-up"}])["framing"] == ""
    assert multitag.majority(replies[:1]) is replies[0]
    # Two of three replies without "gaze" count as a reply without it.
    assert "gaze" not in multitag.majority([{"remove": []}, {"remove": []}, {"gaze": ["looking up"]}])
