
import httpx
import numpy as np
import pytest
from PIL import Image

from candycaption import server
from candycaption.config import save_settings
from candycaption.tagger import Tagger, TaggerError, get_tagger, split_tags, status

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
    assert tagger.size == 8 and tagger.device == "CPU" and "orange hair" in tagger.names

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


@pytest.fixture
async def api(settings, tmp_path, toy_tagger):
    folder = tmp_path / "to tag"
    folder.mkdir()
    Image.new("RGB", (400, 400), (250, 10, 10)).save(folder / "a red.png")
    Image.new("RGB", (400, 400), (10, 10, 250)).save(folder / "b blue.png")
    make_image(folder / "c mine.png", tags="1girl, mock_wrong, mock_red, kept tag, mock_made_up_swap, outdoors, tree")
    make_image(folder / "d wipe.png", tags="1girl, mock_wipe, hat")
    save_settings(dict(settings, tagger_path=str(toy_tagger)))
    server.state.project = server.state.style_job = server.state.tag_job = None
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
    data = (await api.get("/api/tags")).json()
    assert data["counts"]["tagged"] == 2 and data["tagger"]["ready"] and data["tagger"]["local"]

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


def test_the_dataset_lists_decide_what_leads_and_what_is_left_out():
    from candycaption.tagger import arrange, tag_rules

    ds = {"trigger": "kandrevel", "tags_trigger_first": True, "tags_first": "best quality, Kandrevel", "tags_never": "* hair, blue_eyes, hat"}
    first, never = tag_rules(ds)
    # The dataset's own list comes first, then what the ticked Leave-Out Jars (leave-out presets) add.
    assert first == ["kandrevel", "best quality"] and never[:3] == ["* hair", "blue_eyes", "hat"] and "watermark" in never
    tags = ["1girl", "red hair", "Long_Hair", "blue eyes", "hat", "straw hat", "best quality", "hairband", "kandrevel"]
    # Patterns match whole tags: "* hair" takes the hair tags but not hairband, and "hat" does not take straw hat.
    assert arrange(tags, first, never) == ["kandrevel", "best quality", "1girl", "straw hat", "hairband"]
    assert arrange(["hat"], ["hat"], ["hat"]) == ["hat"]                    # a first tag wins over a never pattern
    assert tag_rules({"trigger": "kandrevel", "tags_trigger_first": False})[0] == []
    off = {"marks": False, "ratings": False, "labels": False, "praise": False}
    assert tag_rules({"trigger": "kandrevel", "tags_trigger_first": False, "leave_out": off}) == ([], [])
    assert arrange(tags, [], []) == tags


async def test_tag_files_follow_the_lists_when_written_or_applied(api):
    folder = api.folder
    await api.put("/api/dataset/settings", json={"trigger": "kandrevel", "tags_never": "red hair, mock_wrong, tree"})
    job = await run_tagger(api, scope="missing")
    assert job["state"] == "done"
    # The tagger's own output: trigger first, the never tag left out.
    assert (folder / "a red.txt").read_text(encoding="utf-8") == "kandrevel, 1girl, ^_^\n"
    # A tag file that was already there is brought in line too.
    assert split_tags((folder / "c mine.txt").read_text(encoding="utf-8"))[:2] == ["kandrevel", "1girl"]
    assert "mock_wrong" not in (folder / "c mine.txt").read_text(encoding="utf-8")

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


async def test_a_replaced_picture_is_tagged_again(api):
    folder = api.folder
    store = server.state.project.store
    await run_tagger(api, scope="missing")
    red = next(i for i in store.images() if i["rel"] == "a red.png")
    assert red["tagging"]["by"]
    # A different picture saved under the same name: its tags describe the old one, so "missing" does it again.
    Image.new("RGB", (400, 400), (10, 10, 250)).save(folder / "a red.png")
    await api.post("/api/dataset/rescan")
    assert (await api.get("/api/tags")).json()["counts"]["replaced"] == 1 and store.image(red["id"])["tagging"] == {"stale": True}
    job = await run_tagger(api, scope="missing")
    assert job["written"] == 1 and (folder / "a red.txt").read_text(encoding="utf-8") == "1girl, blue sky\n"
    assert (await api.get("/api/tags")).json()["counts"]["replaced"] == 0

# -- the caption opening, suggested style words, and checked tags ------------

# -- tag confidence and sorting, as the model is shown them ------------------

async def test_the_larger_pantry_pictures_come_from_a_sharper_copy(api):
    images = (await api.get("/api/dataset")).json()["images"]
    small = await api.get(f"/api/image/{images[0]['id']}")
    large = await api.get(f"/api/image/{images[0]['id']}", params={"size": "preview"})
    assert small.status_code == large.status_code == 200 and small.headers["etag"] != large.headers["etag"]
    import io
    assert max(Image.open(io.BytesIO(small.content)).size) == 360 and max(Image.open(io.BytesIO(large.content)).size) == 400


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


async def test_locked_tag_files_are_never_changed_by_anything_automatic(api):
    folder = api.folder
    mine = (folder / "c mine.txt").read_bytes()
    wipe = (folder / "d wipe.txt").read_bytes()
    await api.put("/api/dataset/settings", json={"tags_locked": True, "trigger": "KountKandy", "tags_never": "kept tag",
                                                 "tags_drop_general": True})
    untouched = lambda: (folder / "c mine.txt").read_bytes() == mine and (folder / "d wipe.txt").read_bytes() == wipe  # noqa: E731

    # Tagging: the two images with no tag file get one, lists and all. Yours are not opened for writing.
    job = await run_tagger(api, scope="missing")
    assert job["state"] == "done" and job["written"] == 2
    assert (folder / "a red.txt").read_text(encoding="utf-8").startswith("KountKandy, 1girl") and untouched()

    # "Tag every image again" changes nothing of yours either, and says why; nor does applying the lists.
    job = await run_tagger(api, scope="all")
    assert job["written"] == 0 and "locked" in job["note"] and untouched()
    refused = await api.post("/api/tagger/apply")
    assert refused.status_code == 409 and "locked" in refused.json()["detail"] and untouched()

    # Recording confidence is allowed: it writes to the app's own data, never to a tag file.
    job = await run_tagger(api, scope="scores")
    assert job["written"] == 2 and untouched()

    # Unlocking brings the automatic steps back.
    await api.put("/api/dataset/settings", json={"tags_locked": False})
    assert (await api.post("/api/tagger/apply")).json()["changed"] >= 1 and not untouched()

