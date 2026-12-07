import httpx
import pytest

from candycaption import server
from candycaption.config import load_settings, save_settings

from conftest import make_image


@pytest.fixture
async def api(settings, dataset):
    save_settings(settings)
    server.state.project = None
    server.state.factory = None
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
        opened = await client.post("/api/dataset/open", json={"path": str(dataset)})
        assert opened.status_code == 200 and len(opened.json()["images"]) == 3
        yield client
    if server.state.project:
        server.state.project.store.close()


async def run_batch(api, save=True, **body):
    """Candy Factory: write the captions, then save them to the files."""
    await api.put("/api/factory/settings", json={"recipe": "writing-v2"})
    assert (await api.post("/api/factory/start", json=body)).status_code == 200
    await server.state.factory.wait()
    if save:
        assert (await api.post("/api/factory/save", json={})).status_code == 200
    return (await api.get("/api/factory/status")).json()["job"]


async def test_connect_test_stores_what_the_server_supports(api):
    result = (await api.post("/api/connect/test")).json()
    assert result["ok"] and result["caps"]["tested"] and result["caps"]["chat_logprobs"]
    assert load_settings()["caps"]["chat_logprobs"] is True
    # Pointing at another server forgets what the old one supported.
    changed = (await api.put("/api/settings", json={"base_url": "http://localhost:1/v1"})).json()
    assert changed["caps"]["tested"] is False


async def test_plain_errors_without_a_dataset_or_model(api):
    server.state.project = None
    response = await api.get("/api/sorting")
    assert response.status_code == 409 and "Point me at a folder" in response.json()["detail"]
    assert (await api.post("/api/dataset/open", json={"path": "/no/such/folder"})).status_code == 404


async def test_folder_picker_opens_at_the_start_folder(api, dataset):
    assert (await api.get("/api/browse")).json()["path"] == ""
    saved = (await api.put("/api/settings", json={"start_folder": str(dataset.parent)})).json()
    assert saved["settings"]["start_folder"] == str(dataset.parent)
    opened = (await api.get("/api/browse")).json()
    assert opened["path"] == str(dataset.parent) and "dataset" in [f["name"] for f in opened["folders"]]
    assert (await api.get("/api/browse", params={"roots": "true"})).json()["path"] == ""      # the drive list is still reachable
    await api.put("/api/settings", json={"start_folder": "/no/longer/there"})
    assert (await api.get("/api/browse")).json()["path"] == ""


async def test_lists_sort_by_name_in_natural_order(api, dataset):
    for name in ("ta (2).png", "ta (16).png", "ta (10).png"):
        make_image(dataset / name, (5, 90, 200), tags="1girl")
    await api.post("/api/dataset/rescan")
    names = [i["rel"] for i in (await api.get("/api/dataset")).json()["images"]]
    assert [n for n in names if n.startswith("ta")] == ["ta (2).png", "ta (10).png", "ta (16).png"]
    await run_batch(api)
    by_name = [r["rel"] for r in (await api.get("/api/sorting", params={"order": "name"})).json()["rows"]]
    assert by_name == ["clash.png", "plain.png", "ta (2).png", "ta (10).png", "ta (16).png", "unsure.png"]


async def test_an_image_replaced_under_the_same_name_starts_fresh(api, dataset, tmp_path):
    await run_batch(api)
    store = server.state.project.store
    old = store.image_by_rel("plain.png")
    assert old["captionrun"]
    await api.post("/api/test/pin", json={"id": old["id"], "pinned": True})
    old_caption = (dataset / "plain_nl.txt").read_text()
    old_thumb = await api.get(f"/api/image/{old['id']}")
    assert (await api.get(f"/api/image/{old['id']}", headers={"If-None-Match": old_thumb.headers["etag"]})).status_code == 304

    make_image(dataset / "plain.png", (10, 200, 240), size=(700, 1100))        # a new picture, same name
    data = (await api.post("/api/dataset/rescan")).json()
    fresh = store.image_by_rel("plain.png")
    assert fresh["id"] == old["id"] and not fresh["note"] and not fresh["captionrun"] and not fresh["tagcheck"]
    assert (fresh["width"], fresh["height"]) == (700, 1100) and old["id"] not in store.testset()
    badge = next(i for i in data["images"] if i["rel"] == "plain.png")["health"]
    assert "stale_caption" in [b["check"] for b in badge]
    new_thumb = await api.get(f"/api/image/{old['id']}", headers={"If-None-Match": old_thumb.headers["etag"]})
    assert new_thumb.status_code == 200 and new_thumb.content != old_thumb.content      # the browser gets the new picture

    # Candy Factory writes it again (it has no caption from the run now), and saving keeps the old one in history.
    await api.put(f"/api/image/{old['id']}/note", json={"text": "A blue picture."})
    status = await run_batch(api)
    assert status["done"] == 1
    assert store.history(old["id"])[0]["old"] == old_caption.strip()
    after = (await api.get("/api/dataset")).json()
    assert "stale_caption" not in [b["check"] for i in after["images"] if i["rel"] == "plain.png" for b in i["health"]]

    # Another folder with the same file names never shows this folder's pictures.
    other = tmp_path / "other"
    other.mkdir()
    make_image(other / "clash.png", (250, 250, 0))
    make_image(other / "plain.png", (0, 0, 0))
    await api.post("/api/dataset/open", json={"path": str(other)})
    there = await api.get("/api/image/1", headers={"If-None-Match": new_thumb.headers["etag"]})
    assert there.status_code == 200 and there.headers["etag"] != new_thumb.headers["etag"]


async def test_recent_folders_keep_the_last_five(api, tmp_path):
    for n in range(7):
        folder = tmp_path / f"set{n}"
        folder.mkdir()
        make_image(folder / "a.png")
        recent = (await api.post("/api/dataset/open", json={"path": str(folder)})).json()["recent"]
    assert len(recent) == 5 and recent[0].endswith("set6")


async def test_picture_addresses_differ_between_datasets_and_file_versions(api, dataset, tmp_path):
    first = (await api.get("/api/dataset")).json()
    other = tmp_path / "other"
    other.mkdir()
    make_image(other / "plain.png", (0, 0, 0))
    second = (await api.post("/api/dataset/open", json={"path": str(other)})).json()
    assert first["id"] != second["id"] and first["images"][0]["id"] == second["images"][0]["id"] == 1
    before = second["images"][0]["v"]
    make_image(other / "plain.png", (9, 9, 9), size=(640, 640))
    assert (await api.post("/api/dataset/rescan")).json()["images"][0]["v"] != before


async def test_the_hint_is_saved_tidy_and_reaches_the_model(api, dataset, mock_url):
    images = (await api.get("/api/dataset")).json()["images"]
    target = next(i for i in images if i["rel"] == "plain.png")
    saved = (await api.put(f"/api/image/{target['id']}/note", json={"text": "An elf girl sits on a  tree stump."})).json()
    assert saved["note"] == "An elf girl sits on a tree stump."
    shown = (await api.post("/api/trials/request", json={"id": target["id"], "recipe": "writing-v2", "hints": True})).json()
    assert shown["message"].endswith("Note from the owner: An elf girl sits on a tree stump.")
    hidden = (await api.post("/api/trials/request", json={"id": target["id"], "recipe": "writing-v2", "hints": False})).json()
    assert "elf girl" not in hidden["message"]


async def test_the_page_always_loads_its_current_scripts(api):
    page = await api.get("/")
    version = (await api.get("/health")).json()["page_version"]
    assert page.headers["cache-control"] == "no-store"
    assert f'/static/core.js?v={version}"' in page.text and f'/static/style.css?v={version}"' in page.text
    assert page.text.count(f"?v={version}") == 11          # ten scripts and the stylesheet
    script = await api.get("/static/labels.js")
    assert script.headers["cache-control"] == "no-cache" and "hintBox" in script.text
    assert "bench.js" not in page.text                     # the old test bench is gone
    # The style and layout reference loads the same stylesheet and helpers as the app.
    reference = await api.get("/styleguide")
    assert reference.status_code == 200 and f'/static/style.css?v={version}"' in reference.text
    assert f'/static/core.js?v={version}"' in reference.text and 'data-theme="dark"' in reference.text
    # The tabs in design doc 4's order, left to right, with Recipe Box (Prompts) at the far right.
    order = [page.text.index(f'data-tab="{tab}"') for tab in ("connect", "dataset", "style", "labels", "bench", "run", "review", "recipes")]
    assert order == sorted(order)


async def test_hint_with_braces_and_quotes_is_sent_as_written(api, dataset, mock_url):
    images = (await api.get("/api/dataset")).json()["images"]
    hint = 'The sign reads "{OPEN}" and 100% of it is {visible}.'
    await api.put(f"/api/image/{images[0]['id']}/note", json={"text": hint})
    requests = mock_url[1].state.mock["requests"]
    requests.clear()
    status = await run_batch(api, save=False, ids=[images[0]["id"]])
    assert status["done"] == 1 and status["failed"] == 0
    assert hint in requests[0]["body"]["messages"][1]["content"][1]["text"]


