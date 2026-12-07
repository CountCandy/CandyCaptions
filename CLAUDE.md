# CandyCaption - Agent Guidelines

## Where the plan lives

This branch family (`recomp`, `recomp-1-…`, `recomp-2-…`) builds the design in the project docs
"Design doc 4" and "Build plan" (5 Dec 2026). Read those before changing anything.

- All work goes on one branch, `recomp-taste-recipes` (pull request #9), as the owner asked on 6 December.
  Merge nothing unless the owner says so.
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
  The one exception is `style.explain` ("How does it differ?"), which sends four images to compare.
- A request holds only its own image's tags, hint and messages. Nothing from another image is ever sent.
  Earlier messages are resent in two places only, each within one image's own chat: the owner's tag notes, which
  continue that image's tag-check chat (step 3), and Sweet Talk (the review chat), which the page keeps while it is open.
- The dataset's known facts (a hint for the whole set) go with every tag check and caption, through each recipe's
  facts line. Changing them marks the tag checks and captions made before out of date.
- Every step runs as a batch: one step over every image before the next step starts.
- One request writes the caption, with the image in front of the model. The caption step returns only the caption,
  and the app does not rewrite it.
- Code checks only flag. They never change a caption.
- Nothing the model decides touches a tag file until the owner has reviewed it.
- Nothing true is deleted on one model's say-so. A tag the model did not place is kept and shown.
- No automatic step goes round twice. A step that fails on an image marks the image; it is not retried in a loop.
- A recipe is data: the prompts, the settings and thinking per step. Caption recipes are for one kind of dataset
  (Style, Character, Concept) or any kind; tag-check recipes are picked in Label Maker. Built-in prompt text lives in
  `prompts/`.
  A test result is tied to the exact recipe it ran with, and the exact request is always available.
- The trigger word is never sent to the model, and the tag check always keeps it.
- A sampling setting the backend ignores (`backends.py`) is never sent and is grayed out in the UI.
  LM Studio's chat endpoint does not list Min P, so it is not sent there; the owner sets it in LM Studio.
- Tests and recipes write nothing into the dataset folder. The app's own data lives in its data folder.
- The files the trainer reads keep their names and form: `picture.txt` holds the tags, comma-separated, and
  `picture_nl.txt` holds the caption. They are the source of truth; the SQLite store only describes them.
- When a hint or a tag changes after a later step has run, the image is marked out of date. Nothing is redone silently.
- Every candy name in the UI shows its plain name next to it. Errors say what is wrong in plain words.
- TagGUI is GPL-3.0: borrow ideas, not code.

## The old design, still in the code

The first version filled in a form of fields and wrote the paragraph from the form. That path keeps working
until build piece 6 removes it, so the app runs at every point. Until then these rules still hold for it:

- Fields are data: prefills carry their own field list and the JSON schema is built from it.
- Nudity handling lives only in prefill text (`prefills.py`). No other module mentions it; a test checks this.
- Review chat covers one image and is discarded on close. Promote-to-rule is the only way information moves
  between images.
- Two features summarize across a dataset, and both are started and approved by the user: the Flavor Profile
  style check, and "Suggest style words" for the caption opening. Neither feeds back into captioning by itself.
- The autopilot (`autopilot.py`) settles a doubt with `Captioner.revise`: one request, one image, no
  conversation. It never fails a finished caption, and it approves with `reviewed = 2`; `1` is a person's.
- The caption opening is added by code in `Captioner.compose`. The model never sees or writes it, and
  comparisons between captions (`Project.body`) leave it out.

New code does not build on the old path. It goes in its own modules (`recipes.py`, `capstep.py`, `trials.py`,
`tagcheck.py`, `checks.py`, `factory.py`, `sorting.py`). The old Candy Factory and Sorting Table screens are gone
(pieces 5 and 6); their backend (`runner.py`, the autopilot, the field form, the `/api/run` and `/api/review` routes)
is removed later in piece 6, after Sweet Talk.

## Frontend

Plain HTML, CSS and JS in `static/`, no build step. `core.js` has the helpers (`h()` builds DOM nodes);
each tab has its own file and registers itself in `App.tabs`.

New screens follow the project doc "Style and layout guide": build controls with the helpers in `core.js`
(`field`, `choice`, `toggle`, `segmented`, `notice`, `chip`, `tag`), use only the fixed values at the top of
`static/style.css`, and check them against the reference page at `/styleguide` in both themes.
