from candycaption.cli import main
from candycaption.config import save_settings


def test_cli_runs_the_same_steps_as_the_web_gui(dataset, settings, capsys):
    save_settings(dict(settings, model=""))
    assert main(["caption", str(dataset)]) == 2                       # no model chosen
    args = ["caption", str(dataset), "--backend", "llamacpp", "--base-url", settings["base_url"], "--model", "mock-captioner"]
    assert main(args + ["--kind", "character", "--recipe", "nope"]) == 2
    assert "No caption recipe called nope" in capsys.readouterr().err
    # Concept's default needs your concept first, and says so.
    assert main(args + ["--kind", "concept"]) == 2
    assert "needs your concept" in capsys.readouterr().err
    assert main(args + ["--kind", "character", "--recipe", "writing-v2"]) == 0
    out = capsys.readouterr().out
    assert "Writing prompt v2" in out and "3 captions written." in out
    assert not (dataset / "plain_nl.txt").exists()                    # kept in the app until saved

    assert main(args + ["--save"]) == 2                               # nothing left to write
    assert "up to date" in capsys.readouterr().err
    assert main(args + ["--all", "--save"]) == 0
    assert "Saved 3 caption files" in capsys.readouterr().out and (dataset / "plain_nl.txt").exists()

    assert main(["health", str(dataset)]) == 0
    assert "3 images checked" in capsys.readouterr().out
    assert main(["review", str(dataset)]) == 0
    assert "worth a look" in capsys.readouterr().out
    assert main(["health", str(dataset / "nope")]) == 2
