"""The mass stage in Label Maker (owner, 11 December): tags put on many images at once, by the owner or by the model
from the owner's own tags and their meanings, kept apart in the review's FROM MASS ADD row."""

import pytest

from candycaption import owntags, recipes, tagcheck, trials
from candycaption.dataset import Project

from conftest import make_image

OWN = "horn eyebrows: small horns where the eyebrows would be, mock yes\nwhite_dragon_tail: a long furry tail, mock no\nfurry forehead: mock flip"


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "set"
    folder.mkdir()
    make_image(folder / "a (1).png", (200, 60, 60), tags="1girl, solo, apron")
    make_image(folder / "a (2).png", (60, 200, 60), tags="1girl, horns")
    make_image(folder / "a (3).png", (60, 60, 200))                              # never tagged, so never reviewed
    made = Project(folder)
    made.scan()
    return made


async def checked(project, settings):
    job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    job.start("check", job.check_todo("new"))
    await job.wait()
    assert job.state == "done", job.message


def row(project, rel):
    image = project.store.image_by_rel(rel)
    return tagcheck.view(image, tagcheck.split_tags(project.read_tags(image)) if hasattr(tagcheck, "split_tags") else project.read_tags(image).split(", "))


def test_typed_tags_are_split_at_commas():
    assert tagcheck.typed_tags("hairbun, long_hair") == ["hairbun", "long hair"]
    assert tagcheck.typed_tags(" Red_Hair ,red hair,\nblue   eyes,, ") == ["Red Hair", "blue eyes"]
    assert tagcheck.typed_tags("^_^, >_<, o_o, :3") == ["^_^", ">_<", "o_o", ":3"]            # faces keep their underscore
    assert tagcheck.typed_tags("") == [] and tagcheck.typed_tags("one tag") == ["one tag"]
    assert owntags.parse_list(OWN + "\n\n- horn eyebrows: again\nno meaning here") == [
        {"tag": "horn eyebrows", "meaning": "small horns where the eyebrows would be, mock yes"},
        {"tag": "white dragon tail", "meaning": "a long furry tail, mock no"}, {"tag": "furry forehead", "meaning": "mock flip"},
        {"tag": "no meaning here", "meaning": ""}]


async def test_the_owner_adds_tags_to_many_images_and_they_get_their_own_row(settings, project):
    await checked(project, settings)
    one = project.store.image_by_rel("a (1).png")
    record, added = tagcheck.mass_add(one["tagcheck"], tagcheck.typed_tags("furry forehead, horn_eyebrows, apron"))
    assert added == ["furry forehead", "horn eyebrows"]                              # "apron" is in the list already
    project.store.update_image(one["id"], tagcheck=record)
    seen = row(project, "a (1).png")
    assert seen["mass"] == [{"tag": "furry forehead", "by": "you"}, {"tag": "horn eyebrows", "by": "you"}]
    assert [a["tag"] for a in seen["add"]] == [] and "horn eyebrows" in seen["final"] and not seen["in_file"]
    # One click takes a mass tag off this image; it is then not a "removed" tag, it is simply gone.
    record = tagcheck.hand_edit(record, "out", "horn eyebrows")
    project.store.update_image(one["id"], tagcheck=record)
    seen = row(project, "a (1).png")
    assert [m["tag"] for m in seen["mass"]] == ["furry forehead"] and "horn eyebrows" not in [r["tag"] for r in seen["remove"]]
    # Taking the mass tags back, and a new check keeping the ones that are there.
    record, gone = tagcheck.mass_remove(record, ["furry forehead", "apron"])
    assert gone == ["furry forehead"] and tagcheck.mass_tags(record) == []
    # Saving writes mass tags into the tag file like any other reviewed tag.
    record, _ = tagcheck.mass_add(one["tagcheck"], ["furry forehead"])
    project.store.update_image(one["id"], tagcheck=record)
    tagcheck.save_tags(project, [one["id"]])
    assert "furry forehead" in project.read_tags(project.store.image(one["id"]))


async def test_the_model_places_the_owners_own_tags(settings, project):
    await checked(project, settings)
    ds = project.store.settings()
    project.store.save_settings({**ds, "own_tags": OWN})
    assert [i["rel"] for i in owntags.todo(project)] == ["a (1).png", "a (2).png"]                 # only reviewed images
    app = {**settings, "hybrid": {"_v": 2, "audit_votes": 3}}
    job = owntags.OwnTagsJob(project, app, lambda e: None)
    job.start(owntags.todo(project))
    await job.wait()
    assert job.state == "done" and job.done == 2 and job.failed == 0, job.message
    seen = row(project, "a (1).png")
    # "mock yes" is present, "mock no" absent, and "mock flip" has no seed here so every vote says present.
    assert seen["mass"] == [{"tag": "furry forehead", "by": "model"}, {"tag": "horn eyebrows", "by": "model"}]
    run = project.store.image_by_rel("a (1).png")["tagcheck"]["mass"]["run"]
    assert run["present"] == ["horn eyebrows", "furry forehead"] and run["votes_asked"] == 3 and run["votes_lost"] == 0 and not run["error"]
    assert "- white dragon tail: a long furry tail, mock no" in run["message"] and len(run["votes"]) == 3
    assert owntags.todo(project) == []                                                             # nothing left for this list
    # The owner takes one off an image; asking again does not put it back there.
    one = project.store.image_by_rel("a (1).png")
    project.store.update_image(one["id"], tagcheck=tagcheck.hand_edit(one["tagcheck"], "out", "furry forehead"))
    job = owntags.OwnTagsJob(project, app, lambda e: None)
    job.start(owntags.todo(project, "all"))
    await job.wait()
    assert [m["tag"] for m in row(project, "a (1).png")["mass"]] == ["horn eyebrows"]
    assert [m["tag"] for m in row(project, "a (2).png")["mass"]] == ["furry forehead", "horn eyebrows"]
    # A changed meaning makes every answer out of date; a tag the model no longer calls present is taken back.
    project.store.save_settings({**project.store.settings(), "own_tags": "horn eyebrows: mock no"})
    assert len(owntags.todo(project)) == 2
    job = owntags.OwnTagsJob(project, app, lambda e: None)
    job.start(owntags.todo(project))
    await job.wait()
    assert row(project, "a (2).png")["mass"] == []
    # A reply that is not JSON marks the image and adds nothing; no list at all cannot start.
    project.store.save_settings({**project.store.settings(), "own_tags": "odd tag: mock_prose"})
    job = owntags.OwnTagsJob(project, app, lambda e: None)
    job.start(owntags.todo(project))
    await job.wait()
    assert job.failed == 2 and "None of the replies could be read" in row(project, "a (1).png")["mass_run"]["error"]
    project.store.save_settings({**project.store.settings(), "own_tags": ""})
    with pytest.raises(owntags.OwnTagError, match="Write your own tags first"):
        owntags.OwnTagsJob(project, app, lambda e: None).start(owntags.todo(project, "all"))


def test_votes_decide_and_only_listed_tags_count():
    items = owntags.parse_list("a tag: x\nb tag: y")
    assert owntags.read_reply('{"present": ["A_Tag", "made up"], "absent": []}', items) == {"present": ["a tag"], "absent": ["b tag"]}
    assert owntags.read_reply("no json here", items) is None
    yes, no = {"present": ["a tag", "b tag"], "absent": []}, {"present": ["a tag"], "absent": ["b tag"]}
    assert owntags.decide([yes, no, no], items) == ["a tag"] and owntags.decide([yes, yes, no], items) == ["a tag", "b tag"]
    assert owntags.decide([yes, no], items) == ["a tag"] and owntags.decide([], items) == []
    recipe = recipes.get_recipe("own-tags")
    assert recipe["step"] == "owntags" and "When you cannot tell, the tag is absent." in recipe["system"]
    text = owntags.user_text(recipe, items, "She has a tail here.", "A dragon girl.")
    assert "- a tag: x\n- b tag: y" in text and "She has a tail here." in text and "A dragon girl." in text


async def test_the_list_can_be_tried_in_taste_test(settings, project):
    before = {i["rel"]: i.get("tagcheck") for i in project.store.images()}
    job = trials.TrialJob(project, settings, lambda e: None)
    trial_id = job.start("try", owntags.plan(project, {"own_tags": OWN, "seeds": [1, 2], "images": "all"}, settings))
    await job.wait()
    assert job.state == "done" and job.total == 6 and job.failed == 0, job.message
    assert {i["rel"]: i.get("tagcheck") for i in project.store.images()} == before                 # no review was touched
    trial = project.store.trial(trial_id)
    by = {(r["rel"], r["seed"]): r for r in trial["results"]}
    assert by[("a (1).png", 1)]["present"] == ["horn eyebrows", "furry forehead"] and by[("a (1).png", 2)]["present"] == ["horn eyebrows"]
    sent = by[("a (3).png", 1)]["check"]["request"]
    assert [p["type"] for p in sent["messages"][1]["content"]] == ["image_url", "text"] and sent["seed"] == 1
    d = trials.detail(trial)
    rows = {s["tag"]: s for s in d["summary"]}
    assert d["kind"] == "owntags" and (rows["horn eyebrows"]["always"], rows["white dragon tail"]["never"], rows["furry forehead"]["split"]) == (3, 3, 3)
    assert d["images"][0]["steady"]["own-tags"] == {"horn eyebrows": 2, "white dragon tail": 0, "furry forehead": 1}
    page = trials.export_markdown(trial)
    assert "| Your own tags | furry forehead | 3 | 0 | 0 | 3 |" in page and trials.export_json(trial)["kind"] == "your own tags"
    with pytest.raises(owntags.OwnTagError, match="Write the tags to try"):
        owntags.plan(project, {"own_tags": "  "}, settings)


async def test_the_trigger_word_can_be_written_into_the_captions_as_her_name(settings, project):
    from candycaption import apples, checks, factory, sweettalk
    ds = project.store.settings()
    project.store.save_settings({**ds, "trigger": "priscccilla", "prefill_id": "character"})
    recipe = factory.run_recipe(project)
    assert "character_name" not in recipe and "The character's name is" not in recipes.user_text(recipe, "1girl", "", "")
    assert tagcheck.caption_name(project) == ""                                    # off until the owner ticks it
    project.store.save_settings({**project.store.settings(), "caption_name": True})
    recipe = factory.run_recipe(project)
    said = recipes.user_text(recipe, "1girl", "A note.", "", "COLOR MODE: full color")
    assert recipe["id"] == "character-full-2step" and said.endswith(
        "The character's name is priscccilla. Write it exactly this way, letter for letter, even if it looks misspelled, "
        "and do not use anything you may know about a character with a similar name.")
    assert "Name the character only when the owner gives a name for them" in recipe["system"]
    # The fact sheet step and the tag check are never told the name.
    assert "priscccilla" not in recipes.sheet_text(recipe, "A note.", "") and "priscccilla" not in tagcheck.user_message(["1girl"], "", None, "")
    # A run writes it, and a caption that comes back without it is flagged.
    job = factory.CaptionRun(project, settings, lambda e: None)
    one = project.store.image_by_rel("a (1).png")
    project.store.update_image(project.store.image_by_rel("a (2).png")["id"], note="mock_noname")
    job.start([i for i in project.store.images()], recipe)
    await job.wait()
    assert job.state == "done", job.message
    rows = {r["rel"]: r for r in factory.rows(project, [])}
    assert rows["a (1).png"]["caption"].startswith("priscccilla is shown.") and rows["a (1).png"]["flags"] == []
    assert rows["a (2).png"]["flags"][0]["found"]["format"] == ['the name "priscccilla" is missing or misspelled']
    assert checks.check("Priscilla stands in the snow.", [], "", "priscccilla")[0]["found"]["format"] == ['the name "priscccilla" is missing or misspelled']
    assert checks.check("Priscccilla stands in the snow.", [], "", "priscccilla") == [] and checks.check("She stands.", [], "", "") == []
    # The critic and Sweet Talk are told the name is meant; switching it off marks those captions out of date.
    assert not factory.out_of_date(project, project.store.image(one["id"]))
    assert "The owner calls the character \"priscccilla\"" in apples.critic_text(recipes.get_recipe("critic"), "priscccilla stands.", name="priscccilla")
    assert "priscccilla" not in apples.critic_text(recipes.get_recipe("critic"), "She stands.", name="priscccilla")
    assert "The character's name is priscccilla." in sweettalk.first_message("cap", "", "", "", "fix", "", "priscccilla")
    project.store.save_settings({**project.store.settings(), "caption_name": False})
    assert "the name to write in captions changed" in factory.out_of_date(project, project.store.image(one["id"]))


# -- Styles: a second list, kept apart, in its own row (owner, 12 December) ---------------------------------

STYLES = "flat color: flat fills, mock yes\nrealistic: lifelike, mock yes\npixel art: square pixels, mock no"


def test_a_new_dataset_starts_with_the_twenty_five_style_tags(project):
    items = owntags.parse_list(project.store.settings()["style_tags"])
    assert len(items) == 25 and all(i["meaning"] for i in items)
    assert [i["tag"] for i in items][:4] == ["realistic", "photorealistic", "anime coloring", "toon (style)"]
    recipe = owntags.own_recipe("", "style")
    assert recipe["step"] == "styletags" and recipe["id"] == "style-tags"
    with pytest.raises(owntags.OwnTagError):
        owntags.own_recipe("own-tags", "style")                    # the two lists do not share a prompt


async def test_styles_get_their_own_row_and_a_style_the_taggers_gave_is_not_added_twice(settings, project, monkeypatch):
    make = project.folder / "a (2).txt"
    make.write_text("1girl, horns, Flat_Color", encoding="utf-8")       # as if a tagger had placed this style
    project.scan()
    await checked(project, settings)
    project.store.save_settings({**project.store.settings(), "own_tags": OWN, "style_tags": STYLES})
    sent = []
    real = owntags.messages
    monkeypatch.setattr(owntags, "messages", lambda *a, **k: sent.append(real(*a, **k)) or sent[-1])
    job = owntags.OwnTagsJob(project, settings, lambda e: None, which="style")
    job.start(owntags.todo(project, "new", None, "style"))
    await job.wait()
    assert job.state == "done" and job.status()["which"] == "style", job.message
    # One request holds only the style list: none of the owner's own tags are in it.
    text = sent[0][1]["content"][1]["text"]
    assert "The style tags and what each means:" in text and "horn eyebrows" not in text and "flat color" in text
    one, two = row(project, "a (1).png"), row(project, "a (2).png")
    assert one["styles"] == [{"tag": "flat color", "by": "style"}, {"tag": "realistic", "by": "style"}] and one["mass"] == []
    # The second image had "Flat_Color" already: the model saw it too, and it is there once, where it was.
    assert two["styles"] == [{"tag": "realistic", "by": "style"}]
    assert sum(1 for t in two["final"] if tagcheck.same(t) == "flat color") == 1
    assert two["style_run"]["already"] == ["flat color"] and two["style_run"]["present"] == ["flat color", "realistic"]
    assert one["mass_run"] is None and owntags.todo(project, "new", None, "style") == [] and len(owntags.todo(project, "new")) == 2

    # Your own tags run after it and the two rows stay apart; a style taken off by hand is not put back.
    own = owntags.OwnTagsJob(project, settings, lambda e: None)
    own.start(owntags.todo(project, "new"))
    await own.wait()
    one = row(project, "a (1).png")
    assert [m["tag"] for m in one["mass"]] and all(m["by"] == "model" for m in one["mass"]) and len(one["styles"]) == 2
    image = project.store.image_by_rel("a (1).png")
    project.store.update_image(image["id"], tagcheck=tagcheck.hand_edit(image["tagcheck"], "out", "realistic"))
    again = owntags.OwnTagsJob(project, settings, lambda e: None, which="style")
    again.start(owntags.todo(project, "all", None, "style"))
    await again.wait()
    assert row(project, "a (1).png")["styles"] == [{"tag": "flat color", "by": "style"}]


async def test_taste_test_tries_the_style_list_without_changing_a_review(settings, project):
    await checked(project, settings)
    config = owntags.plan(project, {"kind": "owntags", "list": "style", "own_tags": STYLES, "seeds": [1, 2]}, settings)
    assert config["list"] == "style" and config["arms"][0]["id"] == "style-tags" and [i["tag"] for i in config["items"]] == ["flat color", "realistic", "pixel art"]
    assert "style tags" in owntags.user_text(config["arms"][0], config["items"])
    assert row(project, "a (1).png")["styles"] == []


# -- Tag tools (owner, 14 December): find and replace, collapse again, and style tags in the captions ------------

async def test_find_and_replace_swaps_a_tag_on_the_images_that_have_it(settings, project):
    await checked(project, settings)
    one, two = project.store.image_by_rel("a (1).png"), project.store.image_by_rel("a (2).png")
    record, had = tagcheck.replace_tag(one["tagcheck"], "Apron", tagcheck.typed_tags("maid_apron, frills"))
    assert had and {"maid apron", "frills"} <= set(tagcheck.final_tags(record))
    assert "apron" not in tagcheck.final_tags(record)
    project.store.update_image(one["id"], tagcheck=record)
    seen = row(project, "a (1).png")
    assert sorted(m["tag"] for m in seen["mass"]) == ["frills", "maid apron"] and {"tag": "apron", "by": "you"} in seen["remove"]
    # An image without the tag is left alone, and so is the trigger word.
    assert tagcheck.replace_tag(two["tagcheck"], "apron", ["maid apron"]) == (two["tagcheck"], False)
    assert tagcheck.replace_tag(one["tagcheck"], "1girl", ["2girls"], held=["1girl"])[1] is False
    # No replacement: the tag is only taken out.
    record, had = tagcheck.replace_tag(two["tagcheck"], "horns", [])
    assert had and "horns" not in tagcheck.final_tags(record)


async def test_collapse_again_drops_a_tag_a_new_tag_covers_and_one_click_puts_it_back(settings, project):
    from candycaption import multitag
    (project.folder / "a (2).txt").write_text("1girl, horns, hood, jacket", encoding="utf-8")
    project.scan()
    await checked(project, settings)
    pairs = multitag.collapse_pairs(multitag.COLLAPSE_LIST)
    assert (["hood", "up"], ["hood"]) in pairs and (["hood", "down"], ["hood"]) in pairs
    # The specific tag stays and the general one goes, whichever comes first; a listed pair works even where the
    # specific tag has a place word, while the automatic rule still leaves "holding wand" beside "wand".
    assert multitag.collapse(["hood up", "hood"], pairs) == multitag.collapse(["hood", "hood up"], pairs) == {"hood": "hood up"}
    assert multitag.collapse(["jacket", "jacket on shoulders"], pairs) == {"jacket": "jacket on shoulders"}
    assert multitag.collapse(["wand", "holding wand"], pairs) == {}
    two = project.store.image_by_rel("a (2).png")
    assert multitag.collapse_again(two["tagcheck"], pairs) == (two["tagcheck"], {})          # nothing covers anything yet
    record, _ = tagcheck.mass_add(two["tagcheck"], ["hood up", "black jacket"])
    record, dropped = multitag.collapse_again(record, pairs)
    assert dropped == {"hood": "hood up", "jacket": "black jacket"}
    final = tagcheck.final_tags(record)
    assert "hood" not in final and "jacket" not in final and "hood up" in final and "black jacket" in final
    project.store.update_image(two["id"], tagcheck=record)
    seen = row(project, "a (2).png")
    assert {"tag": "hood", "by": "collapsed"} in seen["remove"] and seen["collapsed"]["hood"] == "hood up"
    # Put back by hand, it stays: a second run does not take it out again.
    record = tagcheck.hand_edit(record, "add", "hood")
    assert "hood" in tagcheck.final_tags(record)
    again, dropped = multitag.collapse_again(record, pairs)
    assert dropped == {} and "hood" in tagcheck.final_tags(again)


def test_the_caption_step_is_told_which_tags_are_style_tags(project):
    from candycaption import checks, factory
    project.store.save_settings({**project.store.settings(), "prefill_id": "character"})
    recipe = factory.run_recipe(project)
    assert "toon (style)" in recipe["style_names"] and len(recipe["style_names"]) == 25
    text = recipes.user_text(recipe, "1girl, Toon_(style), flat color, apron", "", "", "the sheet")
    assert "Style tags for this image: Toon (style), flat color." in text or "Style tags for this image: Toon_(style), flat color." in text
    assert "Style tags" not in recipes.user_text(recipe, "1girl, apron", "", "", "the sheet")           # none on this image
    # A Style recipe leaves the style out of its captions, so it is never told.
    style = recipes.styled(recipes.get_recipe("style-2step"), ["flat color"])
    assert "style_names" not in style and "Style tags" not in recipes.user_text(style, "flat color", "", "", "s")
    # A caption that does not name a style it was given is flagged; brackets do not have to be written.
    flags = checks.check("A digital drawing. A girl stands.", [], "", "", ["toon (style)", "flat color"])
    assert "a style tag is not named (toon (style), flat color)" in str(flags)
    assert checks.check("A toon style drawing with flat-color fills. A girl stands.", [], "", "", ["toon (style)", "flat color"]) == []


def test_the_mass_stage_has_its_own_thinking_switch(settings):
    assert owntags.mass_thinking({"tag_thinking_check": False}) is False                    # follows the audit until it is set
    assert owntags.mass_thinking({"tag_thinking_check": True, "tag_thinking_mass": False}) is False
    assert owntags.mass_thinking({"tag_thinking_check": False, "tag_thinking_mass": True}) is True


async def test_a_run_can_take_only_the_images_the_model_gave_no_answer_on(settings, project):
    from candycaption import factory
    await checked(project, settings)
    one = project.store.image_by_rel("a (1).png")
    assert tagcheck.no_answer(one["tagcheck"]) is False and tagcheck.no_answer({}) is False
    # A lost vote, or an answer that could not be read, puts the image in the "no answer" group.
    lost = {**one["tagcheck"], "check": {**one["tagcheck"]["check"], "votes": [{"error": "used all its thinking room"}, {}]}}
    assert tagcheck.no_answer(lost) is True
    assert tagcheck.no_answer({**one["tagcheck"], "check": {**one["tagcheck"]["check"], "error": "no reply"}}) is True
    # Captions: only the image whose last try failed is taken, not the ones never written.
    assert factory.todo(project, "failed") == []
    project.store.update_image(one["id"], captionrun={"error": "The model used all its thinking room."})
    assert [i["rel"] for i in factory.todo(project, "failed")] == ["a (1).png"]
    assert len(factory.todo(project, "new")) >= 2
