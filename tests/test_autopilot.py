"""The Conveyor Belt: stages an image goes through by itself. Each test switches on only what it is about."""

import json

import httpx
import pytest
from PIL import Image

from candycaption import server
from candycaption.autopilot import doubts, is_clean, sentences, without
from candycaption.config import save_settings

from conftest import make_image


@pytest.fixture
async def api(settings, tmp_path):
    folder = tmp_path / "belt"
    folder.mkdir()
    # Four different pictures: the mock model tells images apart by their pixels.
    make_image(folder / "plain.png", color=(200, 60, 60), tags="1girl, solo")
    make_image(folder / "clash.png", color=(60, 200, 60), tags="1girl, blue hair, mock_contradict")   # the tagger disagrees about a color
    make_image(folder / "doubt.png", color=(60, 60, 200), tags="1girl, mock_doubt")               # the Taste Tester will not confirm the clothing
    make_image(folder / "stubborn.png", color=(200, 200, 60), tags="1girl, mock_doubt, mock_stubborn")   # ...and the model will not change it
    save_settings(settings)
    server.state.project = server.state.runner = server.state.style_job = server.state.tag_job = server.state.auto_run = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://app") as client:
        assert (await client.post("/api/dataset/open", json={"path": str(folder)})).status_code == 200
        client.folder = folder
        yield client
    if server.state.project:
        server.state.project.store.close()


async def run(api, **auto):
    await api.put("/api/dataset/settings", json={"auto": auto, "overwrite": True})
    (await api.post("/api/run/start", json={})).raise_for_status()
    await server.state.runner.wait()
    return {i["rel"]: i for i in server.state.project.store.images()}


def test_helpers():
    text = 'She says "Stop. Now!" to the dog. It sits. The sign reads "Open 9 a.m. to 5".'
    assert sentences(text) == ['She says "Stop. Now!" to the dog.', "It sits.", 'The sign reads "Open 9 a.m. to 5".']
    assert without(text, ["It sits."]) == 'She says "Stop. Now!" to the dog. The sign reads "Open 9 a.m. to 5".'
    signals = {"tags": {"items": [{"field": "appearance", "message": "Appearance: says white hair, but the tagger says blue_hair", "score": 1.0}]},
               "checks": {"items": [{"field": "clothing", "message": "Clothing: the verifier would not confirm it (20% yes)", "score": 0.8}]},
               "uncertain": {"items": [{"field": "clothing", "field_name": "Clothing", "word": "red", "alternatives": [{"word": "orange"}], "score": 0.3}]}}
    found = doubts(signals)
    assert [d["field"] for d in found] == ["appearance", "clothing", "clothing"] and "nearly wrote orange" in found[2]["message"]
    clean = {"uncertain": {"items": []}, "tags": {"items": []}, "template": {"items": []},
             "checks": {"available": True, "items": [], "values": {"a": 0.95, "b": 0.9}}}
    assert is_clean(clean, 0.8) and not is_clean(clean, 0.93)
    assert not is_clean(dict(clean, checks={"available": False, "items": [], "values": {}}), 0.8)      # nobody confirmed it
    assert not is_clean(dict(clean, auto={"removed": ["A sentence."]}), 0.8)


async def test_doubts_are_settled_and_clean_captions_are_approved(api, mock_url):
    requests = mock_url[1].state.mock["requests"]
    images = await run(api, repair=True, judge=True)
    plain, clash, doubt, stubborn = images["plain.png"], images["clash.png"], images["doubt.png"], images["stubborn.png"]

    # Nothing in doubt and every field confirmed: approved without a person, and marked as the autopilot's.
    assert plain["reviewed"] == 2 and plain["signals"]["auto"] == {"approved": True}
    # A color the tagger disagreed with: looked at again, corrected, re-confirmed, approved.
    assert clash["signals"]["auto"]["repaired"] and clash["signals"]["tags"]["items"] == [] and clash["reviewed"] == 2
    assert "blue hair" in clash["fields"]["appearance"] and "blue hair" in clash["caption"].lower()
    assert any("but the tagger says" in d for d in clash["signals"]["auto"]["doubts"])
    # A field the Taste Tester would not confirm: rewritten, then confirmed.
    assert doubt["fields"]["clothing"] == "a plain coat" and doubt["reviewed"] == 2 and doubt["signals"]["checks"]["items"] == []
    # The model stands by its field and the Taste Tester still says no: left for a person, flag intact.
    assert stubborn["reviewed"] == 0 and stubborn["signals"]["checks"]["items"] and stubborn["signals"]["auto"]["approved"] is False
    assert stubborn["signals"]["auto"]["rounds"] == 1 and "repaired" not in stubborn["signals"]["auto"]

    # The repair is one request with one image and no earlier turns, like every request but review chat.
    repairs = [r["body"] for r in requests if "Settle these doubts" in json.dumps(r["body"])]
    assert repairs and all([m["role"] for m in b["messages"]] == ["system", "user"] for b in repairs)
    assert all(sum(1 for part in b["messages"][1]["content"] if part["type"] == "image_url") == 1 for b in repairs)
    # The old caption is kept in history, and the file on disk is the settled one.
    history = server.state.project.store.history(clash["id"])
    assert any("settled by the autopilot" in str(h) for h in history)
    assert "blue hair" in (api.folder / "clash_nl.txt").read_text(encoding="utf-8").lower()

    # The normal queue holds only what needs a person; the approved ones have their own filter.
    queue = (await api.get("/api/review")).json()
    assert [r["rel"] for r in queue["rows"]] == ["stubborn.png"]
    auto = (await api.get("/api/review", params={"q": "reviewed:auto"})).json()
    assert sorted(r["rel"] for r in auto["rows"]) == ["clash.png", "doubt.png", "plain.png"]
    report = (await api.get("/api/dataset")).json()["report"]
    assert report == {"images": 4, "captioned": 4, "auto_approved": 3, "approved_by_you": 0, "need_you": 1,
                      "repaired": 2, "claims_removed": 0, "sentences_removed": 0, "failed": 0}
    # A person's verdict always wins: putting one back in the queue takes the autopilot's approval away.
    await api.post(f"/api/review/{plain['id']}/approve", json={"reviewed": False})
    assert server.state.project.store.image(plain["id"])["reviewed"] == 0


async def test_judging_alone_approves_but_changes_nothing(api):
    images = await run(api, judge=True)
    assert images["plain.png"]["reviewed"] == 2
    assert images["clash.png"]["reviewed"] == 0 and images["clash.png"]["signals"]["tags"]["items"]
    assert "auto" not in images["doubt.png"]["signals"] or images["doubt.png"]["signals"]["auto"] == {"approved": False}
    # A higher bar than the Taste Tester's confidence approves nothing.
    images = await run(api, judge=True, approve_bar=0.99)
    assert all(i["reviewed"] == 0 for i in images.values())


async def test_each_claim_is_checked_before_the_caption_is_written(api, mock_url):
    make_image(api.folder / "ghost.png", color=(120, 30, 160), tags="1girl, mock_ghost")       # the notes claim a cat that is not there
    make_image(api.folder / "blind.png", color=(30, 160, 120), tags="1girl, mock_blind")       # the Taste Tester confirms nothing
    await api.post("/api/dataset/rescan")
    await api.put("/api/dataset/settings", json={"caption_opening": "KountKandy, painterly"})
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    images = await run(api, verify=True, judge=True)
    ghost, plain, blind = images["ghost.png"], images["plain.png"], images["blind.png"]

    # The claim nobody could confirm is gone from the notes and never reached the caption or the file.
    assert ghost["signals"]["auto"]["pruned"] == ["Appearance: a ghost cat on one shoulder"]
    assert "ghost" not in ghost["fields"]["appearance"] and "hair" in ghost["fields"]["appearance"]
    text = (api.folder / "ghost_nl.txt").read_text(encoding="utf-8")
    assert "ghost" not in text.lower() and text.startswith("KountKandy, painterly. ")
    # Because it was taken out before writing, the stored notes and the caption agree: recomposing cannot bring it back.
    assert not any("overwritten" in str(h) and "ghost" in str(h) for h in server.state.project.store.history(ghost["id"]))
    # What is left was confirmed, so the caption is approved; losing an unconfirmed claim does not hold it back.
    assert ghost["reviewed"] == 2 and plain["reviewed"] == 2 and "pruned" not in plain["signals"]["auto"]
    assert ghost["signals"]["checks"]["available"] and min(ghost["signals"]["checks"]["values"].values()) >= 0.8

    # One request per claim, each with one image, the image first, and no earlier turns.
    asked = [r["body"] for r in requests if "Does the image clearly show this?" in json.dumps(r["body"])]
    assert asked and all([m["role"] for m in b["messages"]] == ["system", "user"] for b in asked)
    assert all([part["type"] for part in b["messages"][1]["content"]] == ["image_url", "text"] for b in asked)
    assert all(b["max_tokens"] == 4 and b["temperature"] == 0.0 for b in asked)
    # The whole-field check is not run on top: the claims already are the second opinion.
    assert not any("Is this claim an accurate description" in json.dumps(r["body"]) for r in requests)

    # More than half refused is a misreading, not notes that bad: nothing is taken out and a person looks.
    assert "pruned" not in blind["signals"]["auto"] and "more than half" in blind["signals"]["auto"]["error"]
    assert blind["reviewed"] == 0 and "hair" in blind["caption"]
    report = (await api.get("/api/dataset")).json()["report"]
    assert report["claims_removed"] >= 1 and report["sentences_removed"] == 0
    detail = (await api.get(f"/api/review/{ghost['id']}")).json()
    assert detail["auto"]["pruned"] == ghost["signals"]["auto"]["pruned"] and detail["auto_approved"] is True


def test_notes_are_split_into_single_claims():
    from candycaption.autopilot import claims, join_claims, tagger_doubts

    assert claims("long red hair; blue eyes; a scar across one cheek.") == ["long red hair", "blue eyes", "a scar across one cheek"]
    assert claims("She has long hair. She wears a hat.") == ["She has long hair", "She wears a hat"]
    assert claims("long red hair, blue eyes, and pale skin") == ["long red hair", "blue eyes", "pale skin"]     # one comma list
    assert claims("a red scarf, worn loose") == ["a red scarf, worn loose"]                                    # not a list
    assert claims('a sign reading "Open; 9 a.m. to 5, daily"; a lamp') == ['a sign reading "Open; 9 a.m. to 5, daily"', "a lamp"]
    assert claims("none") == [] and claims("None.") == [] and claims("") == []
    assert join_claims(["a", "b"]) == "a; b" and join_claims([]) == "none"

    # The tagger as a second witness: a thing it knows and gave no weight to here makes a claim doubtful.
    known = {"umbrella", "fox ears", "hair ornament", "nose piercing", "smile", "hat"}
    doubted = tagger_doubts(known, {"fox ears": 0.97, "smile": 0.2}, ["1girl", "hair ornament"])
    assert doubted("holding a white umbrella") and doubted("two umbrellas") and doubted("a small nose piercing")
    assert not doubted("pointed fox ears") and not doubted("a slight smile") and not doubted("a red hair ornament")
    assert not doubted("a wooden sword")                       # the tagger has no word for it, so it has nothing to say
    assert tagger_doubts(None, {"smile": 0.9}, []) is None and tagger_doubts(known, {}, []) is None

    # Several pieces of visible text are separate claims, so one misread word does not cost the rest.
    assert claims('"IT FUCKEN" "WEMDY"') == ['"IT FUCKEN"', '"WEMDY"'] and claims('"SAT" and "SUN"') == ['"SAT"', '"SUN"']
    assert claims('a sign reading "OPEN" above a door marked "EXIT"') == ['a sign reading "OPEN" above a door marked "EXIT"']

    from candycaption.autopilot import tag_backing, vague
    # A claim that names no thing is the Captioner not knowing what it sees.
    assert vague("a large white object with red markings") and vague("an orange cat-like creature") and vague("holding something")
    assert not vague("a white umbrella") and not vague('a sign reading "LOST ITEMS"')
    # A claim that says what a tag the tagger was sure of says has two witnesses, and stays.
    backed = tag_backing(["1girl", "green eyes", "hair over one eye", "holding", "blue hair", "open mouth"],
                         {"green eyes": 0.97, "hair over one eye": 0.9, "holding": 0.99, "blue hair": 0.4}, {"open mouth"})
    assert backed("green eyes") and backed("long hair covering one eye") and backed("a small open mouth")     # typed by hand counts as sure
    assert not backed("blue hair")                         # the tagger was not sure of it
    assert not backed("holding a thin object")             # one word is too loose to stand behind a claim
    assert not backed("red eyes") and tag_backing(["1girl", "solo"], {"solo": 0.99}, set()) is None

    from candycaption.autopilot import core
    assert core("a necklace with an orange pendant and two beads") == "a necklace"
    assert core("dark teal hair, cut short") == "dark teal hair" and core("red eyes and pointed ears") == "red eyes"
    assert core("long red hair") == "" and core("hat, worn low") == ""               # nothing shorter worth asking about
    assert core('a sign reading "salt and pepper"') == ""                            # visible text is never cut


async def test_a_claim_the_tagger_did_not_see_needs_a_surer_yes(settings):
    from candycaption.autopilot import prune_fields
    from candycaption.client import ModelClient

    client = ModelClient(settings)
    snapshot = {"sampling": {}, "verifier_model": "mock-verifier"}
    items = [{"key": "action", "name": "Action and pose", "holds": "what they are doing"}]
    fields = {"action": "holding a cup; holding an umbrella; waving", "setting": "a beach"}
    try:
        # The mock says yes at 97% to everything here. That clears the ordinary bar, and a bar a doubted claim cannot.
        plain = await prune_fields(client, snapshot, "data:image/png;base64,AAAA", items, fields, 0.8)
        strict = await prune_fields(client, snapshot, "data:image/png;base64,AAAA", items, fields, 0.8, lambda claim: "umbrella" in claim)
        high = await prune_fields(client, snapshot, "data:image/png;base64,AAAA", items, fields, 0.99, lambda claim: "umbrella" in claim)
    finally:
        await client.close()
    assert plain["pruned"] == [] and plain["asked"] == 3 and plain["values"] == {"action": pytest.approx(0.97, abs=0.01)}
    assert strict["pruned"] == [] and strict["fields"] == fields          # 97% is over the 90% a doubted claim needs
    assert high["refused"] and high["fields"] == fields                   # every claim under a 99% bar: nothing is changed

    client = ModelClient(settings)
    try:
        # One wrong detail does not cost the whole thing: the plain core is asked on its own and kept when confirmed.
        items = [{"key": "appearance", "name": "Appearance", "holds": "hair"},
                 {"key": "camera", "name": "Framing", "holds": "how much is in view", "check": False}]
        fields = {"appearance": "long red hair with a ghost ribbon; blue eyes; a ghost cat with a bell; pale skin", "camera": "a ghost shot"}
        found = await prune_fields(client, snapshot, "data:image/png;base64,AAAA", items, fields, 0.8)
    finally:
        await client.close()
    assert found["fields"]["appearance"] == "long red hair; blue eyes; pale skin"
    assert found["pruned"] == ["Appearance: a ghost cat with a bell", "Appearance: long red hair with a ghost ribbon (kept: long red hair)"]
    # Framing is a label, not a claim: it is not asked about, so it is neither confirmed nor taken out.
    assert found["fields"]["camera"] == "a ghost shot" and "camera" not in found["values"] and found["asked"] == 4

    client = ModelClient(settings)
    try:
        items = [{"key": "appearance", "name": "Appearance", "holds": "hair"}]
        fields = {"appearance": "a ghost white hair bow; a ghost cat; blue eyes"}
        # The Taste Tester refuses both ghost claims. The one a sure tag stands behind stays; the other goes.
        found = await prune_fields(client, snapshot, "data:image/png;base64,AAAA", items, fields, 0.8,
                                   backed=lambda claim: "hair bow" in claim)
    finally:
        await client.close()
    assert found["fields"]["appearance"] == "a ghost white hair bow; blue eyes" and found["pruned"] == ["Appearance: a ghost cat"]
    assert found["values"]["appearance"] >= 0.8             # and it does not hold the caption back from approval


async def test_the_code_checks_hold_every_caption_before_it_is_written(api, mock_url):
    make_image(api.folder / "rules.png", color=(10, 120, 200), tags="1girl, mock_rules")
    await api.post("/api/dataset/rescan")
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    images = await run(api, judge=True, verify=True)
    rules = images["rules.png"]
    text = (api.folder / "rules_nl.txt").read_text(encoding="utf-8")
    # A body part's left or right is put right by code, with no request.
    assert "One hand holds a cup." in text and "left" not in text
    # The model was told what was wrong, once, and fixed the hedge.
    told = [r["body"] for r in requests if "broke the rules below" in json.dumps(r["body"])]
    assert len(told) == 1 and "says what is not there" in json.dumps(told[0]) and "hedges" in json.dumps(told[0])
    assert "Wave." in text and "ppears" not in text
    # What it did not fix is taken out as a whole sentence, and the report says so.
    assert "hat" not in text and rules["signals"]["auto"]["dropped"] == ["No hat on her head. (says what is not there)"]
    assert rules["reviewed"] == 2                                   # a dropped sentence is reported, not held back
    assert all(part.strip() for part in text.split(". "))           # no half sentences left behind


async def test_a_failing_sentence_is_mended_on_its_own_before_it_is_taken_out(api, mock_url):
    """The model is asked about the one sentence, and its facts are kept. Only what it cannot fix is dropped."""
    await api.put("/api/dataset/settings", json={"caption_never": "scarf"})
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    images = await run(api, judge=True, verify=True)
    plain = images["plain.png"]
    # The mock always writes "a <color> scarf and a <garment>". The word goes; the garment in the same sentence stays.
    assert "scarf" not in plain["caption"].lower() and "dropped" not in plain["signals"]["auto"]
    garment = plain["fields"]["clothing"].split(" and a ", 1)[1]
    assert garment in plain["caption"]
    mends = [r["body"] for r in requests if "You fix one sentence" in json.dumps(r["body"])]
    assert mends and all("Leave these words out and keep the rest: scarf." in b["messages"][1]["content"] for b in mends)
    assert all(isinstance(b["messages"][1]["content"], str) for b in mends)          # text only: no image is sent again


def test_the_code_checks_one_by_one():
    from candycaption import lint

    assert lint.fix_sides("Her left hand rests on her hip while her right hand holds a wand.") == \
        "One hand rests on her hip while her other hand holds a wand."
    assert lint.fix_sides('A sign reads "her left hand" and his right eye is closed.') == 'A sign reads "her left hand" and one eye is closed.'
    ok = "A girl stands in a field holding a red umbrella on the left side of the image."
    assert lint.problems(ok) == []
    assert lint.problems("She raises a cup with the right hand.") == ["side"] and lint.problems("A cat sits to her left.") == ["side"]
    assert lint.problems("She wears no hat.") == ["negative"] and lint.problems("The top is without sleeves.") == ["negative"]
    assert lint.problems("An empty speech bubble with no text sits at the top.") == []          # the one thing that may be absent
    assert lint.problems("Her mouth is open as if speaking.") == ["hedge"] and lint.problems("A puff of smoke or breath.") == ["hedge"]
    assert lint.problems('A sign reads "NO ENTRY or else".') == []                               # visible text is never judged
    # "Appear" states where something is; only "appears to" is a guess.
    assert lint.problems("Green leaves appear at the edges, and an orange glow appears at the bottom.") == []
    assert lint.problems("She appears to be waving.") == ["hedge"]
    assert lint.avoided("A halftone pattern and a small watermark.", ["watermark", "halftone", "grain"]) == ["watermark", "halftone"]
    report = lint.review("A girl stands. A halftone pattern fills the back.", max_words=160, avoid=["halftone"])
    assert "Leave these words out and keep the rest: halftone." in lint.complaints(report, 160)[0]       # the model is told which word
    assert lint.same_content("She wears a red skirt or apron.", "She wears a red skirt.")
    assert not lint.same_content("She wears a red skirt or apron.", "ok") and not lint.same_content("A cat.", "A cat sits on a wall under a wide blue sky at noon.")
    assert lint.problems("A clip sits in the upper right quadrant.") == ["quarter"] and lint.problems("A clip (top left).") == ["quarter"]
    assert lint.problems("A star in the upper right corner.") == []
    assert lint.problems("A halftone pattern fills it.", avoid=["halftone", "watermark"]) == ["avoid"]
    assert lint.problems("She has blonde hair.", colors=["blonde", "blue"]) == ["color"] and lint.problems("She has dark hair.", colors=["blonde"]) == []

    long = "One girl stands. " + "She wears a coat. " * 5 + 'A sign reads "OPEN". She smiles.'
    text, done = lint.enforce(long, max_words=14)
    # Cut from the end, whole sentences only, keeping the opening and any sentence that holds visible text.
    assert text == 'One girl stands. She wears a coat. A sign reads "OPEN".' and done["trimmed"] == 5
    text, done = lint.enforce("She has no hat. She smiles. She might wave.", max_words=160)
    assert text == "She has no hat. She smiles." and done["dropped"] == ["She might wave. (hedges or offers two readings)"]
    assert done["flagged"] == ["The first sentence says what is not there."]                  # the opening is kept and flagged
    report = lint.review("She has no hat. She smiles.", max_words=3)
    assert report["over"] == 3 and "6 words long" in lint.complaints(report, 3)[0] and len(lint.complaints(report, 3)) == 2

    assert lint.is_gray({"health": {"stats": {"saturation": 4.0, "colorfulness": 2.0}}}) and not lint.is_gray({"health": {"stats": {"saturation": 90.0, "colorfulness": 40.0}}})
    assert not lint.is_gray({}) and "blonde" in lint.color_words({"categories": {"colors": [["yellow", "blonde"], ["black"], ["gray", "silver"]]}})
    assert "black" not in lint.color_words({"categories": {"colors": [["black"], ["gray", "silver"]]}})


async def test_a_black_and_white_image_gets_no_color_words_and_a_very_short_caption_is_left_for_you(api, monkeypatch):
    from candycaption import pipeline

    Image.new("L", (900, 900), 128).convert("RGB").save(api.folder / "pencil.png")
    (api.folder / "pencil.txt").write_text("1girl, monochrome", encoding="utf-8")
    await api.post("/api/dataset/rescan")
    images = await run(api, judge=True, verify=True)
    pencil = images["pencil.png"]
    # The mock model always names a hair color. On an image measured as black and white, that sentence cannot stay.
    assert any("names a color in a black and white image" in d for d in pencil["signals"]["auto"]["dropped"])
    assert not any(color in pencil["caption"].lower() for color in ("red", "blue", "green", "pink", "purple", "brown", "blonde"))
    # A caption that came out very short is shown to a person even though everything in it was confirmed.
    monkeypatch.setattr(pipeline, "SHORT_WORDS", 60)
    images = await run(api, judge=True, verify=True)
    plain = images["plain.png"]
    assert plain["reviewed"] == 0 and plain["signals"]["auto"]["flagged"] == ["The description is under 60 words."]


async def test_run_everything_tags_then_captions_and_reports(api, tmp_path, mock_url):
    # No tagger is installed here, so tagging fails; the run says so and still captions.
    save_settings(dict(server.load_settings(), tagger_path=str(tmp_path / "no tagger here")))
    await api.put("/api/dataset/settings", json={"auto": {"repair": True, "judge": True}})
    started = await api.post("/api/autopilot/start")
    assert started.status_code == 200 and started.json()["state"] == "running"
    assert (await api.post("/api/run/start", json={})).status_code == 409           # one long job at a time
    await server.state.auto_run.wait()
    status = server.state.auto_run.status()
    assert status["state"] == "done", status
    assert "4 of 4 captioned: 3 approved by the autopilot, 1 waiting for you." in status["message"]
    assert server.something_running() is None
    data = (await api.get("/api/dataset")).json()
    assert data["auto_run"]["state"] == "done" and data["auto"]["judge"] is True and data["auto"]["verify"] is False and "closer" not in data["auto"]


async def test_written_in_one_pass_the_description_is_made_by_the_look_and_checked_by_the_sentence(api, mock_url):
    """The other way of writing a caption: no form and no second request. The model writes the paragraph while it
    looks; the Taste Tester checks it sentence by sentence; the code checks hold it like any other caption."""
    make_image(api.folder / "ghost.png", color=(120, 30, 160), tags="1girl, mock_ghost")
    make_image(api.folder / "rules.png", color=(10, 120, 200), tags="1girl, mock_rules")
    await api.post("/api/dataset/rescan")
    await api.put("/api/dataset/settings", json={"method": "direct", "caption_opening": "KountKandy", "caption_never": "scarf"})
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    images = await run(api, verify=True, judge=True)
    plain, ghost, rules = images["plain.png"], images["ghost.png"], images["rules.png"]

    # One Description field holds the paragraph, next to the fields the recipe records and keeps out of the caption.
    assert set(plain["fields"]) == {"description", "style", "quality", "rating"}
    body = (api.folder / "plain_nl.txt").read_text(encoding="utf-8")
    assert body == "KountKandy. " + plain["fields"]["description"] + "\n" or body == "KountKandy. " + plain["fields"]["description"]
    # No request turned notes into a paragraph: the look is where the caption was written.
    said = [json.dumps(r["body"]) for r in requests]
    assert not any("Turn the notes into one paragraph" in s for s in said)
    look = next(r["body"] for r in requests if "write the description yourself" in json.dumps(r["body"]))
    system = look["messages"][0]["content"]
    assert "at most 160 words" in system and "Never use these words or phrases in the description" in system and "scarf" in system
    assert "Never open with phrases like" in system                       # what guided the compose step guides the look
    assert "framing" in system and "clothing and accessories" in system  # what the folded fields held is what to cover
    assert sum(1 for part in look["messages"][1]["content"] if part["type"] == "image_url") == 1

    # The Taste Tester is asked about each sentence, with a short question, and what it refuses is left out.
    asked = [r["body"]["messages"][1]["content"][1]["text"] for r in requests if "Does the image clearly show this?" in json.dumps(r["body"])]
    assert asked and all("one sentence from a description of this image" in q for q in asked)
    assert ghost["signals"]["auto"]["pruned"] == ["Description: A ghost cat on one shoulder"]
    assert "ghost" not in ghost["caption"].lower() and "ghost" not in ghost["fields"]["description"].lower()
    assert ghost["reviewed"] == 2

    # The code checks hold it: a side put right, a leave-out word mended, a sentence that says what is absent dropped.
    assert "One hand holds a cup." in rules["caption"] and "left" not in rules["caption"]
    assert "scarf" not in rules["caption"].lower() and "hat" not in rules["caption"]
    assert any("says what is not there" in d for d in rules["signals"]["auto"]["dropped"])
    # What is stored is what was written, so recomposing changes nothing and asks the model nothing.
    requests.clear()
    (await api.post("/api/run/start", json={"mode": "compose"})).raise_for_status()
    await server.state.runner.wait()
    again = {i["rel"]: i for i in server.state.project.store.images()}
    assert again["plain.png"]["caption"] == plain["caption"] and again["rules.png"]["caption"] == rules["caption"]
    assert not any("image_url" in json.dumps(r["body"]) for r in requests)


def test_the_one_pass_recipe_is_the_same_recipe_with_its_caption_fields_folded_into_one():
    from candycaption.prefills import default_prefill, direct_prefill
    from candycaption.signals import home_field

    style, character = direct_prefill(default_prefill("style")), direct_prefill(default_prefill("character"))
    assert [f["key"] for f in style["fields"]] == ["description", "quality", "style", "rating"]
    assert [f["key"] for f in character["fields"]] == ["description", "rating"]          # a character caption keeps its style
    holds = character["fields"][0]["holds"]
    assert "only changes from the character's usual look" in holds and "style and medium" in holds and "mention defects only" in holds
    assert "Keep quality, style and medium out of this paragraph" in style["fields"][0]["holds"]
    assert style["rules"] == default_prefill("style")["rules"] and style["direct"] and "direct" not in default_prefill("style")
    # The word lists still find their field: everything about the image is in the description.
    assert home_field("clothing", {"description", "style"}) == "description" and home_field("style", {"description", "style"}) == "style"
    assert home_field("clothing", {"clothing"}) == "clothing" and home_field("lighting", {"setting"}) == "setting"


async def test_one_pass_keeps_its_opening_sentence_and_never_leaves_a_stub(settings):
    from candycaption import lint
    from candycaption.autopilot import prune_fields
    from candycaption.client import ModelClient

    client = ModelClient(settings)
    snapshot = {"sampling": {}, "verifier_model": "mock-verifier"}
    item = [{"key": "description", "name": "Description", "holds": "the paragraph", "direct": True}]
    try:
        fields = {"description": "A ghost girl with long hair stands in a field. She wears a red coat. She smiles. "
                                 "A ghost cat and a dog sit beside her. The sky is blue."}
        found = await prune_fields(client, snapshot, "data:image/png;base64,AAAA", item, fields, 0.8)
    finally:
        await client.close()
    # The refused opening stays, so the rest still has someone to be about, and the caption is marked for a person.
    assert found["fields"]["description"] == "A ghost girl with long hair stands in a field. She wears a red coat. She smiles. The sky is blue."
    assert found["opening"].startswith("A ghost girl") and found["pruned"] == ["Description: A ghost cat and a dog sit beside her"]
    # A two-word core ("A ghost cat") is not kept in place of a sentence.
    assert "cat" not in found["fields"]["description"]

    # A mended sentence with a hole where the left-out thing was is not accepted, so the sentence is taken out whole.
    assert not lint.same_content("A signature is at the lower right.", "A is at the lower right.")
    assert not lint.same_content("A cat and a hat.", "A cat and a.") and lint.same_content("A red hat with a halftone band.", "A red hat with a band.")
