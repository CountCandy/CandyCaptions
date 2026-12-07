import shutil

from PIL import Image

from candycaption.config import data_dir, load_settings
from candycaption.dataset import Project
from candycaption.imaging import has_transparency, prepare_bytes

from conftest import make_image


def checks(project, name, settings):
    image = project.store.image_by_rel(name)
    return {b["check"] for b in project.health(image, settings)}


def test_health_checks(dataset):
    settings = dict(load_settings(), tokenizer_repo="", token_limit=20)
    make_image(dataset / "tiny.png", size=(200, 200), tags="x")
    make_image(dataset / "wide.png", size=(3000, 600), tags="x")
    make_image(dataset / "clear.png", (5, 5, 5), tags="x", mode="RGBA")
    Image.open(dataset / "clear.png").convert("RGBA").resize((900, 900)).save(dataset / "clear.png")
    img = Image.open(dataset / "clear.png")
    img.putpixel((0, 0), (0, 0, 0, 0))
    img.save(dataset / "clear.png")
    sideways = Image.new("RGB", (1200, 800), (9, 80, 160))
    exif = sideways.getexif()
    exif[0x0112] = 6
    sideways.save(dataset / "sideways.jpg", exif=exif)
    shutil.copy(dataset / "plain.png", dataset / "twin.png")
    Image.open(dataset / "unsure.png").resize((500, 500)).save(dataset / "unsure_small.jpg", quality=80)
    Image.open(dataset / "clash.png").save(dataset / "clash.jpg")
    (dataset / "broken.png").write_bytes(b"not an image")
    (dataset / "plain.txt").write_text(", ".join(f"tag_{n}" for n in range(60)))
    (dataset / "plain_nl.txt").write_text("A caption.")

    project = Project(dataset)
    project.scan()
    assert checks(project, "tiny.png", settings) >= {"too_small", "missing_files"}
    assert "extreme_shape" in checks(project, "wide.png", settings)
    assert "transparency" in checks(project, "clear.png", settings)
    assert "sideways" in checks(project, "sideways.jpg", settings)
    assert "exact_duplicate" in checks(project, "twin.png", settings) and "exact_duplicate" in checks(project, "plain.png", settings)
    assert "near_duplicate" in checks(project, "unsure_small.jpg", settings)
    assert "name_clash" in checks(project, "clash.jpg", settings) and "name_clash" in checks(project, "clash.png", settings)
    assert checks(project, "broken.png", settings) == {"unreadable"}
    assert "too_many_tokens" in checks(project, "plain.png", settings)
    assert "missing_files" in checks(project, "sideways.jpg", settings)   # no tags and, now that captioning has begun, no description


def test_missing_description_is_not_flagged_before_captioning_starts(dataset):
    project = Project(dataset)
    project.scan()
    settings = dict(load_settings(), tokenizer_repo="")
    assert "missing_files" not in checks(project, "plain.png", settings)


def test_fixes_keep_a_backup_and_match_what_the_trainer_sees(dataset):
    Image.new("RGBA", (800, 800), (0, 0, 0, 0)).save(dataset / "clear.png")
    sideways = Image.new("RGB", (1200, 800), (9, 80, 160))
    exif = sideways.getexif()
    exif[0x0112] = 6
    sideways.save(dataset / "sideways.jpg", exif=exif)
    project = Project(dataset)
    project.scan()
    settings = dict(load_settings(), tokenizer_repo="")

    # The captioner already sees transparency filled with the background color (white by default).
    seen = Image.open(__import__("io").BytesIO(prepare_bytes(dataset / "clear.png", 512, "#ffffff")))
    assert seen.getpixel((10, 10))[0] > 250

    project.fix(project.store.image_by_rel("clear.png"), "transparency")
    fixed = Image.open(dataset / "clear.png")
    assert not has_transparency(fixed) and fixed.convert("RGB").getpixel((10, 10)) == (255, 255, 255)
    project.fix(project.store.image_by_rel("sideways.jpg"), "sideways")
    assert Image.open(dataset / "sideways.jpg").size == (800, 1200)
    assert checks(project, "clear.png", settings) & {"transparency", "sideways"} == set()
    assert checks(project, "sideways.jpg", settings) & {"transparency", "sideways"} == set()
    backups = data_dir() / "backups" / project.id
    assert has_transparency(Image.open(backups / "clear.png")) and Image.open(backups / "sideways.jpg").size == (1200, 800)


def test_store_lives_outside_the_dataset_folder(dataset):
    project = Project(dataset)
    project.scan()
    before = sorted(p.name for p in dataset.iterdir())
    assert all(not name.endswith((".sqlite", ".json")) for name in before)
    assert project.store.path.is_relative_to(data_dir())


def test_a_dataset_without_any_tag_files_is_not_covered_in_missing_file_badges(tmp_path):
    folder = tmp_path / "tagless"
    folder.mkdir()
    for n in range(3):
        make_image(folder / f"img{n}.png", (n * 60, 90, 120))
    project = Project(folder)
    project.scan()
    settings = dict(load_settings(), tokenizer_repo="")
    (folder / "img0_nl.txt").write_text("A caption.")
    project.refresh_expectations()
    assert "missing_files" not in checks(project, "img0.png", settings)
    assert "missing_files" in checks(project, "img1.png", settings)          # captioning has started; this one has none
    (folder / "img0.txt").write_text("1girl")
    project.refresh_expectations()
    assert "missing_files" in checks(project, "img2.png", settings)


def test_a_store_saved_by_the_first_design_still_opens(dataset):
    """Datasets saved before piece 6 hold the old settings; they are dropped when read, and the rest is kept."""
    project = Project(dataset)
    project.store.set_meta("settings", {"sampling": {"temperature": 0.3}, "preset": "Balanced", "parallel": 4, "auto": {},
                                        "caption_opening": "Kandy.", "trigger": "kandy", "prefill_id": "character"})
    settings = project.store.settings()
    assert settings["trigger"] == "kandy" and settings["prefill_id"] == "character"
    assert not {"sampling", "preset", "parallel", "auto", "caption_opening"} & set(settings)
    project.scan()
