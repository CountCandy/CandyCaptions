"""Command-line mode. It runs the same steps as the web GUI.

    candycaption caption <folder> --model gemma-4-31b --kind character [--recipe writing-v2] [--all] [--save]
    candycaption health <folder>
    candycaption review <folder>
    candycaption serve
    candycaption mock
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from .backends import BACKENDS, profile
from .config import load_settings
from .dataset import HEALTH_CHECKS, Project


def _connection(args: argparse.Namespace) -> dict[str, Any]:
    """Saved settings from the GUI, overridden by anything given on the command line."""
    settings = load_settings()
    if args.backend:
        if args.backend != settings["backend"]:
            settings["caps"] = {}
        settings["backend"] = args.backend
        if not args.base_url:
            settings["base_url"] = profile(args.backend)["default_url"]
    if args.base_url:
        if args.base_url != settings["base_url"]:
            settings["caps"] = {}
        settings["base_url"] = args.base_url
    for key in ("api_key", "model"):
        if getattr(args, key, None):
            settings[key] = getattr(args, key)
    return settings


async def _caption(args: argparse.Namespace) -> int:
    """Candy Factory (Run), step 5: write the captions with the reviewed tags and hints, then, with --save,
    step 8: write them into the _nl.txt files. The tag check and its review are done in the web GUI first."""
    from . import factory, recipes
    from .wordlists import leave_out_phrases, load_wordlists

    settings = _connection(args)
    if not settings.get("model"):
        print("No model is chosen. Pass --model, or pick one in the web GUI first.", file=sys.stderr)
        return 2
    project = Project(args.folder)
    project.scan()
    ds = project.store.settings()
    if args.kind:
        ds["prefill_id"] = args.kind
    if args.recipe is not None:
        if args.recipe and not any(r["id"] == args.recipe and r["step"] == "caption" for r in recipes.load_recipes()):
            names = ", ".join(r["id"] for r in recipes.load_recipes() if r["step"] == "caption")
            print(f"No caption recipe called {args.recipe}. Choose from: {names}", file=sys.stderr)
            return 2
        ds["caption_recipe"] = args.recipe
    project.store.save_settings(ds)
    recipe = factory.caption_recipe(ds)

    def show(event: dict[str, Any]) -> None:
        if event["type"] == "factory_progress" and event["state"] == "running" and not event["in_flight"] and event["done"]:
            print(f"  {event['done']}/{event['total']} written")

    run = factory.CaptionRun(project, settings, show)
    images = factory.todo(project, "all" if args.all else "new")
    print(f"Captioning {len(images)} images in {project.folder} with {settings['model']} ({recipe['name']})")
    try:
        run.start(images, recipe)
        await run.wait()
    except factory.FactoryError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (KeyboardInterrupt, asyncio.CancelledError):
        run.stop()
        await run.wait()
    print(run.message)
    if args.save:
        result = factory.save_files(project)
        print(f"Saved {result['captions']} caption files and {result['tags']['saved']} tag files.")
        for why, names in result["skipped"].items():
            if names:
                print(f"  left alone, {why}: {', '.join(names)}")
    flagged = [r for r in factory.rows(project, leave_out_phrases(load_wordlists(), ds)) if r["flags"]]
    if flagged:
        print(f"{len(flagged)} caption{'s' if len(flagged) != 1 else ''} flagged by the code checks; see `candycaption review`.")
    return 0 if run.state == "done" and not run.failed else 1


def _health(args: argparse.Namespace) -> int:
    project = Project(args.folder)
    settings = load_settings()
    images = project.scan()
    problems = 0
    for image in images:
        for badge in project.health(image, settings):
            problems += 1
            plain, candy, _ = HEALTH_CHECKS[badge["check"]]
            print(f"{image['rel']}: {plain} ({candy}): {badge['detail']}")
    print(f"{len(images)} images checked, {problems} problem{'s' if problems != 1 else ''} found.")
    return 0


def _review(args: argparse.Namespace) -> int:
    """The Sorting Table (Review) in text: the captions worth a look first, each with why."""
    from . import sorting
    from .wordlists import leave_out_phrases, load_wordlists

    project = Project(args.folder)
    table = [r for r in sorting.rows(project, leave_out_phrases(load_wordlists(), project.store.settings()))
             if not r["looked"] and set(r["reasons"]) - {"no hint"}]
    for row in table[: args.limit]:
        print(f"{row['rel']}  ({', '.join(row['reasons'])})")
        if row["flag_line"]:
            print(f"    {row['flag_line']}")
        for flag in row["flags"]:
            print(f"    \"{flag['sentence']}\"")
        if row["stale"]:
            print(f"    out of date: {row['stale']}")
        if row["error"]:
            print(f"    {row['error']}")
    print(f"{len(table)} caption{'s' if len(table) != 1 else ''} worth a look.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="candycaption", description="Caption a LoRA dataset and review the captions worth a look.")
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("caption", help="caption every image in a folder")
    cap.add_argument("folder")
    cap.add_argument("--backend", choices=list(BACKENDS))
    cap.add_argument("--base-url")
    cap.add_argument("--api-key")
    cap.add_argument("--model")
    cap.add_argument("--kind", choices=["style", "character", "concept"], help="the kind of dataset; picks its default recipe")
    cap.add_argument("--recipe", help="a caption recipe's id from Recipe Box, such as writing-v2 ("" for the kind's default)")
    cap.add_argument("--all", action="store_true", help="write every caption again, not only the new, failed or out-of-date ones")
    cap.add_argument("--save", action="store_true", help="then write the captions and reviewed tags into the files")

    health = sub.add_parser("health", help="run the dataset health checks")
    health.add_argument("folder")

    review = sub.add_parser("review", help="list the captions most likely to be wrong")
    review.add_argument("folder")
    review.add_argument("--limit", type=int, default=50)

    serve = sub.add_parser("serve", help="start the web GUI")
    serve.add_argument("--port", type=int, default=8200)

    mock = sub.add_parser("mock", help="start the fake model server, for trying the app without a GPU")
    mock.add_argument("--port", type=int, default=1234)
    mock.add_argument("--delay", type=float, default=1.5, help="seconds each reply takes")
    mock.add_argument("--lmstudio", action="store_true", help="behave like LM Studio: token probabilities only on /v1/responses")

    args = parser.parse_args(argv)
    try:
        if args.command == "caption":
            return asyncio.run(_caption(args))
        if args.command == "health":
            return _health(args)
        if args.command == "review":
            return _review(args)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    import uvicorn

    if args.command == "serve":
        uvicorn.run("candycaption.server:app", host="127.0.0.1", port=args.port)
    else:
        from .mock_server import create_app

        uvicorn.run(create_app(delay=args.delay, chat_logprobs=not args.lmstudio), host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
