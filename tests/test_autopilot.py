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
                      "repaired": 2, "sentences_removed": 0, "failed": 0}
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


async def test_unsupported_sentences_are_taken_out_and_left_for_a_person(api):
    await api.put("/api/dataset/settings", json={"caption_opening": "KountKandy, painterly"})
    images = await run(api, verify=True, judge=True)
    plain = images["plain.png"]
    removed = plain["signals"]["auto"]["removed"]
    assert len(removed) == 1 and "li" in removed[0].lower()
    text = (api.folder / "plain_nl.txt").read_text(encoding="utf-8")
    assert removed[0] not in text and text.startswith("KountKandy, painterly. ")     # the opening is never judged
    assert plain["reviewed"] == 0                                    # something was taken out, so a person looks
    detail = (await api.get(f"/api/review/{plain['id']}")).json()
    assert detail["auto"]["removed"] == removed and detail["auto_approved"] is False


async def test_the_closer_look_adds_only_what_the_notes_lack(api, mock_url):
    Image.effect_noise((1400, 1400), 60).convert("RGB").save(api.folder / "big.png")
    (api.folder / "big.txt").write_text("1girl", encoding="utf-8")
    await api.post("/api/dataset/rescan")
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    images = await run(api, closer=True)
    big = images["big.png"]
    # Four quarters, one image each. "one girl" is already in the notes; the brass key is new, once.
    quarters = [r["body"] for r in requests if "one part of a larger image" in json.dumps(r["body"])]
    assert len(quarters) == 4 and all(len(b["messages"][1]["content"]) == 1 for b in quarters)
    assert big["signals"]["auto"]["closer"] == ["a tiny brass key (top left)"]
    assert "Seen up close: a tiny brass key (top left)." in big["fields"]["details"]
    # Small images gain nothing from zooming and are not sent.
    assert "closer" not in (images["plain.png"]["signals"].get("auto") or {})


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
    assert data["auto_run"]["state"] == "done" and data["auto"]["judge"] is True and data["auto"]["verify"] is False
