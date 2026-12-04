import json

import httpx
import numpy as np
import pytest
from PIL import Image

from candycaption import server
from candycaption.config import save_settings
from candycaption.tagger import Tagger, TaggerError, apply_check, check_schema, get_tagger, split_tags, status

from conftest import make_image

# name, category (0 general, 4 character, 9 rating), which color channel raises it (blue, green, red), bias
TOY_TAGS = [
    ("general", 9, None, 3.0), ("sensitive", 9, None, -3.0),
    ("1girl", 0, None, 9.0), ("red_hair", 0, 2, -6.0), ("blue_sky", 0, 0, -6.0), ("orange_hair", 0, None, -9.0),
    ("^_^", 0, 2, -6.0), ("hatsune_miku", 4, 1, -6.0), ("faint_thing", 0, None, -1.0),
]


@pytest.fixture
def toy_tagger(tmp_path):
    """A tiny real ONNX tagger: the average blue, green and red of the picture decide the tags."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    weights = np.zeros((3, len(TOY_TAGS)), dtype=np.float32)
    bias = np.zeros(len(TOY_TAGS), dtype=np.float32)
    for column, (_, _, channel, offset) in enumerate(TOY_TAGS):
        bias[column] = offset
        if channel is not None:
            weights[channel, column] = 12.0 / 255.0
    graph = helper.make_graph(
        [helper.make_node("ReduceMean", ["input", "axes"], ["mean"], keepdims=0),
         helper.make_node("MatMul", ["mean", "weights"], ["scaled"]),
         helper.make_node("Add", ["scaled", "bias"], ["logits"]),
         helper.make_node("Sigmoid", ["logits"], ["output"])],
        "toy_tagger",
        [helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 8, 8, 3])],
        [helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, len(TOY_TAGS)])],
        [numpy_helper.from_array(np.array([1, 2], dtype=np.int64), "axes"),
         numpy_helper.from_array(weights, "weights"), numpy_helper.from_array(bias, "bias")])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 18)])
    model.ir_version = 9
    folder = tmp_path / "toy tagger"
    folder.mkdir()
    onnx.save(model, str(folder / "model.onnx"))
    rows = ["tag_id,name,category,count"] + [f"{n},{name},{category},100" for n, (name, category, _, _) in enumerate(TOY_TAGS)]
    (folder / "selected_tags.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return folder


def test_the_tagger_reads_the_picture_and_orders_its_tags(toy_tagger, tmp_path):
    tagger = Tagger(toy_tagger, "toy")
    assert tagger.size == 8 and tagger.device == "CPU" and "orange hair" in tagger.vocabulary

    Image.new("RGB", (300, 200), (250, 10, 10)).save(tmp_path / "red.png")
    red = tagger.tag(tmp_path / "red.png")
    # Underscores become spaces, except in a face drawn with punctuation. The rating is reported apart.
    assert set(red["tags"]) == {"1girl", "red hair", "^_^"} and red["rating"] == "general"
    assert red["tags"][0] == "1girl" and red["scores"]["1girl"] > red["scores"]["red hair"]

    # A see-through picture is filled with the background color before it is tagged, like everywhere else.
    Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(tmp_path / "clear.png")
    assert tagger.tag(tmp_path / "clear.png", background="#0000ff")["tags"] == ["1girl", "blue sky"]

    Image.new("RGB", (64, 64), (10, 250, 10)).save(tmp_path / "green.png")
    assert tagger.tag(tmp_path / "green.png")["tags"] == ["hatsune miku", "1girl"]            # characters lead
    assert "faint thing" in tagger.tag(tmp_path / "green.png", general=0.2)["tags"]            # a lower bar lets more in
    assert "hatsune miku" not in tagger.tag(tmp_path / "green.png", character=0.9999)["tags"]


def test_a_missing_or_broken_tagger_says_what_to_do(tmp_path, data_dir):
    empty = tmp_path / "empty"
    empty.mkdir()
    settings = {"tagger_path": str(empty)}
    assert status(settings)["ready"] is False
    with pytest.raises(TaggerError, match="needs both model.onnx and selected_tags.csv"):
        get_tagger(settings)
    (empty / "model.onnx").write_bytes(b"not a model")
    (empty / "selected_tags.csv").write_text("tag_id,name,category,count\n0,1girl,0,5\n", encoding="utf-8")
    with pytest.raises(TaggerError, match="could not be loaded"):
        get_tagger(settings)
    # Without a local folder the files go in the app's data folder, never in a dataset.
    assert str(data_dir) in status({"tagger_repo": "someone/some-tagger"})["folder"]


def test_only_safe_tag_changes_are_made():
    tags = ["1girl", "red hair", "blue eyes", "hat", "kandrevel", "outdoors"]
    vocab = {"1girl", "2girls", "red hair", "orange hair", "blue eyes", "hat", "outdoors"}
    reply = json.dumps({"remove": ["hat", "kandrevel", "not in the list"],
                        "replace": [{"from": "red hair", "to": "Orange_Hair"}, {"from": "blue eyes", "to": "sparkly made up tag"},
                                    {"from": "1girl", "to": "1girl"}]})
    out = apply_check(tags, reply, {"kandrevel"}, vocab)
    # The trigger word is never touched; a made-up replacement only removes the wrong tag; order is kept.
    assert out["tags"] == ["1girl", "orange hair", "kandrevel", "outdoors"]
    assert out["removed"] == ["blue eyes", "hat"] and out["replaced"] == [["red hair", "orange hair"]] and not out["refused"]

    wipe = apply_check(tags, json.dumps({"remove": tags, "replace": []}), set(), vocab)
    assert wipe["tags"] == tags and "more than half" in wipe["refused"]
    assert apply_check(tags, "I think they look fine.", set(), vocab)["refused"]
    assert apply_check(tags, '{"remove": [], "replace": []}', set(), vocab) == {"tags": tags, "removed": [], "replaced": [], "refused": ""}
    # The reply can only name tags from the list where the server enforces the schema.
    assert check_schema(tags)["properties"]["remove"]["items"]["enum"] == tags


@pytest.fixture
async def api(settings, tmp_path, toy_tagger):
    folder = tmp_path / "to tag"
    folder.mkdir()
    Image.new("RGB", (400, 400), (250, 10, 10)).save(folder / "a red.png")
    Image.new("RGB", (400, 400), (10, 10, 250)).save(folder / "b blue.png")
    make_image(folder / "c mine.png", tags="1girl, mock_wrong, mock_red, kept tag, mock_made_up_swap, outdoors, tree")
    make_image(folder / "d wipe.png", tags="1girl, mock_wipe, hat")
    save_settings(dict(settings, tagger_path=str(toy_tagger)))
    server.state.project = server.state.runner = server.state.style_job = server.state.tag_job = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://app") as client:
        assert (await client.post("/api/dataset/open", json={"path": str(folder)})).status_code == 200
        client.folder = folder
        yield client
    if server.state.project:
        server.state.project.store.close()


async def run_tagger(api, **body):
    started = await api.post("/api/tagger/run", json=body)
    assert started.status_code == 200, started.text
    await server.state.tag_job.wait()
    return server.state.tag_job.status()


async def test_tagging_fills_in_missing_tag_files_and_leaves_yours_alone(api):
    data = (await api.get("/api/dataset")).json()
    assert data["tagged"] == 2 and data["tagger"]["ready"] and data["tagger"]["local"]

    job = await run_tagger(api, scope="missing", check=False)
    assert job["state"] == "done" and job["written"] == 2 and "2 tag files written" in job["message"]
    folder = api.folder
    assert (folder / "a red.txt").read_text(encoding="utf-8") == "1girl, ^_^, red hair\n"
    assert (folder / "b blue.txt").read_text(encoding="utf-8") == "1girl, blue sky\n"
    assert "mock_wrong" in (folder / "c mine.txt").read_text(encoding="utf-8")       # an existing tag file is not replaced
    assert sorted(p.name for p in folder.iterdir() if p.suffix not in (".png", ".txt")) == []   # nothing else lands in the dataset

    # Tagging everything again replaces them, and the old tags go into the image's history.
    job = await run_tagger(api, scope="all", check=False)
    assert job["written"] == 4 and (folder / "c mine.txt").read_text(encoding="utf-8").startswith("1girl")
    mine = next(i for i in server.state.project.store.images() if i["rel"] == "c mine.png")
    assert any("mock_wrong" in str(h) for h in server.state.project.store.history(mine["id"]))


async def test_the_model_strikes_and_corrects_wrong_tags_and_each_change_can_be_undone(api, mock_url):
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    job = await run_tagger(api, scope="none", check=True)
    assert job["state"] == "done" and job["changed"] == 1 and job["step_total"] == 2
    folder = api.folder
    # Struck: mock_wrong, and the swap whose new tag is not a real one. Corrected: mock_red. The rest stays in place.
    assert split_tags((folder / "c mine.txt").read_text(encoding="utf-8")) == ["1girl", "orange hair", "kept tag", "outdoors", "tree"]
    assert (folder / "d wipe.txt").read_text(encoding="utf-8").strip() == "1girl, mock_wipe, hat"   # refused whole
    checks = [r["body"] for r in requests]
    assert len(checks) == 2 and all(b["response_format"]["json_schema"]["name"] == "tag_check" for b in checks)
    assert all(sum(1 for part in b["messages"][-1]["content"] if part["type"] == "image_url") == 1 for b in checks)

    listed = (await api.get("/api/dataset")).json()["images"]
    rows = {r["rel"]: r for r in listed}
    # The Pantry list carries the changes, so they can be seen before any caption exists.
    assert rows["c mine.png"]["tagging"]["removed"] == ["mock_wrong", "mock_made_up_swap"] and rows["a red.png"]["tagging"] is None
    mine = (await api.get(f"/api/review/{rows['c mine.png']['id']}")).json()
    assert mine["tagging"]["removed"] == ["mock_wrong", "mock_made_up_swap"] and mine["tagging"]["replaced"] == [["mock_red", "orange hair"]]
    assert mine["tagging"]["checked_by"] == "mock-captioner"
    wipe = (await api.get(f"/api/review/{rows['d wipe.png']['id']}")).json()
    assert "more than half" in wipe["tagging"]["refused"]

    back = (await api.post(f"/api/review/{mine['id']}/tags/undo", json={"tag": "mock_red"})).json()
    assert split_tags(back["tags"]) == ["1girl", "mock_red", "kept tag", "outdoors", "tree"] and back["tagging"]["replaced"] == []
    back = (await api.post(f"/api/review/{mine['id']}/tags/undo", json={"tag": "mock_wrong"})).json()
    assert split_tags(back["tags"]) == ["1girl", "mock_red", "kept tag", "outdoors", "tree", "mock_wrong"]
    assert back["tagging"]["removed"] == ["mock_made_up_swap"]

    # Already checked, so a second check has nothing to do and does not undo the restores.
    requests.clear()
    job = await run_tagger(api, scope="none", check=True)
    assert job["step_total"] == 0 and not requests

    data = (await api.get("/api/dataset")).json()
    assert data["tags_changed"] == 1 and data["tags_unchecked"] == 0


async def test_tag_then_check_in_one_go_and_refusals(api):
    job = await run_tagger(api, scope="missing", check=True)
    # Two images tagged, then all four tag files checked: the two new ones and the two that were already there.
    assert job["written"] == 2 and job["steps"] == 2 and job["step_total"] == 4 and job["changed"] == 1
    assert (await api.post("/api/tagger/run", json={"scope": "none", "check": False})).status_code == 400
    settings = dict(server.load_settings(), model="")
    save_settings(settings)
    refused = await api.post("/api/tagger/run", json={"scope": "none", "check": True})
    assert refused.status_code == 400 and "Captioner" in refused.json()["detail"]


def test_the_dataset_lists_decide_what_leads_and_what_is_left_out():
    from candycaption.tagger import arrange, tag_rules

    ds = {"trigger": "kandrevel", "tags_trigger_first": True, "tags_first": "best quality, Kandrevel", "tags_never": "* hair, blue_eyes, hat"}
    first, never = tag_rules(ds)
    # The dataset's own list comes first, then what the ticked leave-out presets add.
    assert first == ["kandrevel", "best quality"] and never[:3] == ["* hair", "blue_eyes", "hat"] and "watermark" in never
    tags = ["1girl", "red hair", "Long_Hair", "blue eyes", "hat", "straw hat", "best quality", "hairband", "kandrevel"]
    # Patterns match whole tags: "* hair" takes the hair tags but not hairband, and "hat" does not take straw hat.
    assert arrange(tags, first, never) == ["kandrevel", "best quality", "1girl", "straw hat", "hairband"]
    assert arrange(["hat"], ["hat"], ["hat"]) == ["hat"]                    # a first tag wins over a never pattern
    assert tag_rules({"trigger": "kandrevel", "tags_trigger_first": False})[0] == []
    off = {"marks": False, "labels": False, "praise": False}
    assert tag_rules({"trigger": "kandrevel", "tags_trigger_first": False, "leave_out": off}) == ([], [])
    assert arrange(tags, [], []) == tags


async def test_tag_files_follow_the_lists_when_written_checked_or_applied(api, mock_url):
    folder = api.folder
    await api.put("/api/dataset/settings", json={"trigger": "kandrevel", "tags_never": "red hair, mock_wrong, tree"})
    job = await run_tagger(api, scope="missing", check=True)
    assert job["state"] == "done"
    # The tagger's own output: trigger first, the never tag left out.
    assert (folder / "a red.txt").read_text(encoding="utf-8") == "kandrevel, 1girl, ^_^\n"
    # A tag file that was already there is brought in line before the model sees it, then checked.
    assert split_tags((folder / "c mine.txt").read_text(encoding="utf-8")) == ["kandrevel", "1girl", "orange hair", "kept tag", "outdoors"]
    sent = [r["body"]["messages"][-1]["content"][0]["text"] for r in mock_url[1].state.mock["requests"]
            if r["body"].get("response_format", {}).get("json_schema", {}).get("name") == "tag_check"]
    assert sent and all("mock_wrong" not in text and text.startswith("Tags to check: kandrevel") for text in sent[-4:])

    # Changing the lists later: one button brings every file in line, and says how many changed.
    await api.put("/api/dataset/settings", json={"tags_first": "best quality", "tags_never": "1girl"})
    assert (await api.post("/api/tagger/apply")).json() == {"changed": 4}
    assert (folder / "a red.txt").read_text(encoding="utf-8") == "kandrevel, best quality, ^_^\n"
    assert (await api.post("/api/tagger/apply")).json() == {"changed": 0}
    await api.put("/api/dataset/settings", json={"tags_trigger_first": False})
    # The trigger word is no longer held in front, so the remaining first tag leads. Nothing removes the word itself.
    assert (await api.post("/api/tagger/apply")).json() == {"changed": 4}
    assert (folder / "a red.txt").read_text(encoding="utf-8") == "best quality, kandrevel, ^_^\n"


def test_the_tagger_falls_back_to_the_cpu_and_says_which_it_uses(toy_tagger):
    assert Tagger(toy_tagger, "toy", "cpu").device == "CPU"
    auto = Tagger(toy_tagger, "toy", "auto")
    assert auto.device in ("GPU", "CPU") and auto.wanted_gpu      # no graphics card here means CPU, without an error
    settings = {"tagger_path": str(toy_tagger)}
    assert status(settings)["device"] is None                      # not known until it has been loaded
    get_tagger(settings)
    assert status(settings)["device"] in ("GPU", "CPU") and status(dict(settings, tagger_device="cpu"))["device"] is None


async def test_flavor_clash_follows_the_tags_and_a_replaced_picture_is_tagged_again(api, mock_url):
    folder = api.folder
    # Caption first, with no tags for this image; then tag it. The caption is now compared with the new tags.
    assert (await api.post("/api/run/start", json={})).status_code == 200
    await server.state.runner.wait()
    store = server.state.project.store
    red = next(i for i in store.images() if i["rel"] == "a red.png")
    assert red["fields"] and not (red["signals"]["tags"]["items"])
    store.update_image(red["id"], fields=dict(red["fields"], appearance="short blonde hair in a bob cut"))
    await run_tagger(api, scope="missing", check=False)
    red = store.image(red["id"])
    assert red["tagging"]["by"] and [i["tag"] for i in red["signals"]["tags"]["items"]] == ["red_hair"] and red["score"] > 0

    # Undoing or applying lists moves the flag too: with red hair on the never list, nothing is left to clash.
    await api.put("/api/dataset/settings", json={"tags_never": "red hair"})
    assert (await api.post("/api/tagger/apply")).json()["changed"] == 1
    assert store.image(red["id"])["signals"]["tags"]["items"] == []

    # A different picture saved under the same name: its tags describe the old one, so "missing" does it again.
    Image.new("RGB", (400, 400), (10, 10, 250)).save(folder / "a red.png")
    data = (await api.post("/api/dataset/rescan")).json()
    assert data["tags_stale"] == 1 and store.image(red["id"])["tagging"] == {"stale": True}
    job = await run_tagger(api, scope="missing", check=False)
    assert job["written"] == 1 and (folder / "a red.txt").read_text(encoding="utf-8") == "1girl, blue sky\n"
    assert (await api.get("/api/dataset")).json()["tags_stale"] == 0


async def test_a_lost_server_ends_the_tag_check_cleanly(api):
    settings = dict(server.load_settings(), base_url="http://127.0.0.1:9/v1")
    save_settings(settings)
    job = await run_tagger(api, scope="none", check=True)
    assert job["state"] == "failed" and "not answering" in job["message"]
    # Nothing was half done, and another job can start.
    assert "mock_wrong" in (api.folder / "c mine.txt").read_text(encoding="utf-8")
    assert server.something_running() is None


# -- the caption opening, suggested style words, and checked tags ------------

async def test_the_opening_is_put_on_by_the_app_and_kept_out_of_the_comparisons(api, mock_url):
    from candycaption.dataset import opening_sentence

    assert opening_sentence("  KountKandy, painterly. Soft shading!  ") == "KountKandy, painterly, Soft shading."
    assert opening_sentence("") == "" and opening_sentence("KountKandy") == "KountKandy."

    folder, store = api.folder, None
    await api.put("/api/dataset/settings", json={"trigger": "KountKandy", "caption_opening": "KountKandy, painterly and soft shading"})
    assert (await api.get("/api/dataset")).json()["opening"] == "KountKandy, painterly and soft shading."
    assert (await api.post("/api/run/start", json={})).status_code == 200
    await server.state.runner.wait()
    proj = server.state.project
    captions = {p.name: p.read_text(encoding="utf-8").strip() for p in folder.glob("*_nl.txt")}
    assert len(captions) == 4 and all(c.startswith("KountKandy, painterly and soft shading. ") for c in captions.values())
    # The model was never shown the opening, and never asked to write it.
    assert not any("painterly" in json.dumps(r["body"]) for r in mock_url[1].state.mock["requests"])
    # Sharing it is not "the same template", and not "too alike".
    images = proj.store.images()
    assert all(not (i["signals"]["template"]["items"]) for i in images)
    pairs = (await api.get("/api/similar")).json()["pairs"]
    assert all("painterly" not in text for p in pairs for text in (p["captions"] or []))
    assert (await api.get("/api/dataset")).json()["opening_missing"] == 0

    # Changing it swaps the old opening for the new one; it is never stacked.
    await api.put("/api/dataset/settings", json={"caption_opening": "KountKandy, flat colors"})
    data = (await api.get("/api/dataset")).json()
    assert data["opening_missing"] == 4 and any(b["check"] == "opening_missing" for i in data["images"] for b in i["health"])
    assert (await api.post("/api/opening/apply")).json() == {"changed": 4, "opening": "KountKandy, flat colors."}
    after = {p.name: p.read_text(encoding="utf-8").strip() for p in folder.glob("*_nl.txt")}
    assert all(c.startswith("KountKandy, flat colors. ") and "painterly" not in c for c in after.values())
    assert (await api.post("/api/opening/apply")).json()["changed"] == 0

    # Recomposing keeps one opening, and emptying the box takes it off again.
    one = next(i for i in proj.store.images() if i["rel"] == "a red.png")
    again = (await api.put(f"/api/review/{one['id']}/fields", json={"fields": dict(one["fields"], setting="a quiet harbor")})).json()
    assert again["caption"].count("KountKandy, flat colors.") == 1
    await api.put("/api/dataset/settings", json={"caption_opening": ""})
    assert (await api.post("/api/opening/apply")).json()["changed"] == 4
    assert not any("KountKandy" in p.read_text(encoding="utf-8") for p in folder.glob("*_nl.txt"))


async def test_style_words_are_suggested_from_the_dataset_and_only_real_tags_are_offered(api):
    await api.put("/api/dataset/settings", json={"trigger": "KountKandy"})
    early = await api.post("/api/opening/suggest")
    assert early.status_code == 400 and "at least 5 captioned images" in early.json()["detail"]
    make_image(api.folder / "e more.png", tags="1girl")
    await api.post("/api/dataset/rescan")
    assert (await api.post("/api/run/start", json={})).status_code == 200
    await server.state.runner.wait()
    reply = await api.post("/api/opening/suggest")
    assert reply.status_code == 200, reply.text
    idea = reply.json()
    # Tidied and de-duplicated, with the trigger word in front. Nothing is applied by asking.
    assert idea["opening"] == "KountKandy, painterly and soft shading" and idea["based_on"] == 5
    assert idea["tags"] == ["orange hair", "1girl"] and idea["unknown_tags"] == ["made up style tag"] and idea["tags_checked"]
    assert (await api.get("/api/dataset")).json()["opening"] == ""


async def test_checked_tags_are_given_to_the_captioner_as_facts_and_missed_ones_are_listed(api, mock_url):
    requests = mock_url[1].state.mock["requests"]

    async def look_text():
        requests.clear()
        await api.put("/api/dataset/settings", json={"overwrite": True})
        (await api.post("/api/run/start", json={})).raise_for_status()
        await server.state.runner.wait()
        texts = [json.dumps(r["body"]) for r in requests if "caption_fields" in json.dumps(r["body"])]
        return next(t for t in texts if "kept tag" in t)

    assert "They are hints and may be wrong" in await look_text()
    await api.put("/api/dataset/settings", json={"tags_trusted": True})
    trusted = await look_text()
    assert "checked by a person" in trusted and "may be wrong" not in trusted

    mine = next(i for i in server.state.project.store.images() if i["rel"] == "c mine.png")
    detail = (await api.get(f"/api/review/{mine['id']}")).json()
    assert "kept_tag" in detail["unmentioned"] and "1girl" not in detail["unmentioned"]


def test_unmentioned_tags_is_a_loose_word_match():
    from candycaption.signals import parse_tags, unmentioned_tags

    text = "A girl with long red hair holds a sword and stands beside a wooden fence."
    tags = parse_tags("1girl, solo, long hair, holding sword, fence, straw hat, looking at viewer, hatsune miku (cosplay), kandrevel")
    assert unmentioned_tags(tags, text, {"solo", "kandrevel"}) == ["straw_hat", "looking_at_viewer"]


async def test_sweet_talk_is_given_the_tags_and_the_hint(api, mock_url):
    await api.put("/api/dataset/settings", json={"caption_opening": "KountKandy, painterly"})
    (await api.post("/api/run/start", json={})).raise_for_status()
    await server.state.runner.wait()
    mine = next(i for i in server.state.project.store.images() if i["rel"] == "c mine.png")
    await api.put(f"/api/image/{mine['id']}/note", json={"text": "She is holding an ocarina."})
    requests = mock_url[1].state.mock["requests"]

    async def said():
        requests.clear()
        reply = await api.post(f"/api/review/{mine['id']}/chat", json={"messages": [{"role": "user", "content": "Add what the tags say."}]})
        assert reply.status_code == 200, reply.text
        chat = next(r["body"] for r in requests if "chat_fields" in json.dumps(r["body"]))
        return next(part["text"] for part in chat["messages"][1]["content"] if part["type"] == "text")

    first = await said()
    assert "kept tag" in first and "They are hints and may be wrong" in first and "holding an ocarina" in first
    assert "KountKandy, painterly" not in first              # the opening is the app's, not the model's to repeat
    await api.put("/api/dataset/settings", json={"tags_trusted": True})
    assert "checked by a person" in await said()


# -- tag confidence and sorting, as the model is shown them ------------------

def test_tags_are_sorted_by_field_and_carry_the_taggers_confidence():
    from candycaption.prefills import default_prefill, tag_brief
    from candycaption.signals import group_tags, parse_tags
    from candycaption.wordlists import DEFAULT_WORDLISTS

    prefill = default_prefill("style")
    keys = [f["key"] for f in prefill["fields"]]
    names = {f["key"]: f["name"] for f in prefill["fields"]}
    tags = parse_tags("1girl, solo, long hair, red hair, hair ribbon, white dress, smile, sitting, holding sword, outdoors, "
                      "blue sky, from above, night, watermark, sword, KountKandy")
    groups = dict(group_tags(tags, DEFAULT_WORDLISTS["tag_map"], keys))
    assert groups["subjects"] == ["1girl", "solo"] and groups["appearance"] == ["long_hair", "red_hair"]
    assert groups["clothing"] == ["hair_ribbon", "white_dress"]        # a hair ribbon is worn, not hair
    assert groups["expression"] == ["smile"] and groups["action"] == ["sitting", "holding_sword"]
    # The form has no lighting field any more, so a time-of-day tag is shown with the setting.
    assert groups["setting"] == ["outdoors", "blue_sky", "night"] and groups["camera"] == ["from_above"]
    assert groups["quality"] == ["watermark"] and groups[None] == ["sword", "kountkandy"]
    # Groups come in the recipe's field order, with the leftovers last.
    order = [key for key, _ in group_tags(tags, DEFAULT_WORDLISTS["tag_map"], keys)]
    assert order == sorted(order[:-1], key=keys.index) + [None]

    scores = {"long_hair": 0.972, "red_hair": 0.41, "smile": 0.88, "sword": 0.3}
    brief = tag_brief(group_tags(tags, DEFAULT_WORDLISTS["tag_map"], keys), names, scores, {"smile"}, trusted=False)
    assert "- Appearance: long hair 97%, red hair 41%" in brief and "how sure the tagger was" in brief
    assert "- Expression and gaze: smile\n" in brief                   # added by a person: no percentage
    assert "- Other: sword 30%, kountkandy" in brief
    trusted = tag_brief(group_tags(tags, DEFAULT_WORDLISTS["tag_map"], keys), names, scores, set(), trusted=True)
    assert "%" not in trusted and "checked by a person" in trusted and "- Appearance: long hair, red hair" in trusted
    plain = tag_brief([(None, ["tree"])], names, {}, set(), trusted=False)
    assert "percentage" not in plain and "may be wrong" in plain       # nothing to explain when there are no numbers


async def test_the_captioner_the_tag_check_and_sweet_talk_see_confidence(api, mock_url):
    requests = mock_url[1].state.mock["requests"]
    folder = api.folder
    await run_tagger(api, scope="missing", check=False)
    store = server.state.project.store
    red = next(i for i in store.images() if i["rel"] == "a red.png")
    # Kept with the image: the tags written, and ones the tagger gave some weight but left out.
    assert red["tagging"]["scores"]["red hair"] > 0.9 and "faint thing" in red["tagging"]["scores"]
    assert "faint thing" not in (folder / "a red.txt").read_text(encoding="utf-8")

    # A tag file from somewhere else has no confidence until it is measured, and measuring changes no file.
    mine = next(i for i in store.images() if i["rel"] == "c mine.png")
    before = (folder / "c mine.txt").read_text(encoding="utf-8")
    assert (await api.get("/api/dataset")).json()["tags_unscored"] == 2
    job = await run_tagger(api, scope="scores")
    assert job["written"] == 2 and "no tag file was changed" in job["message"]
    assert (folder / "c mine.txt").read_text(encoding="utf-8") == before and store.image(mine["id"])["tagging"]["scores"]["1girl"] > 0.9
    assert (await api.get("/api/dataset")).json()["tags_unscored"] == 0

    # A tag typed in by hand is remembered, and shown to the model without a percentage.
    await api.put(f"/api/review/{red['id']}/tags", json={"text": "1girl, ^_^, red hair, faint thing, ocarina"})
    assert store.image(red["id"])["tagging"]["by_hand"] == ["faint thing", "ocarina"]

    requests.clear()
    (await api.post("/api/run/start", json={})).raise_for_status()
    await server.state.runner.wait()
    looks = [json.dumps(r["body"]) for r in requests if "caption_fields" in json.dumps(r["body"])]
    seen = next(t for t in looks if "ocarina" in t)
    assert "red hair 100%" in seen and "faint thing," in seen and "faint thing 2" not in seen and "how sure the tagger was" in seen
    assert "Appearance" in seen and "- Other: " in seen

    requests.clear()
    await run_tagger(api, scope="none", check=True)
    checks = [r["body"]["messages"][-1]["content"][0]["text"] for r in requests]
    assert any("The tagger was least sure about:" in text for text in checks) or all("least sure" not in text for text in checks)
    assert all(text.startswith("Tags to check: ") for text in checks)

    requests.clear()
    reply = await api.post(f"/api/review/{red['id']}/chat", json={"messages": [{"role": "user", "content": "Add the ocarina."}]})
    assert reply.status_code == 200, reply.text
    chat = json.dumps(next(r["body"] for r in requests if "chat_fields" in json.dumps(r["body"])))
    assert "red hair 100%" in chat and "sorted by the field" in chat


async def test_the_larger_pantry_pictures_come_from_a_sharper_copy(api):
    images = (await api.get("/api/dataset")).json()["images"]
    small = await api.get(f"/api/image/{images[0]['id']}")
    large = await api.get(f"/api/image/{images[0]['id']}", params={"size": "preview"})
    assert small.status_code == large.status_code == 200 and small.headers["etag"] != large.headers["etag"]
    import io
    assert max(Image.open(io.BytesIO(small.content)).size) == 360 and max(Image.open(io.BytesIO(large.content)).size) == 400


async def test_doubtful_tags_are_settled_with_yes_or_no(api, mock_url):
    from candycaption.tagger import doubtful_tags

    scores = {"1girl": 0.99, "hat": 0.38, "scarf": 0.45, "sword": 0.31, "tree": 0.22, "cat": 0.1, "red hair": 0.33}
    shaky, missed = doubtful_tags(["1girl", "hat", "scarf"], scores, 0.35, ["* hair"])
    # Written but barely: hat and scarf. Nearly written: sword and tree. Far below the bar or on the never list: not asked.
    assert shaky == ["hat", "scarf"] and missed == ["sword", "tree"]

    await api.put("/api/dataset/settings", json={"auto": {"confirm_tags": True}})
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    job = await run_tagger(api, scope="missing", check=True)
    assert job["state"] == "done"
    folder = api.folder
    # The toy tagger gives "faint thing" 27%, just under its bar. The model is asked, says yes, and it is added.
    assert (folder / "a red.txt").read_text(encoding="utf-8") == "1girl, ^_^, red hair, faint thing\n"
    asked = [r["body"] for r in requests if "correctly describe something visible" in json.dumps(r["body"])]
    assert asked and all(b["max_tokens"] == 4 and len([p for p in b["messages"][1]["content"] if p["type"] == "image_url"]) == 1 for b in asked)
    red = next(i for i in (await api.get("/api/dataset")).json()["images"] if i["rel"] == "a red.png")
    assert red["tagging"]["added"] == ["faint thing"]
    # One click takes an added tag out again.
    back = (await api.post(f"/api/review/{red['id']}/tags/undo", json={"tag": "faint thing"})).json()
    assert split_tags(back["tags"]) == ["1girl", "^_^", "red hair"] and back["tagging"]["added"] == []
    # Tag files with no confidence on record (c mine, d wipe) are checked as before, with no questions asked.
    assert "faint thing" not in (folder / "c mine.txt").read_text(encoding="utf-8")


async def test_a_plain_tag_is_dropped_when_a_specific_one_covers_it(api):
    from candycaption.tagger import arrange, drop_general, tag_rules

    tags = ["1girl", "dress", "blue dress", "hair", "long hair", "hair ornament", "bow", "hair bow", "rainbow", "sky", "Blue_Sky", "eyes"]
    assert drop_general(tags, set()) == ["1girl", "blue dress", "long hair", "hair ornament", "hair bow", "rainbow", "Blue_Sky", "eyes"]
    assert drop_general(["dress", "blue dress"], {"dress"}) == ["dress", "blue dress"]       # a first tag is never dropped
    assert drop_general(["dress", "dress"], set()) == ["dress", "dress"]                     # a tag does not cover itself

    off, on = tag_rules({"tags_never": "hat"}), tag_rules({"tags_never": "hat", "tags_drop_general": True})
    assert arrange(["hat", "dress", "blue dress"], *off) == ["dress", "blue dress"]
    assert arrange(["hat", "dress", "blue dress"], *on) == ["blue dress"]

    (api.folder / "c mine.txt").write_text("1girl, dress, blue dress, hair, long hair, kept tag", encoding="utf-8")
    await api.put("/api/dataset/settings", json={"tags_drop_general": True})
    assert (await api.post("/api/tagger/apply")).json() == {"changed": 1}
    assert split_tags((api.folder / "c mine.txt").read_text(encoding="utf-8")) == ["1girl", "blue dress", "long hair", "kept tag"]


async def test_locked_tag_files_are_never_changed_by_anything_automatic(api, mock_url, tmp_path):
    folder = api.folder
    mine = (folder / "c mine.txt").read_bytes()          # has tags the model's check would strike and correct
    wipe = (folder / "d wipe.txt").read_bytes()
    await api.put("/api/dataset/settings", json={"tags_locked": True, "trigger": "KountKandy", "tags_never": "kept tag",
                                                 "tags_drop_general": True, "auto": {"confirm_tags": True}})
    untouched = lambda: (folder / "c mine.txt").read_bytes() == mine and (folder / "d wipe.txt").read_bytes() == wipe

    # Tagging with the check: the two images with no tag file get one, lists and all. Yours are not opened for writing.
    job = await run_tagger(api, scope="missing", check=True)
    assert job["state"] == "done" and job["written"] == 2 and job["step_total"] == 2      # only the two new files were checked
    assert (folder / "a red.txt").read_text(encoding="utf-8").startswith("KountKandy, 1girl") and untouched()

    # "Tag every image again" and a check on its own change nothing of yours either, and say why.
    job = await run_tagger(api, scope="all", check=False)
    assert job["written"] == 0 and "locked" in job["note"] and untouched()
    job = await run_tagger(api, scope="none", check=True)
    assert job["step_total"] == 0 and untouched()
    refused = await api.post("/api/tagger/apply")
    assert refused.status_code == 409 and "locked" in refused.json()["detail"] and untouched()

    # Recording confidence is allowed: it writes to the app's own data, never to a tag file.
    job = await run_tagger(api, scope="scores")
    assert job["written"] == 2 and untouched()

    # Run everything: same promise.
    save_settings(dict(server.load_settings()))
    (await api.post("/api/autopilot/start")).raise_for_status()
    await server.state.auto_run.wait()
    assert server.state.auto_run.status()["state"] == "done" and untouched()
    assert len(list(folder.glob("*_nl.txt"))) == 4      # and the captions were still written, with your tags as hints

    # Your own edits still go through, and unlocking brings the automatic steps back.
    row = next(i for i in server.state.project.store.images() if i["rel"] == "d wipe.png")
    await api.put(f"/api/review/{row['id']}/tags", json={"text": "1girl, hat, by hand"})
    assert (folder / "d wipe.txt").read_text(encoding="utf-8").strip() == "1girl, hat, by hand"
    await api.put("/api/dataset/settings", json={"tags_locked": False})
    assert (await api.post("/api/tagger/apply")).json()["changed"] >= 1 and not untouched()


def test_leave_out_presets_keep_their_tags_out_and_follow_the_recipe():
    from candycaption.tagger import arrange, tag_rules
    from candycaption.wordlists import leave_out_phrases, load_wordlists, presets_for

    lists = load_wordlists()
    style = {"prefill_id": "style"}
    on = {p["id"]: p["active"] for p in presets_for(lists, style)}
    # Marks, labels and praise start on everywhere; style words only for a style recipe; text stays in.
    assert on == {"marks": True, "labels": True, "style": True, "camera": False, "praise": True, "text": False}
    assert not {p["id"]: p["active"] for p in presets_for(lists, {"prefill_id": "character"})}["style"]
    assert {p["id"]: p["active"] for p in presets_for(lists, {"prefill_id": "style-run3"})}["style"]      # a tested copy of the recipe

    tags = ["kountkandy", "1girl", "watermark", "twitter username", "animification", "halftone", "traditional media",
            "graphite (medium)", "speech bubble", "blank speech bubble", "english text", "depth of field", "red hair"]
    first, never = tag_rules(dict(style, trigger="kountkandy"))
    assert arrange(tags, first, never) == ["kountkandy", "1girl", "speech bubble", "blank speech bubble", "english text",
                                           "depth of field", "red hair"]
    # A dataset's own tick wins over where the preset starts, in both directions.
    first, never = tag_rules(dict(style, trigger="kountkandy", leave_out={"style": False, "text": True, "camera": True}))
    kept = arrange(tags, first, never)
    assert "halftone" in kept and "graphite (medium)" in kept and "depth of field" not in kept
    assert "speech bubble" not in kept and "english text" not in kept and "blank speech bubble" in kept    # an emptied bubble is content

    phrases = leave_out_phrases(lists, dict(style, caption_never="Sparkle effect, glow\nlens flare"))
    assert "watermark" in phrases and "halftone" in phrases and phrases[-3:] == ["Sparkle effect", "glow", "lens flare"]
    assert "halftone" not in leave_out_phrases(lists, {"prefill_id": "character"})
    # Word lists saved before the presets existed get them.
    from candycaption.config import save_json
    save_json("wordlists.json", {k: v for k, v in lists.items() if k != "leave_out"})
    assert [p["id"] for p in load_wordlists()["leave_out"]][:2] == ["marks", "labels"]


def test_two_sizes_or_two_lengths_of_one_thing_become_one():
    from candycaption.tagger import arrange, drop_conflicts

    tags = ["1girl", "short hair", "long hair", "large bow", "medium bow", "long sleeves", "short sleeves", "hair bow"]
    # Without scores the first one stays, which is the tagger's own order. Sleeves can be layered, so both stay.
    assert drop_conflicts(tags, set()) == ["1girl", "short hair", "large bow", "long sleeves", "short sleeves", "hair bow"]
    # With scores, the one the tagger was surer of stays, wherever it sits in a hand-edited file.
    assert drop_conflicts(tags, set(), {"long hair": 0.9, "short hair": 0.4, "medium_bow": 0.8, "large bow": 0.5}) == [
        "1girl", "long hair", "medium bow", "long sleeves", "short sleeves", "hair bow"]
    assert drop_conflicts(tags, {"short hair"}, {"long hair": 0.9, "short hair": 0.4})[1] == "short hair"   # a tag you put first is kept
    assert "very long hair" in drop_conflicts(["very long hair", "long hair"], set()) and len(drop_conflicts(["very long hair", "long hair"], set())) == 1
    # Several people can each have their own hair.
    assert drop_conflicts(["2girls", "short hair", "long hair"], set()) == ["2girls", "short hair", "long hair"]
    assert arrange(["short hair", "long hair"], [], []) == ["short hair"]
