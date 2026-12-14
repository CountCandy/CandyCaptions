"""Two-step captions (owner, 9 December): a fact sheet from the image alone, then the caption from the fact sheet."""

import pytest

from candycaption import capstep, checks, factory, multitag, recipes, trials
from candycaption.client import ModelClient
from candycaption.dataset import Project
from candycaption.imaging import prepare_data_url

from conftest import make_image


def open_project(folder):
    project = Project(folder)
    project.scan()
    return project


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "set"
    folder.mkdir()
    make_image(folder / "a (1).png", (200, 60, 60), tags="kandy, 1girl, apron")
    make_image(folder / "a (2).png", (60, 200, 60), tags="kandy, 1girl, mermaid")
    make_image(folder / "a (3).png", (60, 60, 200), tags="kandy, 1girl")
    return folder


async def run(project, settings, scope="new", events=None, **more):
    job = factory.CaptionRun(project, settings, (events.append if events is not None else lambda e: None))
    job.start(factory.todo(project, scope), factory.caption_recipe(project.store.settings()), **more)
    await job.wait()
    return job


def test_the_two_step_recipes_are_the_defaults_and_say_what_each_step_gets(data_dir):
    book = {r["id"]: r for r in recipes.load_recipes()}
    style = book["style-2step"]
    assert recipes.two_step(style) and not recipes.two_step(book["style"]) and style["default"] and not book["style"]["default"]
    assert style["thinking"] == {"caption": True, "sheet": True}
    # Step 1: the image and the hints, never the tags.
    first = recipes.sheet_messages(style, "data:image/png;base64,AA==", "She is a mermaid.", facts="All ink drawings.")
    text = first[1]["content"][1]["text"]
    assert first[0]["content"].startswith("You look at one image and fill in a fact sheet") and first[1]["content"][0]["type"] == "image_url"
    assert "Note from the owner: She is a mermaid." in text and "All ink drawings." in text and "Tags:" not in text
    # Step 2: the image first, then the fact sheet, the tags and the hints.
    second = recipes.caption_messages(style, "data:image/png;base64,AA==", "1girl, mermaid", "She is a mermaid.", facts="All ink drawings.",
                                      sheet="COLOR MODE: full color")
    parts = second[1]["content"]
    assert [p["type"] for p in parts] == ["image_url", "text"] and style["step2_image"] is True
    assert "Fact sheet, from looking at the image:\nCOLOR MODE: full color" in parts[1]["text"]
    assert "Tags: 1girl, mermaid" in parts[1]["text"] and "She is a mermaid." in parts[1]["text"]
    assert parts[1]["text"].index("Fact sheet") < parts[1]["text"].index("Tags:") < parts[1]["text"].index("Note from the owner")
    for key in ("style-2step", "character-2step", "concept-2step"):
        system = book[key]["system"]
        assert "You are given the image, a fact sheet that was filled in from it, a list of tags" in system
        assert "You do not see the image" not in system and "look at the image itself to verify what is actually drawn" in system
        assert 'Never write that a body part, feature, or expression is "not visible"' in system
    assert "Leave out the fact sheet's STYLE AND MEDIUM line entirely, AND strip any mention" in style["system"] and "sparkles, bokeh circles" in style["system"]
    assert "Do not mistake pencil hatching or shading lines for fabric stripes" in style["sheet_system"]
    assert "its own fill color (not the color of the text inside it)" in style["sheet_system"]
    # A recipe can leave the image out of step 2: then the message is text alone.
    blind = recipes.caption_messages({**style, "step2_image": False}, "data:image/png;base64,AA==", "1girl", "", sheet="COLOR MODE: full color")
    assert isinstance(blind[1]["content"], str) and "COLOR MODE: full color" in blind[1]["content"]
    assert "fixed traits" in book["character-2step"]["system"] and "needs your concept" in recipes.ready(book["concept-2step"])
    # A copy stays two-step; emptying the fact sheet prompt makes it one request again; a half-made one is refused.
    mine = recipes.duplicate_recipe("style-2step", "Style, my two-step")
    assert recipes.two_step(mine)
    with pytest.raises(recipes.RecipeError, match="fact sheet line"):
        recipes.save_recipe(mine["id"], {"sheet_line": "The sheet."})
    one = recipes.save_recipe(mine["id"], {"sheet_system": ""})
    assert not recipes.two_step(one) and one["sheet_line"] == ""
    recipes.delete_recipe(mine["id"])


async def test_two_requests_write_one_caption(settings, folder):
    project = open_project(folder)
    image = project.store.image_by_rel("a (2).png")
    url = prepare_data_url(project.path(image), 512, "#ffffff")
    recipe = recipes.get_recipe("style-2step")
    client = ModelClient(settings)
    try:
        got = await capstep.write_caption(client, "mock-captioner", recipe, url, "1girl, mermaid", "She is a mermaid.", 3)
        bad = await capstep.write_caption(client, "mock-captioner", recipe, url, "1girl", "mock_sheet_error", 1)
    finally:
        await client.close()
    sheet = got["sheet"]
    assert sheet["error"] == "" and sheet["text"].startswith("COLOR MODE: full color") and "the owner says: She is a mermaid." in sheet["text"]
    assert "TEXT: none" in sheet["text"] and "EFFECTS: none" in sheet["text"]                 # step 1 had the image and no tags
    assert len(sheet["request"]["messages"][1]["content"]) == 2
    assert [p["type"] for p in got["request"]["messages"][1]["content"]] == ["image_url", "text"]      # step 2: the image first
    assert "Written from a fact sheet (two squares, seed 3), with an image." in got["caption"] and "listed 2 tags" in got["caption"]
    assert got["error"] == "" and got["shown"]["two_step"] is True
    # A failed fact sheet ends there: no caption request is sent.
    assert bad["caption"] == "" and bad["request"] is None and "The fact sheet (step 1) failed" in bad["error"]


async def test_candy_factory_makes_every_fact_sheet_first_and_keeps_them(settings, folder):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy"})
    project.store.update_image(project.store.image_by_rel("a (2).png")["id"], note="She is a mermaid.")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    events = []
    job = await run(project, settings, events=events)
    assert job.state == "done" and job.done == 3 and job.failed == 0 and job.steps == 2
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    # Every fact sheet was made before any caption was written.
    steps = [(e["step_number"], e["step_done"], e["done"]) for e in events if e["type"] == "factory_progress"]
    assert (1, 3, 0) in steps and all(done == 0 for number, _, done in steps if number == 1)
    image = project.store.image_by_rel("a (2).png")
    sheet, record = image["factsheet"], image["captionrun"]
    assert sheet["text"].startswith("COLOR MODE") and sheet["hint"] == "She is a mermaid." and "Tags:" not in sheet["message"]
    assert record["recipe"]["id"] == "style-2step" and record["sheet"]["at"] == sheet["at"] and "with an image" in record["caption"]
    assert "Fact sheet, from looking at the image:\nCOLOR MODE" in record["message"] and "Tags: 1girl, mermaid" in record["message"]
    assert not factory.todo(project, "new") and factory.rows(project, [])[1]["sheet"].startswith("COLOR MODE")

    # A changed tag puts the caption out of date, not the fact sheet: the next run reuses it.
    (folder / "a (2).txt").write_text("kandy, 1girl, mermaid, starfish", encoding="utf-8")
    assert factory.out_of_date(project, project.store.image_by_rel("a (2).png")) == "the tags changed"
    events.clear()
    job = await run(project, settings, events=events)
    again = project.store.image_by_rel("a (2).png")
    assert job.done == 1 and again["factsheet"]["at"] == sheet["at"] and "listed 3 tags" in again["captionrun"]["caption"]
    assert any("1 fact sheet still good and reused" in e.get("step", "") for e in events)

    # A changed hint puts the fact sheet out of date, so step 1 runs again for that image.
    project.store.update_image(again["id"], note="She is a mermaid on a rock.")
    assert factory.sheet_stale(project.store.image_by_rel("a (2).png"), job.recipe, "She is a mermaid on a rock.", "") == "the hint changed"
    await run(project, settings)
    newer = project.store.image_by_rel("a (2).png")
    assert newer["factsheet"]["at"] != sheet["at"] and "on a rock" in newer["factsheet"]["text"] and not factory.out_of_date(project, newer)

    # "Every image" reuses good fact sheets unless asked to make them again.
    kept = newer["factsheet"]["at"]
    await run(project, settings, scope="all")
    assert project.store.image_by_rel("a (2).png")["factsheet"]["at"] == kept
    await run(project, settings, scope="all", fresh_sheets=True)
    fresh = project.store.image_by_rel("a (2).png")
    assert fresh["factsheet"]["at"] != kept and not factory.out_of_date(project, fresh)

    # An edit to the recipe's caption prompt puts its captions out of date, and leaves the fact sheets good.
    recipes.save_recipe("style-2step", {"request": "Write the caption from this fact sheet. Be brief."})
    fresh = project.store.image_by_rel("a (2).png")
    assert factory.out_of_date(project, fresh) == "the recipe's prompts changed"
    assert factory.sheet_stale(fresh, recipes.get_recipe("style-2step"), fresh["note"], "") == ""
    recipes.delete_recipe("style-2step")                                             # Reset


async def test_a_failed_fact_sheet_marks_the_image_and_writes_no_caption(settings, folder):
    project = open_project(folder)
    project.store.update_image(project.store.image_by_rel("a (1).png")["id"], note="mock_sheet_error")
    job = await run(project, settings)
    assert job.state == "done" and job.done == 3 and job.failed == 1
    bad = project.store.image_by_rel("a (1).png")
    assert bad["factsheet"]["error"] and not bad["captionrun"]["caption"] and "fact sheet (step 1) failed" in bad["captionrun"]["error"]
    assert [i["rel"] for i in factory.todo(project, "new")] == ["a (1).png"]          # marked; nothing was tried twice


async def test_taste_test_runs_a_two_step_recipe_beside_a_one_request_one(settings, folder):
    project = open_project(folder)
    config = trials.plan(project, {"arms": ["style-2step", "style"], "seeds": [1], "images": "all", "hints": "with"})
    job = trials.TrialJob(project, settings, lambda e: None)
    trial_id = job.start("two-step against one request", config)
    await job.wait()
    assert job.state == "done", job.message
    trial = project.store.trial(trial_id)
    two = next(r for r in trial["results"] if r["arm"] == "style-2step")
    one = next(r for r in trial["results"] if r["arm"] == "style")
    assert two["sheet"]["text"].startswith("COLOR MODE") and "with an image" in two["caption"] and "sheet" not in one
    assert "Fact sheet, from looking at the image:\nCOLOR MODE" in two["message"]
    assert project.store.image_by_rel("a (1).png").get("factsheet") is None           # a test leaves Candy Factory's fact sheets alone
    d = trials.detail(trial)
    assert d["arms"][0]["two_step"] and next(iter(d["images"][0]["cells"].values()))[0]["sheet"]["text"]
    text = trials.export_markdown(trial)
    assert "Fact sheet prompt (step 1):" in text and "<summary>Fact sheet (step 1," in text and "- Two-step: yes." in text
    assert trials.export_json(trial)["results"][0]["fact_sheet"]["text"].startswith("COLOR MODE")
    shown = await trials.preview(project, settings, project.store.image_by_rel("a (1).png"), recipes.get_recipe("style-2step"), True)
    assert shown["two_step"] and "Tags:" not in shown["message"] and "Tags: kandy, 1girl, apron" in shown["then"]


def test_parent_and_child_tags_collapse_to_the_most_specific():
    pairs = multitag.collapse_pairs(multitag.COLLAPSE_LIST)
    tags = ["sweater", "grey sweater", "vest", "grey vest", "sweater vest", "grey sweater vest", "apron", "maid apron",
            "cup", "disposable cup", "disposable coffee cup", "wand", "holding wand", "back", "arms behind back", "chair", "on chair",
            "fox ears", "animal ears", "shoes", "black mary janes", "skirt", "miniskirt", "socks", "tabi", "handheld game console", "game boy",
            "shirt", "shirt lift", "senko (sewayaki kitsune no senko-san)", "1girl"]
    dropped = multitag.collapse(tags, pairs)
    # The same last word, with the other words anywhere in the longer tag.
    assert dropped["grey vest"] == "grey sweater vest" and dropped["sweater vest"] == "grey sweater vest" and dropped["vest"] == "grey sweater vest"
    assert dropped["apron"] == "maid apron" and dropped["cup"] == "disposable coffee cup" and dropped["disposable cup"] == "disposable coffee cup"
    # The owner's list: a specific tag with another word.
    assert dropped["sweater"] == "grey sweater vest" and dropped["grey sweater"] == "grey sweater vest"
    assert dropped["animal ears"] == "fox ears" and dropped["shoes"] == "black mary janes" and dropped["skirt"] == "miniskirt"
    assert dropped["socks"] == "tabi" and dropped["handheld game console"] == "game boy"
    # A tag that says what is done with a thing, or where it is, never drops the thing.
    assert not {"wand", "back", "chair", "shirt", "1girl", "grey sweater vest", "maid apron"} & set(dropped)
    assert multitag.collapse(["apron", "maid apron"], []) == {"apron": "maid apron"} and multitag.collapse(["sweater", "sweater vest"], []) == {}
    assert multitag.collapse_pairs("fox ears / cat ears -> animal ears\nnot a pair\n") == [(["fox", "ears"], ["animal", "ears"]), (["cat", "ears"], ["animal", "ears"])]
    cfg = multitag.config({})
    assert cfg["collapse"] is True and "sweater vest -> sweater" in cfg["collapse_list"] and cfg["keep_meta"] == ["character", "copyright", "meta"]
    with pytest.raises(multitag.MultiTagError, match="specific tag -> general tag"):
        multitag.check_config({"collapse_list": "apron, maid apron"}, cfg)
    assert multitag.check_config({"collapse_list": " tabi  ->  socks \n\n"}, cfg)["collapse_list"] == "tabi -> socks"


def test_the_code_checks_flag_form_and_let_a_stated_signature_through():
    text = ('A girl in a grey_sweater_vest stands.  A sign reads "IT WORKS\\nNOW". A signature sits in the corner.\n\n'
            "A second paragraph mentions rating:g here.")
    found = [f["found"] for f in checks.check(text, ["signature"])]
    form = [item for f in found for item in f.get("format", [])]
    assert {"more than one paragraph", "a double space", "a raw tag (grey_sweater_vest)", "a literal \\n", "a rating (rating:g)"} <= set(form)
    assert any(f.get("banned") == ["signature"] for f in found)
    assert checks.check("A signature sits in the corner.", ["signature"], "There is a signature at the bottom.") == []
    assert checks.check("A plain sentence. Another one follows it.", ["signature"]) == []
    assert "format" in checks.summary(checks.check("She wears a grey_sweater_vest.", []))
    # Ratings and artists are kept out of the tag files by a jar that starts ticked; halftone is no longer a banned word.
    from candycaption.tagger import tag_rules
    from candycaption.wordlists import DEFAULT_WORDLISTS
    assert "rating:*" in tag_rules({})[1] and "explicit" in tag_rules({})[1]
    style = next(jar for jar in DEFAULT_WORDLISTS["leave_out"] if jar["id"] == "style")
    assert "halftone" not in style["phrases"] and "screentone" not in style["phrases"] and "halftone" not in style["tags"]


# -- the polish pass after the owner's fifth tagging test (9 December) -----------------------------

def test_the_style_jar_takes_bracketed_style_and_medium_tags():
    from candycaption.tagger import arrange, tag_rules
    from candycaption.wordlists import DEFAULT_WORDLISTS

    assert "* (style)" in next(jar for jar in DEFAULT_WORDLISTS["leave_out"] if jar["id"] == "style")["tags"]
    _, never = tag_rules({"leave_out": {"style": True}})
    kept = arrange(["1girl", "toon (style)", "official style", "graphite (medium)", "hair ribbon"], [], never)
    assert kept == ["1girl", "hair ribbon"]
    # With the jar unticked (it starts unticked: only a style LoRA wants it) they stay.
    assert "toon (style)" in arrange(["toon (style)"], [], tag_rules({"leave_out": {"style": False}})[1])


def test_collapse_drops_only_the_bare_word_among_placed_ribbons_and_bows():
    pairs = multitag.collapse_pairs(multitag.COLLAPSE_LIST)
    assert multitag.collapse(["neck ribbon", "back ribbon", "hair ribbon", "ribbon"], pairs).keys() == {"ribbon"}
    assert multitag.collapse(["hair bow", "back bow", "bow"], pairs).keys() == {"bow"}


def test_both_audit_prompts_have_the_new_wording_and_the_strict_one_is_the_default(data_dir):
    book = {r["id"]: r for r in recipes.load_recipes()}
    for recipe_id in ("audit-b", "audit-b2"):
        text = book[recipe_id]["system"]
        assert 'Pick "straight-on" ONLY when the subject is facing directly and symmetrically head-on toward the camera.' in text
        assert "For a normal eye-level 3/4 view with no tilt, return []." in text and "only when none of those apply" not in text
        assert "Pick exactly one tag per conflict group, EXCEPT for color groups" in text and "heterochromia" in text
        assert "Always pick only one tag for mutually exclusive groups like hair length or series." in text
        assert "pick the tag or tags that are correct in the image" not in text
    assert recipes.audit_recipe({}, "hybrid-b")["id"] == "audit-b2"                 # strict on hidden things
    assert recipes.audit_recipe({"audit_recipe_b": "audit-b"}, "hybrid-b")["id"] == "audit-b"      # Audit B is still there to pick


async def test_one_tagging_system_alone_is_a_test(settings, folder, monkeypatch):
    project = open_project(folder)
    with pytest.raises(trials.TrialError, match="at least one"):
        trials.plan(project, {"kind": "tagging", "arms": []})
    config = trials.plan(project, {"kind": "tagging", "arms": [{"system": "classic"}], "hints": "with", "seeds": [1]})
    assert [a["id"] for a in config["arms"]] == ["classic"]
    job = trials.TrialJob(project, settings, lambda e: None)
    trial_id = job.start("classic alone", config)
    await job.wait()
    assert job.state == "done", job.message
    d = trials.detail(project.store.trial(trial_id))
    assert len(d["arms"]) == 1 and d["summary"][0]["only"] == 0 and "## Totals" in trials.export_markdown(project.store.trial(trial_id))


async def test_clean_slate_deletes_tags_and_captions_and_never_a_hint(settings, folder, data_dir):
    project = open_project(folder)
    project.store.save_settings({**project.store.settings(), "known_facts": "All ink drawings."})
    first = project.store.image_by_rel("a (1).png")
    project.store.update_image(first["id"], note="She holds a wand.", multitag={"models": {}}, tagcheck={"system": "hybrid-b"})
    await run(project, settings)
    (folder / "a (1)_nl.txt").write_text("A caption.\n", encoding="utf-8")
    # Counting first changes nothing.
    would = project.clear(["tags", "captions", "sheets"], dry=True)
    assert would["tag_files"] == 3 and would["caption_files"] == 1 and would["captions"] == 3 and would["sheets"] == 3 and would["tag_reviews"] == 1
    assert (folder / "a (1).txt").exists() and project.store.image_by_rel("a (1).png")["captionrun"]
    done = project.clear(["tags", "captions", "sheets"])
    assert not list(folder.glob("*.txt")) and len(list(folder.glob("*.png"))) == 3           # the images stay
    after = project.store.image_by_rel("a (1).png")
    assert after["note"] == "She holds a wand." and project.store.settings()["known_facts"] == "All ink drawings."      # hints are kept
    assert not after.get("captionrun") and not after.get("factsheet") and not after.get("tagcheck")
    assert after["multitag"] == {"models": {}}                                              # the readings were not ticked
    # The deleted files are in the backup folder, outside the dataset.
    from pathlib import Path
    backup = Path(done["backup"])
    assert (backup / "a (1).txt").read_text(encoding="utf-8").startswith("kandy") and (backup / "a (1)_nl.txt").exists()
    assert folder not in backup.parents
    assert project.clear(["readings"])["readings"] == 1 and not project.store.image_by_rel("a (1).png").get("multitag")
    assert factory.todo(project, "new") and len(factory.todo(project, "new")) == 3          # everything is to do again


def test_step_2_can_be_switched_to_text_only_and_the_switch_is_kept(data_dir):
    mine = recipes.duplicate_recipe("style-2step", "Style, two-step, blind")
    assert mine["step2_image"] is True and recipes.step2_sees_image(mine)
    saved = recipes.save_recipe(mine["id"], {"step2_image": False})
    assert saved["step2_image"] is False and not recipes.step2_sees_image(recipes.get_recipe(mine["id"]))
    # A two-step recipe saved before the switch existed sees the image; a one-request recipe has no such switch.
    assert recipes.step2_sees_image({"sheet_system": "x"}) and "step2_image" not in recipes.save_recipe(mine["id"], {"sheet_system": ""})
    recipes.delete_recipe(mine["id"])


def test_the_checks_flag_the_new_style_words_and_not_visible():
    from candycaption import checks
    from candycaption.wordlists import DEFAULT_WORDLISTS
    ban = next(j for j in DEFAULT_WORDLISTS["leave_out"] if j["id"] == "style")["phrases"]
    found = lambda text, words=ban: [f["found"] for f in checks.check(text, words)]
    assert found("A single brushstroke crosses the sky.") == [{"banned": ["brushstroke"]}]
    assert found("Soft shading falls on her face.") == [{"banned": ["shading"]}]
    assert found("Paint splatters and an ink splatter dot the wall.") == [{"banned": ["paint splatters", "ink splatter"]}]
    assert found("She stands on shaded ground in the shade.") == []
    # "not visible" is flagged for every recipe (no banned words needed), but not inside quotation marks.
    assert found("Her feet are not visible.", []) == [{"format": ['"not visible" (a fact sheet placeholder)']}]
    assert found('A sign reads "not visible".', []) == []


def test_step_2_audits_the_fact_sheet_and_gaze_is_no_longer_held_back(data_dir):
    book = {r["id"]: r for r in recipes.load_recipes()}
    for key in ("style-2step", "character-2step", "concept-2step"):
        recipe = book[key]
        assert recipe["request"] == ("Audit the fact sheet against the image and tags, correct any errors in color, gaze, crop, "
                                     "or clothing, and write the final caption.")
        assert "Before writing, explicitly verify five error-prone areas against the image itself" in recipe["system"]
        assert "(5) counts of people and objects" in recipe["system"] and "the reply is the caption alone" in recipe["system"]
        assert "only when clearly visible in the image or stated by the owner" in recipe["system"]
        assert "only when the fact sheet or the owner states them" not in recipe["system"]
        assert 'say "looking at the viewer" whenever the eyes make direct eye contact' in recipe["sheet_system"]
        assert "Never assume a character is looking at the viewer" not in recipe["sheet_system"]
        assert "closed, hidden, or too small to tell, do not guess" in recipe["sheet_system"]


def test_the_full_look_character_recipe_describes_the_character_as_drawn(data_dir):
    """Owner, 11 December: drawn characters vary from image to image (an eye color that is off, fur or a tail that
    is missing), so the Character default describes the whole look as each image draws it."""
    book = {r["id"]: r for r in recipes.load_recipes()}
    full, old = book["character-full-2step"], book["character-2step"]
    assert full["default"] and not old["default"] and full["kind"] == "character" and recipes.two_step(full) and full["step2_image"]
    assert "Do not describe the character's fixed traits" in old["system"] and "fixed traits" not in full["system"]
    for said in ("Describe the character's whole look as this image draws it", "Describe only what this image shows",
                 "say what it is and where it sits", "skin lit pink is not pink skin", "never from these instructions", "where this image plainly draws the character another way, the image wins",
                 "When no name is given, do not name the character", "Before writing, explicitly verify five error-prone areas"):
        assert said in full["system"], said
    assert "tufts of white fur" not in full["system"]          # an example that fit the owner's character was copied into captions
    assert full["sheet_system"] == old["sheet_system"] and full["request"] == old["request"]          # only step 2's wording differs
