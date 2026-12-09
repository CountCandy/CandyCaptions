"""Bad Apples (owner, 9 December): a check after the captions are written, to find the ones with factual mistakes.
Method A is code against the tags, method B a second model against the image, and A + B both, with the tags as leads."""

import pytest

from candycaption import apples, checks, crosscheck, recipes, trials
from candycaption.config import load_settings, model_settings, save_json
from candycaption.dataset import Project

from conftest import make_image

TAGS = ["1girl", "solo", "green eyes", "orange hair", "cowboy shot", "looking at viewer", "purple shirt", "red bow", "apron", "plant", "bag"]
BAD = ("A girl framed from the head to mid-calf. She has light brown eyes and long orange hair, and looks to the left. "
       "She wears a dark blue t-shirt with a red bow.")
GOOD = ("A girl shown from the hips up, cropped at mid-thigh. She has green eyes and orange hair and looks at the viewer. "
        "Her purple shirt has a red bow; she wears an apron and holds a bag beside a potted fern.")


def kinds(caption, tags, **more):
    return [(f["severity"], f["kind"]) for f in crosscheck.run(caption, tags, **more)]


def test_the_cross_checks_flag_a_caption_that_disagrees_with_its_tags():
    sheet = "FRAMING AND CROP: cut off at mid-calf\nSUBJECT: a girl with light brown eyes, looking to the left\nCLOTHING AND ACCESSORIES: a shirt"
    flags = crosscheck.run(BAD, TAGS, sheet, ["apron", "plant", "bag", "1girl"])
    assert [(f["severity"], f["kind"]) for f in flags] == [("high", "eye color"), ("high", "gaze"), ("high", "framing"),
                                                          ("low", "clothing color"), ("low", "left out")]
    assert all(f["source"] == "code" for f in flags) and crosscheck.verdict(flags) == "flagged"
    # The fact sheet made the same three statements, so each high flag says step 2 may have copied it.
    assert all("fact sheet says the same" in f["sheet"] for f in flags[:3]) and not flags[3]["sheet"]
    assert flags[0]["why"] == 'The tags say "green eyes"; the caption says "brown eyes".'
    # The same image described right passes, synonyms and all (a fern is a plant).
    assert crosscheck.run(GOOD, TAGS, "", ["apron", "plant", "bag"]) == [] and crosscheck.verdict([]) == "clean"


def test_the_cross_checks_stay_quiet_where_code_cannot_know():
    # Two characters: whose eyes? A color between two families, quoted text, a cropped jacket, mixed-color hair.
    assert kinds("Two girls. One has red eyes and looks away.", ["2girls", "blue eyes", "looking at viewer"]) == []
    assert kinds('A sign reads "red eyes". Her amber eyes are bright, with dark brown hair covering one eye.', ["1girl", "solo", "yellow eyes", "brown hair"]) == []
    assert kinds("She wears a cropped jacket ending at the waist, shown in a full-body view.", ["1girl", "full body"]) == []
    assert kinds("Her teal eyes are wide. She has pink hair.", ["1girl", "aqua eyes", "blue hair", "multicolored hair"]) == []
    assert kinds("Her skirt ends at the knee in the third sentence. Filler. Filler.", ["1girl", "upper body"]) == []
    # One missing thing is not flagged, two are; without the taggers' votes nothing is.
    assert kinds("A girl.", ["1girl"], sure=["apron"]) == [] and kinds("A girl.", ["1girl"], sure=["apron", "bag"]) == [("low", "left out")]
    assert kinds("A girl.", ["1girl", "apron", "bag"]) == []
    # Low flags alone are "worth a glance", not "flagged".
    short = crosscheck.run("Short one.", ["1girl"], median=120)
    assert [f["kind"] for f in short] == ["short"] and crosscheck.verdict(short) == "glance"
    assert crosscheck.usual_length(["a b c"] * 4) == 0 and crosscheck.usual_length(["a b c"] * 5) == 3


def test_framing_reads_where_the_caption_says_the_body_is_cut():
    assert kinds("The image shows her from the head to mid-thigh.", ["1girl", "full body"]) == [("high", "framing")]
    assert kinds("The image shows her from the head to mid-thigh.", ["1girl", "cowboy shot"]) == []
    assert kinds("She is shown from the knees up.", ["upper body"]) == [("high", "framing")]
    assert kinds("She is shown from the waist up, holding a cup close to her chest.", ["upper body"]) == []


def test_banned_words_match_a_hyphen_or_a_space():
    found = lambda text, words: [f["found"]["banned"] for f in checks.check(text, words)]      # noqa: E731
    words = ["paint splatter", "ink splatter", "brush stroke", "cel-shaded", "cel shading"]
    assert found("A paint-splatter and an ink-splatter. A brush-stroke. Cel shaded, with cel-shading.", words) == [
        ["paint splatter", "ink splatter"], ["brush stroke"], ["cel-shaded", "cel shading"]]
    assert found("The painter splattered ink.", words) == []


def test_the_default_temperature_and_thinking_room_move_once(data_dir):
    assert model_settings({})["temperature"] == 0.3 and model_settings({})["max_tokens_thinking"] == 8192
    data_dir.mkdir(parents=True, exist_ok=True)
    for moved, was in ((True, 0.4), (2, 0.2)):          # a saved old default, from before either move
        save_json("settings.json", {"defaults_moved": moved, "model_settings": {"temperature": was, "top_k": 40, "max_tokens_thinking": 4096}})
        assert load_settings()["model_settings"]["temperature"] == 0.3 and load_settings()["model_settings"]["max_tokens_thinking"] == 8192
    save_json("settings.json", {"defaults_moved": 3, "model_settings": {"temperature": 0.2, "max_tokens_thinking": 4096}})      # set back by the owner
    assert load_settings()["model_settings"]["temperature"] == 0.2 and load_settings()["model_settings"]["max_tokens_thinking"] == 4096
    save_json("settings.json", {"defaults_moved": True, "model_settings": {"temperature": 0.7, "max_tokens_thinking": 6000}})
    assert load_settings()["model_settings"]["temperature"] == 0.7 and load_settings()["model_settings"]["max_tokens_thinking"] == 6000


def test_the_critic_reply_is_read_strictly():
    caption = 'She wears a red hat and holds "two gourds".'
    reply = ('```json\n{"ok": false, "issues": [{"category": "color", "severity": "high", "quote": "a red hat", "problem": "The hat is blue."},'
             '{"category": "made up", "severity": "high", "quote": "a green scarf", "problem": "No scarf."}, {"quote": "", "problem": ""}]}\n```')
    flags, ok = apples.read_reply(reply, caption)
    assert ok is False and [(f["kind"], f["severity"], f["loose"]) for f in flags] == [("color", "high", False), ("other", "low", True)]
    assert apples.read_reply('{"ok": true, "issues": []}', caption) == ([], True)
    assert apples.read_reply("The caption looks fine to me.", caption) == (None, None)
    # What the critic is sent: the caption, the tags only for method A + B, then the hints. Never a fact sheet.
    recipe = recipes.get_recipe("critic")
    assert recipe["step"] == "critic" and recipe["system"].startswith("You are a strict fact checker for image captions")
    text = apples.critic_text(recipe, caption, "", "She is a witch.", "All ink drawings.")
    assert "Caption to check:\n" + caption in text and "Tags for this image" not in text and "She is a witch." in text and "All ink drawings." in text
    assert "Tags for this image" in apples.critic_text(recipe, caption, "1girl, hat") and "1girl, hat" in apples.critic_text(recipe, caption, "1girl, hat")
    messages = apples.critic_messages(recipe, "data:image/png;base64,AA==", caption)
    assert [p["type"] for p in messages[1]["content"]] == ["image_url", "text"]
    with pytest.raises(recipes.RecipeError, match="Taste Test"):
        recipes.make_default("critic")


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "set"
    folder.mkdir()
    make_image(folder / "a (1).png", (200, 60, 60), tags="1girl, solo, green eyes, looking at viewer")
    make_image(folder / "a (2).png", (60, 200, 60), tags="1girl, solo, blue eyes")
    make_image(folder / "a (3).png", (60, 60, 200), tags="1girl")
    (folder / "a (1)_nl.txt").write_text("A girl with red eyes looks to the left. mock_bad mock_tagged", encoding="utf-8")
    (folder / "a (2)_nl.txt").write_text("A girl with blue eyes. mock_loose", encoding="utf-8")
    made = Project(folder)
    made.scan()
    return made


async def run(project, settings, body):
    config = apples.plan(project, body, settings)
    job = trials.TrialJob(project, settings, lambda e: None)
    trial_id = job.start("apples", config)
    await job.wait()
    return job, project.store.trial(trial_id)


async def test_the_three_methods_check_the_caption_files(settings, project):
    before = {p.name: p.read_bytes() for p in project.folder.iterdir()}
    job, trial = await run(project, {**settings, "critic_model": "mock-critic"}, {"methods": ["code", "critic", "both"], "source": "files"})
    assert job.state == "done" and job.failed == 0 and job.total == 6, job.message
    assert {p.name: p.read_bytes() for p in project.folder.iterdir()} == before          # nothing in the folder changed
    config = trial["config"]
    assert config["critic_model"] == "mock-critic" and config["model"] == "mock-critic" and not config["same_model"]
    assert [a["method"] for a in config["arms"]] == ["code", "critic", "both"] and config["image_ids"] and len(config["captions"]) == 2
    by = {(r["rel"], r["arm"]): r for r in trial["results"]}
    one = "a (1).png"
    # A: code alone, no request. Red eyes against "green eyes", and looking left against "looking at viewer".
    assert [(f["source"], f["kind"]) for f in by[(one, "code")]["flags"]] == [("code", "eye color"), ("code", "gaze")]
    assert by[(one, "code")]["asked"] is False and by[(one, "code")]["check"] is None and by[(one, "code")]["verdict"] == "flagged"
    # B: the critic saw the image and the caption, no tags.
    critic = by[(one, "critic")]
    assert [(f["source"], f["kind"], f["severity"]) for f in critic["flags"]] == [("critic", "color", "high")] and critic["ok"] is False
    sent = critic["check"]["request"]
    assert sent["model"] == "mock-critic" and [p["type"] for p in sent["messages"][1]["content"]] == ["image_url", "text"]
    assert "Tags for this image" not in critic["check"]["message"] and "Caption to check:" in critic["check"]["message"]
    # A + B: the cross-checks, and the critic with the tags.
    both = by[(one, "both")]
    assert [f["source"] for f in both["flags"]] == ["code", "code", "critic", "critic"] and "Tags for this image" in both["check"]["message"]
    assert "1girl, solo, green eyes, looking at viewer" in both["check"]["message"]
    # A quote that is not in the caption is kept, marked and made low: worth a glance, not flagged.
    loose = by[("a (2).png", "critic")]
    assert loose["flags"][0]["loose"] and loose["flags"][0]["severity"] == "low" and loose["verdict"] == "glance"
    assert by[("a (2).png", "code")]["verdict"] == "clean"
    # The page and the exports.
    d = trials.detail(trial)
    assert d["kind"] == "apples" and [s["flagged"] for s in d["summary"]] == [1, 1, 1] and [s["glance"] for s in d["summary"]] == [0, 1, 1]
    assert d["images"][0]["worst_with"] == "flagged" and d["images"][1]["worst_with"] == "glance"
    out = trials.export_json(trial)
    assert out["kind"] == "bad apples (caption check)" and out["critic_prompt"]["name"] == "Caption critic" and len(out["results"]) == 6
    page = trials.export_markdown(trial)
    assert "| A: cross-checks | with | 2 | 1 | 0 | 1 |" in page and 'high, color: "mock_bad": The image shows two plain squares.' in page


async def test_a_caption_test_can_be_checked_and_a_bad_reply_marks_the_caption(settings, project):
    project.store.update_image(project.store.image_by_rel("a (3).png")["id"], note="mock_prose")
    job = trials.TrialJob(project, settings, lambda e: None)
    earlier = job.start("captions", trials.plan(project, {"arms": ["style", "writing-v2"], "seeds": [1, 2], "images": "all", "hints": "with"}))
    await job.wait()
    assert job.state == "done", job.message
    job, trial = await run(project, settings, {"methods": ["critic"], "source": str(earlier), "source_arm": "writing-v2", "thinking": False})
    config = trial["config"]
    # The seeds and hints are the caption test's; with no critic model picked, the caption model is asked, and it says so.
    assert config["seeds"] == [1, 2] and config["hints"] == "with" and config["same_model"] and config["critic_model"] == "mock-captioner"
    assert config["source"]["arm"] == "Writing prompt v2" and len(trial["results"]) == 6 and job.total == 6
    assert all(r["check"]["request"]["messages"][1]["content"][1]["text"].count("Caption to check:") == 1 for r in trial["results"])
    # The hint "mock_prose" ends up in that caption, and the fake critic then answers without JSON: marked, not retried.
    bad = [r for r in trial["results"] if r["error"]]
    assert bad and all(r["rel"] == "a (3).png" and "not the JSON" in r["error"] and r["flags"] == [] for r in bad) and job.failed == len(bad)
    with pytest.raises(apples.AppleError, match="Tick at least one"):
        apples.plan(project, {"methods": []}, settings)
    with pytest.raises(apples.AppleError, match="is gone"):
        apples.plan(project, {"methods": ["code"], "source": "999"}, settings)
    # The cross-checks alone need no model at all.
    assert apples.plan(project, {"methods": ["code"], "source": "files"}, {**settings, "model": ""})["critic_model"] == ""


def test_the_fixes_from_the_first_critic_runs():
    # A cowboy shot ends around mid-thigh: a caption that names mid-calf or mid-shin is flagged, wherever it says so
    # and whatever it calls the shot.
    for caption in ("A girl stands. She smiles. Filler here. Her body cuts off at mid-calf.", "A cowboy shot of a girl, which cuts off at mid-calf.",
                    "A girl. She smiles. Filler. She is cut off at mid-shin."):
        assert kinds(caption, ["1girl", "cowboy shot"]) == [("high", "framing")], caption
    assert kinds("A girl. She smiles. Filler. She is cut off at mid-thigh.", ["1girl", "cowboy shot"]) == []
    # Stockings name the pantyhose and a bow names the ribbon, so neither is "left out".
    said = "She wears black and white striped thigh-high stockings and a black bow."
    assert kinds(said, ["1girl"], sure=["pantyhose", "striped pantyhose", "ribbon"]) == []
    assert kinds("She wears a hat.", ["1girl"], sure=["striped pantyhose", "ribbon"]) == [("low", "left out")]
    assert kinds("A red ribbon in her hair and a black bow at her collar.", ["1girl", "red ribbon"]) == []      # two things, for color
    # A gaze the caption denies is not a gaze it states.
    assert kinds("She is looking forward rather than at the viewer.", ["1girl", "solo", "looking ahead"]) == []
    assert kinds("Her eyes are directed forward, not toward the viewer.", ["1girl", "solo", "looking ahead"]) == []
    assert kinds("She is not looking away.", ["1girl", "solo", "looking at viewer"]) == []
    assert kinds("She looks at the viewer.", ["1girl", "solo", "looking ahead"]) == [("high", "gaze")]
    # The critic's quote matches whichever quotation marks it used.
    caption = 'The monitor bezel shows "TOS" and a sign reads “Open”.'
    for quote in ("the monitor bezel shows 'TOS'", 'bezel shows "TOS"', "a sign reads ‘Open’"):
        flags, _ = apples.read_reply('{"ok": false, "issues": [{"category": "text", "severity": "high", "quote": %s, "problem": "x"}]}' % __import__("json").dumps(quote), caption)
        assert flags[0]["loose"] is False and flags[0]["severity"] == "high", quote
    # Two more style words.
    from candycaption.wordlists import DEFAULT_WORDLISTS
    ban = next(j for j in DEFAULT_WORDLISTS["leave_out"] if j["id"] == "style")["phrases"]
    assert [f["found"]["banned"] for f in checks.check("Drawn on plain paper and rendered with soft colors.", ban)] == [["plain paper", "rendered with"]]


def test_three_more_words_name_a_thing_all_three_taggers_saw():
    assert kinds("She wears a grey plaid pleated miniskirt.", ["1girl"], sure=["skirt", "plaid skirt", "pleated skirt"]) == []
    assert kinds("She wears a black spiked choker and a black off-shoulder top.", ["1girl"],
                 sure=["spiked collar", "collar", "off-shoulder shirt", "black shirt", "shirt"]) == []
    assert kinds("She wears a hat.", ["1girl"], sure=["skirt", "collar"]) == [("low", "left out")]
    for key in ("style-2step", "character-2step", "concept-2step"):
        assert 'write "Lucifer from Helltaker", never "Lucifer (Helltaker)"' in recipes.get_recipe(key)["system"]


def test_tags_are_suggested_as_they_are_typed():
    from candycaption import tagbook
    assert len(tagbook.book()) > 100000 and tagbook.book()[0][0] == "1girl"
    assert [s["tag"] for s in tagbook.suggest("thigh", 3)] == ["thighhighs", "thighs", "black thighhighs"]
    assert tagbook.suggest("looking_at_v")[0] == {"tag": "looking at viewer", "kind": "", "count": tagbook.suggest("looking at v")[0]["count"]}
    assert tagbook.suggest("hatsune m")[0]["kind"] == "character" and "sweater vest" in [s["tag"] for s in tagbook.suggest("vest")]
    assert "thighhighs" not in [s["tag"] for s in tagbook.suggest("thigh", 3, {"thighhighs"})]         # the image has it already
    assert tagbook.suggest("t") == [] and tagbook.suggest("zzzzqq") == []


async def test_candy_factory_checks_the_captions_and_sweet_talk_is_told(settings, project):
    from candycaption import factory, sorting, sweettalk
    app = {**settings, "critic_model": "mock-critic"}
    assert [i["rel"] for i in apples.to_check(project)] == ["a (1).png", "a (2).png"]            # the image with no caption is left alone
    job = apples.CheckRun(project, app, lambda e: None)
    job.start(apples.to_check(project), "both")
    await job.wait()
    assert job.state == "done" and job.done == 2 and job.flagged == 1 and job.failed == 0, job.message
    one = project.store.image_by_rel("a (1).png")
    kept = one["critique"]
    assert kept["verdict"] == "flagged" and kept["model"] == "mock-critic" and kept["method"] == "both" and "Tags for this image" in kept["message"]
    assert [f["source"] for f in kept["flags"]] == ["code", "code", "critic", "critic"]
    # Candy Factory and the Sorting Table show it, and a bad apple is first in the order.
    rows = {r["rel"]: r for r in factory.rows(project, [])}
    assert rows["a (1).png"]["critique"]["verdict"] == "flagged" and not rows["a (1).png"]["critique"]["stale"] and rows["a (3).png"]["critique"] is None
    table = sorting.rows(project, [])
    assert table[0]["rel"] == "a (1).png" and table[0]["reasons"][0] == "bad apple" and sorting.counts(table)["bad_apple"] == 1
    # Sweet Talk's first message carries what the check found, as possible mistakes.
    said = sweettalk.first_message("cap", "1girl", "", "", "fix it", apples.talk_lines(table[0]["critique"]))
    assert "A check of this caption found these possible mistakes" in said and '- color: "mock_bad": The image shows two plain squares.' in said
    assert '- eye color: The tags say "green eyes"; the caption says "red eyes".' in said and said.index("possible mistakes") < said.index("The owner says: fix it")
    answer = await sweettalk.reply(project, app, one["id"], [], "fix what the check found", [])
    assert answer["told"] is True and "possible mistakes" in answer["request"]["messages"][1]["content"][1]["text"]
    # Nothing is left to check; once the caption is edited the check is out of date, not shown as current, and Sweet Talk is not told.
    assert apples.to_check(project) == []
    sorting.edit_caption(project, one["id"], "A girl with green eyes looks at the viewer.")
    again = sorting.row(project, project.store.image(one["id"]), [])
    assert again["critique"]["stale"] and "bad apple" not in again["reasons"] and apples.talk_lines(again["critique"]) == ""
    assert [i["rel"] for i in apples.to_check(project)] == ["a (1).png"]
    # The critic keeps its own temperature, whatever Candy Shop's is.
    job = apples.CheckRun(project, {**app, "model_settings": {"temperature": 0.9}}, lambda e: None)
    job.start(apples.to_check(project), "critic")
    await job.wait()
    assert project.store.image(one["id"])["critique"]["verdict"] == "clean" and job.flagged == 0
    with pytest.raises(apples.AppleError, match="up to date"):
        apples.CheckRun(project, app, lambda e: None).start(apples.to_check(project), "both")
