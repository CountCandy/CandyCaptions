"""The new design, piece 2: the tag check (Prompt C), tag notes, the batch review and the Leave-Out Jars."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from candycaption import tagcheck, trials
from candycaption.dataset import Project
from candycaption.tagger import arrange, drop_conflicts, tag_rules
from candycaption.wordlists import DEFAULT_WORDLISTS, leave_out_tags

from conftest import make_image


def open_project(folder):
    project = Project(folder)
    project.scan()
    return project


@pytest.fixture
def tagged(tmp_path):
    folder = tmp_path / "tagged"
    folder.mkdir()
    make_image(folder / "floof (2).png", (200, 60, 60), tags="1girl, fox ears, mock_wrong, apron, mock_unsure")
    make_image(folder / "Yas (11).png", (60, 200, 60), tags="1girl, mermaid, mock_skip")
    make_image(folder / "test.png", (60, 60, 200), tags="1girl, horns")
    make_image(folder / "untagged.png", (90, 90, 90))
    return folder


async def run(project, settings, kind, scope="new", events=None):
    job = tagcheck.TagWorkJob(project, settings, (events.append if events is not None else lambda e: None))
    job.start(kind, job.check_todo(scope) if kind == "check" else job.notes_todo())
    await job.wait()
    return job


def record(project, rel):
    return project.store.image_by_rel(rel).get("tagcheck") or {}


# -- Prompt C and the four lines -------------------------------------------------------

def test_prompt_c_is_the_decided_text():
    assert tagcheck.PROMPT_C.startswith("You check the tags of one image before a caption is written.")
    assert "UNSURE: the tags in KEEP that you are not sure of, comma-separated" in tagcheck.PROMPT_C
    assert "Apply every one of them, change nothing else, and reply with the four lines again." in tagcheck.PROMPT_C
    assert tagcheck.PROMPT_C.endswith('- Write "none" on a line that has nothing.')
    assert "ASK" not in tagcheck.PROMPT_C                    # dropped after run 3


def test_message_and_chat_match_the_design_doc():
    assert tagcheck.user_message(["1girl", "apron"], "A shrine maiden.\n") == "Tags: 1girl, apron\n\nNote from the owner: A shrine maiden."
    assert tagcheck.user_message(["1girl"], "  ") == "Tags: 1girl"
    first = tagcheck.chat("data:image/png;base64,AAAA", ["1girl"], "")
    assert [m["role"] for m in first] == ["system", "user"] and [p["type"] for p in first[1]["content"]] == ["image_url", "text"]
    notes = tagcheck.chat("data:image/png;base64,AAAA", ["1girl"], "", "KEEP: 1girl\nREMOVE: none\nADD: none\nUNSURE: none", "add smile")
    # The image, its tags, the model's first reply, then the tag notes: one image's own chat, nothing else.
    assert [m["role"] for m in notes] == ["system", "user", "assistant", "user"]
    assert notes[2]["content"].startswith("KEEP: 1girl") and notes[3]["content"] == "add smile"


def test_reading_the_four_lines():
    fields, why = tagcheck.parse("**KEEP:** 1girl, fox ears\nREMOVE: apron\n- ADD: none\nUNSURE: fox ears.")
    assert why == "" and fields == {"KEEP": ["1girl", "fox ears"], "REMOVE": ["apron"], "ADD": [], "UNSURE": ["fox ears."]}
    fields, why = tagcheck.parse("KEEP: 1girl\nREMOVE: none")
    assert fields is None and "ADD, UNSURE are missing" in why


def test_settling_keeps_what_the_reply_does_not_clearly_remove():
    original = ["1girl", "apron", "mermaid", "horns", "smile"]
    fields = {"KEEP": ["1girl", "Smile", "apron", "tail"], "REMOVE": ["apron", "mermaid", "legs"], "ADD": ["slit pupils", "1girl", "signature"],
              "UNSURE": ["mermaid"]}
    settled = tagcheck.settle(original, fields, never=["signature", "<drop the general tag when a specific one is there>"])
    assert settled["remove"] == []                          # apron: kept and removed; mermaid: removed but unsure
    assert settled["keep"] == original and settled["unplaced"] == ["horns"]
    assert settled["unsure"] == ["mermaid"]
    assert settled["add"] == ["slit pupils", "tail"]       # "tail" was kept but never listed: shown as added
    notes = " ".join(settled["notes"])
    assert "Kept and removed at once, so kept: apron" in notes and "Removed but also unsure, so kept: mermaid" in notes
    assert "not in the list, so nothing happened: legs" in notes and "never writes" in notes and "signature" in notes
    plain = tagcheck.settle(["1girl", "apron"], {"KEEP": ["1girl"], "REMOVE": ["Apron"], "ADD": [], "UNSURE": []})
    assert plain["keep"] == ["1girl"] and plain["remove"] == ["apron"] and plain["unplaced"] == []


def test_tags_read_from_a_to_z_after_the_trigger_word():
    tags = ["solo", "Kandrevel", "apron", "1girl", "Blue_Eyes", "best quality"]
    assert tagcheck.in_order(tags) == ["1girl", "apron", "best quality", "Blue_Eyes", "Kandrevel", "solo"]
    assert tagcheck.in_order(tags, ["kandrevel", "best quality"]) == ["Kandrevel", "best quality", "1girl", "apron", "Blue_Eyes", "solo"]


async def test_the_review_lists_tags_in_reading_order(settings, tagged):
    project = open_project(tagged)
    project.store.save_settings({**project.store.settings(), "trigger": "senko"})
    (tagged / "floof (2).txt").write_text("senko, mock_wrong, fox ears, 1girl, apron", encoding="utf-8")
    project.scan()
    await run(project, settings, "check")
    row = next(r for r in tagcheck.review_rows(project) if r["rel"] == "floof (2).png")
    assert [k["tag"] for k in row["keep"]] == ["senko", "1girl", "apron", "fox ears"] and row["final"][0] == "senko"
    assert row["tags_now"] == ["senko", "1girl", "apron", "fox ears", "mock_wrong"]
    # What the model was sent stays in the tag file's own order, as in the hand runs.
    assert record(project, "floof (2).png")["original"] == ["senko", "mock_wrong", "fox ears", "1girl", "apron"]


# -- the batch -------------------------------------------------------------------------------

async def test_the_tag_check_runs_on_every_tagged_image_and_writes_no_tag_file(settings, tagged):
    project = open_project(tagged)
    project.store.update_image(project.store.image_by_rel("floof (2).png")["id"], note="A shrine maiden outfit.")
    before = {p.name: p.read_bytes() for p in tagged.iterdir()}
    settings["requests_at_once"] = 2
    events = []
    job = await run(project, settings, "check", events=events)
    assert job.state == "done" and job.done == 3 and job.failed == 0     # the image with no tag file is left alone
    assert {p.name: p.read_bytes() for p in tagged.iterdir()} == before   # nothing the model decides touches a tag file
    floof = record(project, "floof (2).png")
    assert floof["original"] == ["1girl", "fox ears", "mock_wrong", "apron", "mock_unsure"] and floof["hint"] == "A shrine maiden outfit."
    assert floof["check"]["settled"]["remove"] == ["mock_wrong"] and floof["check"]["settled"]["unsure"] == ["mock_unsure"]
    assert tagcheck.final_tags(floof) == ["1girl", "apron", "fox ears", "mock_unsure"]      # A to Z
    sent = floof["check"]["request"]
    assert sent["messages"][0]["content"] == tagcheck.PROMPT_C and sent["temperature"] == 0.3 and sent["stream"] is True
    assert sent["messages"][1]["content"][1]["text"].endswith("Note from the owner: A shrine maiden outfit.")
    assert sent["chat_template_kwargs"] == {"enable_thinking": True} and floof["check"]["thought"] is True
    assert sent["top_k"] == 40 and sent["max_tokens"] == 1000 + 8192        # Candy Shop's model settings, with thinking room
    assert "data:image" not in str(sent)
    # A tag the model did not place is kept, and shown.
    yas = tagcheck.view(project.store.image_by_rel("Yas (11).png"), ["1girl", "mermaid", "mock_skip"])
    assert yas["unplaced"] == ["mock_skip"] and "mock_skip" in yas["final"]
    assert any(e["type"] == "tags_progress" and len(e["in_flight"]) == 2 for e in events)


async def test_thinking_follows_the_switches_for_the_check_and_the_notes(settings, tagged):
    project = open_project(tagged)
    settings.update(tag_thinking_check=False, tag_thinking_notes=True)
    await run(project, settings, "check")
    check = record(project, "test.png")["check"]
    assert check["request"]["chat_template_kwargs"] == {"enable_thinking": False} and check["thinking"] is False and not check["thought"]
    image = project.store.image_by_rel("test.png")
    project.store.update_image(image["id"], tagcheck={**image["tagcheck"], "notes": "add red hair bow"})
    await run(project, settings, "notes")
    notes = record(project, "test.png")["notes_round"]
    assert notes["request"]["chat_template_kwargs"] == {"enable_thinking": True} and notes["thought"] is True


async def test_tag_notes_go_only_to_their_own_image_and_redo_when_changed(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    floof = project.store.image_by_rel("floof (2).png")
    project.store.update_image(floof["id"], tagcheck={**floof["tagcheck"], "notes": "remove apron. add slit pupils"})
    job = await run(project, settings, "notes")
    assert job.done == 1                                          # only the image with tag notes
    rec = record(project, "floof (2).png")
    sent = rec["notes_round"]["request"]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[2]["content"] == rec["check"]["reply"] and sent[3]["content"] == "remove apron. add slit pupils"
    assert tagcheck.final_tags(rec) == ["1girl", "fox ears", "mock_unsure", "slit pupils"]
    shown = tagcheck.view(project.store.image_by_rel("floof (2).png"), rec["original"])
    assert shown["changed_by_notes"] == {"added": ["slit pupils"], "removed": ["apron"]}
    assert {r["tag"]: r["by"] for r in shown["remove"]} == {"mock_wrong": "check", "apron": "notes"}
    assert shown["add"] == [{"tag": "slit pupils", "by": "notes"}] and shown["notes_state"] == "sent"
    assert record(project, "test.png").get("notes_round") is None
    # Changing the notes redoes the correction from the first reply, with the new notes in full.
    project.store.update_image(floof["id"], tagcheck={**rec, "notes": "remove apron"})
    assert tagcheck.notes_state(record(project, "floof (2).png")) == "changed"
    await run(project, settings, "notes")
    again = record(project, "floof (2).png")
    assert len(again["notes_round"]["request"]["messages"]) == 4
    assert tagcheck.final_tags(again) == ["1girl", "fox ears", "mock_unsure"]
    with pytest.raises(tagcheck.TagWorkError, match="No image has new tag notes"):
        job = tagcheck.TagWorkJob(project, settings, lambda e: None)
        job.start("notes", job.notes_todo())


async def test_hand_edits_come_last_and_can_be_undone(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    rec = record(project, "floof (2).png")
    rec = tagcheck.hand_edit(rec, "out", "apron")                 # a wrong tag the model kept
    rec = tagcheck.hand_edit(rec, "back", "mock_wrong")           # a true tag the model removed
    rec = tagcheck.hand_edit(rec, "add", "hair_flower")
    assert tagcheck.final_tags(rec) == ["1girl", "fox ears", "hair_flower", "mock_unsure", "mock_wrong"]
    shown = tagcheck.view({**project.store.image_by_rel("floof (2).png"), "tagcheck": rec}, rec["original"])
    assert {"tag": "apron", "by": "you"} in shown["remove"] and {"tag": "hair_flower", "by": "you"} in shown["add"]
    assert {"tag": "mock_wrong", "how": "back"} in shown["keep"]
    for action, tag in (("back", "apron"), ("out", "mock_wrong"), ("out", "hair flower")):
        rec = tagcheck.hand_edit(rec, action, tag)
    assert tagcheck.final_tags(rec) == tagcheck.in_order(tagcheck.model_tags(rec)) and not any(rec["hand"].values())
    with pytest.raises(tagcheck.TagWorkError):
        tagcheck.hand_edit(rec, "add", " , ")


async def test_a_reply_that_is_not_four_lines_keeps_every_tag_and_marks_the_image(settings, tagged):
    make_image(tagged / "odd.png", (10, 10, 10), tags="1girl, mock_lines")
    project = open_project(tagged)
    job = await run(project, settings, "check")
    assert job.failed == 1 and "need" in job.message
    rec = record(project, "odd.png")
    assert "not the four lines" in rec["check"]["error"] and tagcheck.final_tags(rec) == ["1girl", "mock_lines"]
    assert tagcheck.view(project.store.image_by_rel("odd.png"), rec["original"])["failed"]


async def test_a_changed_hint_or_tag_file_marks_the_check_out_of_date(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    image = project.store.image_by_rel("test.png")
    project.store.update_image(image["id"], note="Only her horns show.")
    (tagged / "Yas (11).txt").write_text("1girl, mermaid, underwater", encoding="utf-8")
    assert tagcheck.out_of_date(record(project, "test.png"), ["1girl", "horns"], "Only her horns show.") == "the hint changed"
    job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    assert sorted(i["rel"] for i in job.check_todo("new")) == ["Yas (11).png", "test.png"]   # nothing is redone silently
    assert len(job.check_todo("all")) == 3


async def test_checking_again_keeps_the_notes_and_clears_the_rest(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    rec = record(project, "test.png")
    project.store.update_image(project.store.image_by_rel("test.png")["id"], tagcheck=tagcheck.hand_edit({**rec, "notes": "add red hair bow"}, "out", "horns"))
    await run(project, settings, "notes")
    await run(project, settings, "check", scope="all")
    again = record(project, "test.png")
    assert again["notes"] == "add red hair bow" and again["notes_round"] is None and not any(again["hand"].values())
    assert tagcheck.notes_state(again) == "unsent"                 # ready to send to the new check as it is


async def test_saving_writes_the_reviewed_tags_into_the_tag_files(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    floof = project.store.image_by_rel("floof (2).png")
    project.store.update_image(floof["id"], tagcheck=tagcheck.hand_edit({**floof["tagcheck"], "notes": "add slit pupils"}, "out", "apron"))
    await run(project, settings, "notes")
    test = project.store.image_by_rel("test.png")
    project.store.update_image(test["id"], note="Only her horns show.")          # out of date: left alone
    result = tagcheck.save_tags(project)
    assert result == {"saved": 1, "unchanged": 1, "out_of_date": ["test.png"]}     # Yas: the file already holds the list
    assert (tagged / "floof (2).txt").read_text(encoding="utf-8").strip() == "1girl, fox ears, mock_unsure, slit pupils"
    assert (tagged / "Yas (11).txt").read_text(encoding="utf-8").strip() == "1girl, mermaid, mock_skip"
    assert (tagged / "test.txt").read_text(encoding="utf-8").strip() == "1girl, horns"
    history = project.store.history(floof["id"])
    assert history[0]["kind"] == "tags" and history[0]["old"].startswith("1girl, fox ears, mock_wrong, apron")
    # The saved file is the review, so the check is not out of date and the image reads as saved.
    row = next(r for r in tagcheck.review_rows(project) if r["rel"] == "floof (2).png")
    assert row["stale"] == "" and row["in_file"] and row["saved_at"]
    assert tagcheck.save_tags(project)["unchanged"] == 2
    # A hand edit after saving: the list differs from the file again, until it is saved.
    rec = tagcheck.hand_edit(record(project, "floof (2).png"), "add", "wind lift")
    project.store.update_image(floof["id"], tagcheck=rec)
    assert not next(r for r in tagcheck.review_rows(project) if r["rel"] == "floof (2).png")["in_file"]
    assert tagcheck.save_tags(project, [floof["id"]])["saved"] == 1
    assert "wind lift" in (tagged / "floof (2).txt").read_text(encoding="utf-8")


async def test_the_trigger_word_is_never_sent_and_always_kept(settings, tagged):
    project = open_project(tagged)
    # "mock_wrong" is a tag the fake model always removes, so as a trigger word it shows whether the model saw it.
    project.store.save_settings({**project.store.settings(), "trigger": "mock_wrong"})
    await run(project, settings, "check")
    floof = record(project, "floof (2).png")
    sent = floof["check"]["request"]["messages"][1]["content"][1]["text"]
    assert sent == "Tags: 1girl, fox ears, apron, mock_unsure" and floof["held"] == ["mock_wrong"]
    assert floof["check"]["settled"]["remove"] == [] and floof["check"]["settled"]["unplaced"] == []
    held = tagcheck.held_tags(project)
    assert tagcheck.final_tags(floof, tagcheck.first_tags(project), held) == ["mock_wrong", "1girl", "apron", "fox ears", "mock_unsure"]
    row = next(r for r in tagcheck.review_rows(project) if r["rel"] == "floof (2).png")
    assert row["held"] == ["mock_wrong"] and {"tag": "mock_wrong", "how": "held"} in row["keep"] and row["remove"] == []
    # You can still take it out by hand, and put it back.
    out = tagcheck.hand_edit(floof, "out", "mock_wrong", held)
    assert "mock_wrong" not in tagcheck.final_tags(out, (), held)
    assert "mock_wrong" in tagcheck.final_tags(tagcheck.hand_edit(out, "back", "mock_wrong", held), (), held)
    # Tag notes continue the same chat: the trigger is held back there too.
    project.store.update_image(project.store.image_by_rel("floof (2).png")["id"], tagcheck={**floof, "notes": "add slit pupils"})
    await run(project, settings, "notes")
    notes = record(project, "floof (2).png")["notes_round"]["request"]["messages"]
    assert "mock_wrong" not in str(notes)
    # The caption step is not sent it either.
    image = project.store.image_by_rel("floof (2).png")
    assert "mock_wrong" not in trials.image_tags(project, image, "files")[0]
    assert "mock_wrong" not in trials.image_tags(project, image, "reviewed")[0]


async def test_a_trigger_checked_before_it_was_held_back_is_still_kept(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")                     # no trigger yet: mock_wrong is sent and removed
    project.store.save_settings({**project.store.settings(), "trigger": "mock_wrong"})
    floof = record(project, "floof (2).png")
    assert "mock_wrong" in tagcheck.final_tags(floof, (), tagcheck.held_tags(project))


def test_the_trigger_word_is_never_listed_as_not_placed():
    # Checked before the trigger was held back (or before it was changed), the trigger was sent and the model left
    # it out of all four fields. It is the trigger word now, so it is shown as held, not as "not placed".
    original = ["kandy", "1girl", "horns"]
    check = {"reply": "", "error": "", "fields": {}, "settled": tagcheck.settle(original, {"KEEP": ["1girl"], "REMOVE": [], "ADD": [], "UNSURE": []})}
    assert check["settled"]["unplaced"] == ["kandy", "horns"]
    image = {"id": 1, "rel": "a.png", "note": "", "tagcheck": {"original": original, "held": [], "check": check}}
    row = tagcheck.view(image, original, (), ["kandy"])
    assert row["unplaced"] == ["horns"]
    assert {"tag": "kandy", "how": "held"} in row["keep"] and {"tag": "horns", "how": "unplaced"} in row["keep"]


async def test_changing_the_trigger_word_changes_the_files_and_keeps_the_reviews(settings, tagged):
    project = open_project(tagged)
    project.store.save_settings({**project.store.settings(), "trigger": "kandy"})
    (tagged / "test.txt").write_text("kandy, 1girl, horns", encoding="utf-8")
    await run(project, settings, "check")
    result = tagcheck.change_trigger(project, "Kountkandy", files=True)
    assert result == {"changed": 1, "locked": False} and project.store.settings()["trigger"] == "Kountkandy"
    assert (tagged / "test.txt").read_text(encoding="utf-8").strip() == "Kountkandy, 1girl, horns"
    assert (tagged / "floof (2).txt").read_text(encoding="utf-8").startswith("1girl")   # it had no trigger: left alone
    row = next(r for r in tagcheck.review_rows(project) if r["rel"] == "test.png")
    assert row["stale"] == "" and row["final"][0] == "Kountkandy" and "kandy" not in row["final"]
    # Only the word: the files stay as they are.
    assert tagcheck.change_trigger(project, "other", files=False)["changed"] == 0
    assert (tagged / "test.txt").read_text(encoding="utf-8").startswith("Kountkandy")
    # A first trigger word goes in front of every tag file, and of every review.
    project.store.save_settings({**project.store.settings(), "trigger": ""})
    (tagged / "test.txt").write_text("1girl, horns", encoding="utf-8")
    await run(project, settings, "check", scope="all")
    assert tagcheck.change_trigger(project, "kandy", files=True)["changed"] == 3
    assert (tagged / "Yas (11).txt").read_text(encoding="utf-8").startswith("kandy, 1girl")
    assert all(not r["stale"] for r in tagcheck.review_rows(project) if r["checked"])
    project.store.save_settings({**project.store.settings(), "trigger": "Kountkandy", "tags_locked": True})
    assert tagcheck.change_trigger(project, "third", files=True) == {"changed": 0, "locked": True}


async def test_the_chosen_tag_recipe_is_sent_and_kept_with_the_check(settings, tagged):
    from candycaption import recipes

    project = open_project(tagged)
    mine = recipes.duplicate_recipe("prompt-c", "C with a request")
    recipes.save_recipe(mine["id"], {"request": "Check these tags.", "tags_line": "Tag list: {tags}"})
    project.store.save_settings({**project.store.settings(), "tag_recipe": mine["id"]})
    await run(project, settings, "check")
    floof = record(project, "floof (2).png")
    assert floof["recipe"]["id"] == mine["id"]
    text = floof["check"]["request"]["messages"][1]["content"][1]["text"]
    assert text.startswith("Check these tags.\n\nTag list: 1girl")
    # Changing the recipe later does not change the chat the tag notes continue.
    recipes.save_recipe(mine["id"], {"tags_line": "Other: {tags}"})
    project.store.update_image(project.store.image_by_rel("floof (2).png")["id"], tagcheck={**floof, "notes": "add slit pupils"})
    await run(project, settings, "notes")
    assert "Tag list: 1girl" in str(record(project, "floof (2).png")["notes_round"]["request"]["messages"][1])
    assert "## Prompt: C with a request" in tagcheck.export_markdown(project, settings)


async def test_cancel_finishes_the_tag_checks_in_flight(settings, tagged, monkeypatch):
    project = open_project(tagged)
    started = []

    async def slow(client, model, messages, thinking, **kwargs):
        started.append(1)
        await asyncio.sleep(0.1)
        return {"at": 0, "model": model, "thinking": thinking, "thought": False, "seconds": 0.1, "error": "",
                "reply": "KEEP: 1girl\nREMOVE: none\nADD: none\nUNSURE: none", "reasoning": "", "request": {}}

    monkeypatch.setattr(tagcheck, "ask", slow)
    settings["requests_at_once"] = 2
    job = tagcheck.TagWorkJob(project, settings, lambda e: None)
    job.start("check", job.check_todo("all"))
    while not job.in_flight:
        await asyncio.sleep(0.005)
    job.stop()
    await job.wait()
    assert len(started) == 2 and job.state == "stopped" and job.done == 2


async def test_a_test_can_caption_from_the_reviewed_tags(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    rec = tagcheck.hand_edit(record(project, "floof (2).png"), "out", "apron")
    project.store.update_image(project.store.image_by_rel("floof (2).png")["id"], tagcheck=rec)
    job = trials.TrialJob(project, settings, lambda e: None)
    trial_id = job.start("reviewed", trials.plan(project, {"arms": ["writing-v2"], "seeds": [1], "tags": "reviewed"}))
    await job.wait()
    results = {r["rel"]: r for r in project.store.trial(trial_id)["results"]}
    assert results["floof (2).png"]["tags"] == "1girl, fox ears, mock_unsure" and results["floof (2).png"]["tags_from"] == "reviewed"
    assert results["untagged.png"]["tags_from"] == "tag file (not reviewed)"
    assert "- Tags from: the review in Label Maker (Tags)" in trials.export_markdown(project.store.trial(trial_id))
    with pytest.raises(trials.TrialError, match="tag files or from the review"):
        trials.plan(project, {"arms": ["writing-v2"], "tags": "somewhere"})


async def test_the_review_export_holds_every_reply_and_the_final_tags(settings, tagged):
    project = open_project(tagged)
    await run(project, settings, "check")
    floof = project.store.image_by_rel("floof (2).png")
    project.store.update_image(floof["id"], tagcheck={**floof["tagcheck"], "notes": "remove apron"})
    await run(project, settings, "notes")
    data = tagcheck.export_json(project, settings)
    assert [i["rel"] for i in data["images"]] == ["floof (2).png", "test.png", "Yas (11).png"]
    first = data["images"][0]
    assert first["tag_notes"] == "remove apron" and first["what_the_tag_notes_changed"] == {"added": [], "removed": ["apron"]}
    assert first["tag_check"]["thinking_asked"] is True and first["final_tags"] == ["1girl", "fox ears", "mock_unsure"]
    page = tagcheck.export_markdown(project, settings)
    assert "## floof (2).png" in page and "Tag notes: remove apron" in page and "- Final tags: 1girl, fox ears, mock_unsure" in page


# -- the Leave-Out Jars and the conflict rules, from safer-captions -------------------------------------

def test_leave_out_jars_keep_their_tags_out_and_style_starts_unticked():
    ds = {"prefill_id": "style", "leave_out": {}}
    patterns = leave_out_tags(DEFAULT_WORDLISTS, ds)
    assert "signature" in patterns and "character name" in patterns and "animification" in patterns
    assert "monochrome" not in patterns and "hatching (texture)" not in patterns    # "Style and medium" is off unless ticked
    ticked = leave_out_tags(DEFAULT_WORDLISTS, {"leave_out": {"style": True, "marks": False}})
    assert "hatching (texture)" in ticked and "signature" not in ticked
    first, never = tag_rules({"trigger": "", "tags_never": "", "leave_out": {}})
    assert arrange(["1girl", "signature", "character name", "smile"], first, never) == ["1girl", "smile"]


def test_conflicting_sizes_and_lengths_keep_the_surer_tag():
    assert drop_conflicts(["short hair", "long hair", "smile"], set(), {"short hair": 0.4, "long hair": 0.8}) == ["long hair", "smile"]
    assert drop_conflicts(["2girls", "short hair", "long hair"], set()) == ["2girls", "short hair", "long hair"]
    assert drop_conflicts(["short sleeves", "long sleeves"], set()) == ["short sleeves", "long sleeves"]


# -- through the app ---------------------------------------------------------------------------------------

def test_label_maker_routes(settings, tagged):
    from candycaption import server
    from candycaption.config import save_settings

    save_settings(settings)
    server.state.project = None
    server.state.tag_work = None
    with TestClient(server.app) as app:
        assert app.post("/api/dataset/open", json={"path": str(tagged)}).status_code == 200
        page = app.get("/api/tags").json()
        assert page["counts"] == {"images": 4, "tagged": 3, "replaced": 0, "checked": 0, "to_check": 3, "notes_waiting": 0, "need_look": 0, "stale": 0,
                                  "to_save": 0}
        assert page["thinking"] == {"check": True, "notes": True, "mass": True} and [j["id"] for j in page["jars"]][:3] == ["marks", "ratings", "labels"]
        assert app.put("/api/tags/settings", json={"check": False}).json()["thinking"] == {"check": False, "notes": True, "mass": False}
        assert app.post("/api/tags/adjust").status_code == 409
        app.post("/api/tags/check", json={})
        for _ in range(400):
            page = app.get("/api/tags").json()
            if page["job"]["state"] != "running":
                break
            import time
            time.sleep(0.02)
        assert page["job"]["state"] == "done" and page["counts"]["checked"] == 3 and page["counts"]["need_look"] == 1  # Yas: one not placed
        floof = next(i for i in page["images"] if i["rel"] == "floof (2).png")
        shown = app.put(f"/api/tags/{floof['id']}/notes", json={"text": "remove apron\r\n"}).json()
        assert shown["notes"] == "remove apron" and shown["notes_state"] == "unsent"
        assert app.get("/api/tags").json()["counts"]["notes_waiting"] == 1
        shown = app.post(f"/api/tags/{floof['id']}/hand", json={"action": "add", "tag": "hair flower"}).json()
        assert "hair flower" in shown["final"]
        request = app.get(f"/api/tags/{floof['id']}/request").json()
        assert request["body"]["messages"][0]["content"] == tagcheck.PROMPT_C and request["thinking"] is False
        assert app.get(f"/api/tags/{floof['id']}/request?which=notes").status_code == 404
        untagged = next(i for i in page["images"] if i["rel"] == "untagged.png")
        assert app.post(f"/api/tags/{untagged['id']}/hand", json={"action": "add", "tag": "x"}).status_code == 409
        assert page["counts"]["to_save"] == 1               # only floof's list differs from its file
        saved = app.post("/api/tags/save", json={"ids": [floof["id"]]}).json()
        assert saved["saved"] == 1 and saved["counts"]["to_save"] == 0
        assert "hair flower" in (tagged / "floof (2).txt").read_text(encoding="utf-8")
        status = app.get("/api/tags/status").json()
        assert status["job"]["state"] == "done" and status["tag_job"]["state"] == "idle"
        assert app.get("/api/trials/status").json()["state"] in ("idle", "done")
        exported = app.get("/api/tags/export")
        assert exported.headers["content-disposition"].startswith('attachment; filename="tag review') and "## floof (2).png" in exported.text
        assert app.get("/api/tags/export?format=json").json()["images"][0]["rel"] == "floof (2).png"
        page = app.get("/api/tags").json()
        assert page["recipe"] == "prompt-c" and [r["id"] for r in page["recipes"]] == ["prompt-c"]
        changed = app.put("/api/tags/trigger", json={"trigger": "kandy", "files": False}).json()
        assert changed["changed"] == 0 and changed["lists"]["trigger"] == "kandy"
    server.state.project = None
    server.state.tag_work = None


def test_a_leave_out_jar_can_be_added_to_and_put_back(settings, tagged):
    from candycaption import server
    from candycaption.config import save_settings
    from candycaption.wordlists import DEFAULT_WORDLISTS, load_wordlists

    save_settings(settings)
    server.state.project = None
    with TestClient(server.app) as app:
        jars = app.get("/api/wordlists/jars").json()["jars"]
        marks = next(j for j in jars if j["id"] == "marks")
        assert marks["builtin"] and not marks["changed"] and marks["starts"] == "every dataset"
        assert next(j for j in jars if j["id"] == "style")["group_tags"]          # it takes in the style tag group
        saved = app.put("/api/wordlists/jars/marks", json={"tags": "watermark,\n patreon  logo ,\nwatermark", "phrases": "watermark\nsigned"}).json()
        marks = next(j for j in saved["jars"] if j["id"] == "marks")
        assert marks["tags"] == ["watermark", "patreon logo"] and marks["phrases"] == ["watermark", "signed"] and marks["changed"]
        assert "patreon logo" in next(j for j in load_wordlists()["leave_out"] if j["id"] == "marks")["tags"]
        # The Label Maker's never list takes the new tag in at once.
        app.post("/api/dataset/open", json={"path": str(tagged)})
        assert "patreon logo" in tag_rules(server.project().store.settings())[1]
        back = app.put("/api/wordlists/jars/marks", json={"reset": True}).json()
        assert next(j for j in back["jars"] if j["id"] == "marks")["tags"] == DEFAULT_WORDLISTS["leave_out"][0]["tags"]
        assert app.put("/api/wordlists/jars/nope", json={"tags": "x"}).status_code == 404
    server.state.project = None
