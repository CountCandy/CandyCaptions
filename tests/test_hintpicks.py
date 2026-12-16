"""The quick picks under the hint boxes (owner, 15 to 17 December): categories, descriptions and example images."""

import base64
import io

import pytest
from PIL import Image

from candycaption import hintpicks


@pytest.fixture(autouse=True)
def own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDYCAPTION_DATA", str(tmp_path / "data"))


def picture(size=(900, 300), mode="RGB") -> str:
    out = io.BytesIO()
    Image.new(mode, size, (200, 40, 90) if mode == "RGB" else (200, 40, 90, 120)).save(out, "PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def test_the_starting_list_is_the_owners_and_every_tag_has_a_description():
    data = hintpicks.load()
    names = [c["name"] for c in data["categories"]]
    assert names == ["Framing", "Perspective", "How many", "Arms and hands", "Breasts size", "Gaze direction", "Time and location", "Style"]
    by = {c["name"]: c for c in data["categories"]}
    assert not {"face", "eyes", "lips"} & set(by["Framing"]["tags"]) and "medium shot" in by["Perspective"]["tags"]
    assert {"fingernails", "arms at sides", "hand up", "v"} <= set(by["Arms and hands"]["tags"])
    assert "hyper breasts" not in by["Breasts size"]["tags"] and "large breasts" in by["Breasts size"]["tags"]
    assert {"toon (style)", "monochrome", "spot color"} <= set(by["Style"]["tags"])
    assert data["changed"] is False and data["images"] == {}
    missing = [t for c in data["categories"] for t in c["tags"] if not data["notes"].get(hintpicks.key(t))]
    assert missing == []


def test_the_owner_can_change_categories_and_descriptions_and_put_them_back():
    data = hintpicks.save({"categories": [
        {"name": " Hands ", "tags": "V, hand_up, v", "one": "some", "group": "v, hand up, waving"},
        {"name": "Mood", "tags": ["smile", "frown"], "one": "all"},
        {"name": "", "tags": ""}],
        "notes": {"Smile": "  A  happy mouth. ", "v": hintpicks.NOTES["v"]}})
    assert data["categories"] == [{"name": "Hands", "tags": ["V", "hand up"], "one": "some", "group": ["v", "hand up"]},
                                  {"name": "Mood", "tags": ["smile", "frown"], "one": "all", "group": []}]
    assert data["notes"]["smile"] == "A happy mouth." and data["notes"]["v"] == hintpicks.NOTES["v"] and data["changed"] is True
    assert data["notes"]["portrait"] == hintpicks.NOTES["portrait"]            # a tag taken out keeps its text for later
    with pytest.raises(hintpicks.HintPickError):
        hintpicks.save({"categories": [{"name": "A", "tags": "x"}, {"name": "a", "tags": "y"}]})
    with pytest.raises(hintpicks.HintPickError):
        hintpicks.save({"categories": []})
    assert hintpicks.reset()["categories"][0]["name"] == "Framing"


def test_an_example_image_is_kept_in_the_apps_own_folder_and_survives_a_reset():
    data = hintpicks.set_image("Cowboy_Shot", picture())
    file = data["images"]["cowboy shot"]
    path = hintpicks.image_path(file)
    assert path is not None and path.parent == hintpicks.folder()
    with Image.open(path) as kept:
        assert max(kept.size) == hintpicks.IMAGE_SIDE and kept.format == "JPEG"
    assert hintpicks.reset()["images"] == {"cowboy shot": file}
    assert hintpicks.set_image("cowboy shot", picture((50, 50), "RGBA"))["images"]["cowboy shot"] != file and not path.exists()
    assert hintpicks.set_image("cowboy shot", "")["images"] == {}
    assert hintpicks.image_path("../settings.json") is None and hintpicks.image_path("nope.jpg") is None
    with pytest.raises(hintpicks.HintPickError):
        hintpicks.set_image("portrait", "data:image/png;base64,bm90IGFuIGltYWdl")
