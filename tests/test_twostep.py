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
    # Step 2: the fact sheet, the tags and the hints, and no image.
    second = recipes.caption_messages(style, "data:image/png;base64,AA==", "1girl, mermaid", "She is a mermaid.", facts="All ink drawings.",
                                      sheet="COLOR MODE: full color")
    assert isinstance(second[1]["content"], str) and "Fact sheet, from looking at the image:\nCOLOR MODE: full color" in second[1]["content"]
    assert "Tags: 1girl, mermaid" in second[1]["content"] and "She is a mermaid." in second[1]["content"]
    assert "Leave out the fact sheet's style and medium line" in style["system"] and "sparkles, bokeh circles" in style["system"]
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
    assert len(sheet["request"]["messages"][1]["content"]) == 2 and isinstance(got["request"]["messages"][1]["content"], str)
    assert "Written from a fact sheet (two squares, seed 3), with no image." in got["caption"] and "listed 2 tags" in got["caption"]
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
    assert record["recipe"]["id"] == "style-2step" and record["sheet"]["at"] == sheet["at"] and "with no image" in record["caption"]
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
    assert two["sheet"]["text"].startswith("COLOR MODE") and "with no image" in two["caption"] and "sheet" not in one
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
