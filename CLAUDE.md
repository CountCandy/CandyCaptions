# CandyCaption - Agent Guidelines

## Where the plan lives

`main` holds the app described in the project doc "Design doc 5" (7 Dec 2026). Read it, and the latest handoff
note, before changing anything. "Design doc 4" is the research record behind it: the hand tests, the prompts as
tested and the answer keys. The build (pull requests #5 to #9) was merged into `main` on 7 December.

- New work goes on a branch off `main`, with one pull request. Merge nothing unless the owner says so.
- The owner is not a programmer. Say which branch, what to click and what to expect, in plain American English.
- Propose no new step or check without saying what test would show it beats the baseline.
- The owner scores results with another model. The app's job in testing is a fair comparison and a clean export.

## Running commands

Always use `uv run`:

```bash
uv run pytest                    # tests; they use the bundled mock model server, no GPU
uv run candycaption serve        # the web GUI on :8200
uv run candycaption mock         # fake OpenAI-style model server on :1234
```

## Rules the code keeps

- The browser never talks to the model server. Every model request goes through `client.py`, holds
  exactly one image and sets `stream` explicitly.
  Two exceptions: `style.explain` ("How does it differ?") sends four images to compare, and step 2 of a
  two-step caption recipe with `step2_image` off sends none (it is given that image's fact sheet in its place).
- A request holds only its own image's tags, hint and messages. Nothing from another image is ever sent.
  Earlier messages are resent in two places only, each within one image's own chat: the owner's tag notes, which
  continue that image's tag-check chat (step 3, and each arm of a tag-check test in Taste Test), and Sweet Talk
  (the review chat), which the page keeps while it is open.
- The dataset hint (stored as `known_facts`: true of every image) goes with every tag check and caption, through
  each recipe's facts line. Changing it marks the tag checks and captions made before out of date.
- Every step runs as a batch: one step over every image before the next step starts.
- A caption recipe is one request with the image in front of the model, or two steps (the default since
  9 December, `recipes.two_step`): step 1 shows the model the image and the hints, never the tags, and it fills
  in a fact sheet; step 2 gives it the image again, first, then the fact sheet, the tags and the hints, and it
  writes the caption (a recipe's `step2_image: false` leaves the image out of step 2).
  The fact sheet is kept per image (the store's `factsheet` column) and goes out of date only with the image, its
  hint, the dataset hint or step 1's own wording; a changed tag or caption prompt reuses it. Either way the
  caption step returns only the caption, and the app does not rewrite it.
- Code checks only flag. They never change a caption. Code does take tags out of a list in two places, both
  shown in the review and put back with one click: the Leave-Out Jars and never-write lists, and, in Hybrid B,
  a general tag that a kept, more specific tag covers (`multitag.collapse`).
- Nothing the model decides touches a tag file until the owner has reviewed it.
- Nothing true is deleted on one model's say-so. A tag the model did not place is kept and shown.
- No automatic step goes round twice. A step that fails on an image marks the image; it is not retried in a loop.
- A recipe is data: the prompts, the settings and thinking per step. Caption recipes are for one kind of dataset
  (Style, Character, Concept) or any kind; tag-check recipes are picked in Label Maker. Built-in prompt text lives in
  `prompts/`.
  A test result is tied to the exact recipe it ran with, and the exact request is always available.
- The trigger word is never sent to the model, and the tag check (and the hybrid audit) always keeps it. One
  exception, off unless the owner ticks it per dataset (`caption_name`): the step that writes the caption is told
  the character's name is the trigger word (`recipes.NAME_LINE`, `factory.run_recipe`), so the captions carry it
  too. The fact sheet step, the tag steps and the own-tags stage are never told. A caption without the exact word
  is flagged by the code checks; the critic and Sweet Talk are told the name is meant.
- A sampling setting the backend ignores (`backends.py`) is never sent and is grayed out in the UI.
  LM Studio's chat endpoint does not list Min P, so it is not sent there; the owner sets it in LM Studio.
- Tests and recipes write nothing into the dataset folder. The app's own data lives in its data folder.
- The files the trainer reads keep their names and form: `picture.txt` holds the tags, comma-separated, and
  `picture_nl.txt` holds the caption. They are the source of truth; the SQLite store only describes them.
- When a hint or a tag changes after a later step has run, the image is marked out of date. Nothing is redone silently.
- Every candy name in the UI shows its plain name next to it. Errors say what is wrong in plain words.
- TagGUI is GPL-3.0: borrow ideas, not code.

## Where the code lives

The first design (a form of fields, prefills, the autopilot, doubt scores and the old run) was removed in build
piece 6, and its leftovers (word categories, store columns, settings, styles) in the sweep after piece 7. Each
step has its own module: `recipes.py` (and `prompts/`), `tagcheck.py`, `capstep.py`, `trials.py`, `checks.py`, `apples.py`,
`factory.py`, `sorting.py` and `sweettalk.py`. Taste Test's tag-check tests are `tagtests.py` and its threshold
lists `thresholds.py`. The tagger is `tagger.py`, Flavor Profile is `style.py` and `similar.py`, and live progress
is `events.py`. A store, settings file or word list saved by the first design still opens: its old parts are
dropped when read (`store.OLD_KEYS`, `config.OLD_KEYS`, `wordlists.load_wordlists`).

Hybrid B (`multitag.py`, prompt `audit_b.txt`) is the default tagging system since 9 December, picked per dataset
(`tag_system`: "hybrid-b" or "classic") beside the tagger plus tag check. Hybrid A was tried beside it and retired
on 9 December; a review or test made with it (`system: "hybrid-a"`) still opens, and a dataset saved with it is
read as Hybrid B. Three PyTorch taggers (the optional `taggers` extra; `install-taggers.bat` on Windows) record
their scores once per image in the store's `multitag` column, and every threshold change is worked out from
those. The result is an ordinary tag-review record (`system: "hybrid-b"`), so the review, tag notes, saving and
Candy Factory are unchanged. The audit prompt is a recipe with step "audit" (`audit-b`, or the owner's copies),
picked per dataset (`audit_recipe_b`); the app adds the candidates, pick-one groups and menus after it and reads
JSON with "remove", "conflicts", "viewpoint", "framing" and "gaze". The rules, from three rounds of tests
(Handoff notes 8 to 10):

- A hint never keeps or drops a tag by itself: a mentioned tag goes to the model.
- A name is kept by code only on one sure tagger, or two with ConvNeXtV2 among them.
- Members of a conflict group are never kept by code; the model's pick replaces the others.
- The audit has its own temperature, thinking room and number of votes (`audit_temperature`, `audit_thinking`,
  `audit_votes` in the `hybrid` settings). The votes are separate requests on one question and `majority`
  decides; they are not retries, so the no-second-round rule stands. Only changed settings are saved.
- Switches in the `hybrid` settings: `gate` (only three votes at `keep_floor` or more skip the model), `rescue`
  (a tag the hint states, outside a negation, becomes a candidate; never kept by code), `gaze_menu`.

Bad Apples (`apples.py`, Taste Test's "Caption check") runs after the captions exist and only flags: method A is
`crosscheck.py` (the caption against its tags, in code), method B a critic model (`critic_model` in the app settings;
the prompt is a recipe with step "critic", `prompts/critic.txt`) that sees the image, the hints and the caption, and
A + B adds the tags to the critic's request. It reads JSON with "ok" and "issues". The critic always runs at
temperature 0.2. Candy Factory's step 7 (`apples.CheckRun`) runs it over the dataset's captions and keeps each
result with its image (the store's `critique` column); a result belongs to the exact caption it read and is out of
date once that text changes. Candy Factory and the Sorting Table show it (a high flag is the "bad apple" reason,
first in the order), and Sweet Talk's first message carries it as possible mistakes, never as facts.

The mass stage in Label Maker puts tags on many images at once, after the check: the owner's mass add
(`/api/tags/mass`) and the model placing the owner's own tags (`owntags.py`; dataset setting `own_tags`, one
"tag: meaning" per line; prompt recipe step "owntags", `prompts/own_tags.txt`; JSON with "present" and "absent";
`audit_votes` requests per image, majority decides). Both are kept in the review record's `mass` part ("you",
"model", "off", "run") and shown in the FROM MASS ADD row; a mass tag the owner takes off an image goes to "off"
and the model does not put it back. A new check keeps `mass`. Typed tags go through `tagcheck.typed_tags`: commas
split, underscores become spaces. Taste Test's "Your own tags" (`owntags.plan`, kind "owntags") runs one request per
seed and changes no review.

Styles (12 December) is a second list in the same stage, kept apart (`owntags.LISTS`): dataset setting `style_tags`
(it starts as the twenty-five tags in `prompts/style_list.txt`), prompt recipe step "styletags" (`prompts/style_tags.txt`,
`style_recipe`), the record's `mass` parts "style" and "style_run", and the STYLES row. The two lists are never in
one request and share one runner, so only one runs at a time. A style the image's list already holds, from the
taggers or anything else, is never added a second time (`tagcheck.mass_add`); the run lists it under "already".
Taste Test's "Own tags and styles" tries either list (`list`: "own" or "style"). The stage has its own thinking
switch (`tag_thinking_mass`; until it is set it follows the audit's).

Style tags in captions (14 December): the caption step is told which of an image's tags are on the dataset's Styles
list (`recipes.STYLE_LINE`, `recipes.styled`, `tagcheck.style_names`), because a caption took its style from the
fact sheet alone. It is to describe the style in its own words and work each style tag's words into that, not list them. Never for a Style recipe. The run keeps them (`styles` in the caption record),
a caption that names none of a tag's words is flagged ("a style tag is not named"), and a caption written before
is out of date ("the style tags to name changed").

Tag tools in the mass stage (14 December): find and replace (`/api/tags/mass`, action "replace",
`tagcheck.replace_tag`: the old tag goes out as a hand edit, the new ones in as mass tags by "you"), and "Collapse
again" (`/api/tags/collapse`, `multitag.collapse_again`): the audit's collapse rule once more on the reviewed list,
asked for by the owner, remembered in the record's `collapsed` part and shown with the collapsed tags; a tag put
back is not collapsed again. Both search boxes take "or" (or "|") between alternatives.

Pantry's hint boxes (and the hint box in the large image view) have quick picks under them (`hintPicks` in `core.js`,
15 December). A click writes the tag as a sentence of its own and a second click takes it out; text typed by hand is
never changed. The categories, each tag's description and the owner's example images are data (`hintpicks.py`,
`/api/hintpicks`), edited in Recipe Box under "Quick picks for hints" (17 December): framing, perspective, how many,
arms and hands, breasts size, gaze direction, time and location, style to start with. A category's `one` says which
picks replace each other ("all", "some" with `group`, or none). Hovering over a pick for a second shows its description
and example image. The app ships descriptions and no images (Danbooru's pictures belong to their artists); the owner's
images are kept in the data folder (`hintpicks/`), never in a dataset or the repository.

"Which images" has a third choice in the tag runs and the caption run (15 December): only the images the model gave
no answer on, most often because it used all its thinking room (`tagcheck.no_answer`: a failed check or audit, or a
lost vote; `factory.todo` scope "failed": the last try has an error). The owner starts it; it is a new run, not a retry loop.

`tagbook.py` offers Danbooru tags for Label Maker's "add a tag by hand" box from `tagdata/danbooru_tags.csv`
(name, category, count; from a1111-sd-webui-tagcomplete, MIT). Prose and tag boxes keep spell checking on.

`tagsystems.py` is Taste Test's comparison: each arm is a system with a prompt. The tests fake the taggers; the
real ones cannot be downloaded or run in a cloud session.

Flavor Profile is the one feature that summarizes across a dataset. The owner starts it and approves what it finds,
and it feeds nothing into the tags or captions by itself.

## Frontend

Plain HTML, CSS and JS in `static/`, no build step. `core.js` has the helpers (`h()` builds DOM nodes);
each tab has its own file and registers itself in `App.tabs`.

New screens follow the project doc "Style and layout guide": build controls with the helpers in `core.js`
(`field`, `choice`, `toggle`, `segmented`, `notice`, `chip`, `tag`), use only the fixed values at the top of
`static/style.css`, and check them against the reference page at `/styleguide` in both themes.
