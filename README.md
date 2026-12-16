# CandyCaption 🍬

CandyCaption is a local web app that prepares a LoRA dataset's tags and captions through any
OpenAI-compatible model server. Three taggers and a model audit make each tag list, which you review. A vision
model then writes one caption per image from the image, a fact sheet it filled in first, the reviewed tags and
your hints. Last, a caption check (code, plus a second model from another family) points at the captions with a
factual mistake, so you read those and not all of them. It is built first for MOSS-Image LoRAs (style, character
and concept) trained with BluFlow-Trainer. Images only ever go to the model server you connect, normally on the
same PC.

**The stack it was tuned with** (18 benchmark images, scored by another model): Hybrid B tagging with the prompt
"Audit B, strict on hidden things"; the "Style, two-step" caption recipe on Gemma 4 31B; and the caption check's
method A + B with a Qwen 27B vision model as the critic.

For every image it writes `<image>_nl.txt` next to the image and its tag file `<image>.txt`, which is the
layout BluFlow reads. Remember `caption_mode = "mixed"` in BluFlow's `[dataset.caption]`, or it trains on
tags only.

## What you need

- Windows 11 or Linux with an NVIDIA GPU. CandyCaption itself is light; the GPU is for the model server.
- [Git](https://git-scm.com/downloads), to download and update the app.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python (3.11 or newer) and
  the app's dependencies by itself.
- A model server with a vision model. These instructions use [LM Studio](https://lmstudio.ai/download).
  Unsloth Studio, llama.cpp server and vLLM work too.

CandyCaption does not load or host models. The model server does that.

## Install

Open a terminal (PowerShell on Windows) in the folder where you want the app to live:

```
git clone https://github.com/CountCandy/CandyCaptions.git
cd CandyCaptions
uv sync
```

`git clone` downloads the app into a new `CandyCaptions` folder. `uv sync` installs its dependencies into
a `.venv` folder inside it; the first time takes a minute.

## Download the models

The design targets a 96 GB card, which fits a captioner and a separate Taste Tester at 8-bit with room for
parallel requests. On a smaller card, use one model for both jobs or pick a smaller quantization.

| Role | Model | LM Studio key |
| --- | --- | --- |
| Captioner | Gemma 4 31B, the family MOSS-Image's own captions came from | `google/gemma-4-31b` |
| Taste Tester (optional) | Qwen3.5-27B, a different family so it does not share Gemma's blind spots | `qwen/qwen3.5-27b` |
| Caption critic (optional) | The same second model does well here: it checks Gemma's captions against the image | `qwen/qwen3.5-27b` |

The Taste Tester only answers Flavor Profile's style questions. Check on the model's LM Studio page that it accepts images; each question sends it one.

1. Install LM Studio and open it once. That also installs its command-line tool, `lms`.
2. Download the models. Either search for them in LM Studio's Discover tab and pick the 8-bit (Q8) file,
   or use the terminal, which lists the quantizations to choose from:

   ```
   lms get google/gemma-4-31b --always-show-download-options
   lms get qwen/qwen3.5-27b --always-show-download-options
   ```

3. Load them. The identifier is the name CandyCaption will show in its model dropdowns:

   ```
   lms load google/gemma-4-31b --identifier captioner --gpu max --context-length 16384
   lms load qwen/qwen3.5-27b --identifier taste-tester --gpu max --context-length 16384
   ```

   You can also load them in the app. `lms ls` lists what is on disk and `lms ps` what is loaded.
4. In LM Studio's settings for each loaded model, set **Max Concurrent Predictions** to the Batch Size
   you plan to use in CandyCaption (4 is the default for both). Leave thinking off there unless you want
   it; see [Thinking](#thinking) below.
5. Start the server: `lms server start`, or the Developer tab in the app. It listens on
   http://localhost:1234/v1. If you paste the address without `/v1` into CandyCaption, it adds it.

The context length has to hold one image, the instructions and the reply for every request in flight.
`scripts/probe_lmstudio.py` (below) measures what one image costs and whether LM Studio splits the context
between parallel requests, so treat 16384 as a starting point.

## Run

- **Windows:** double-click `run.bat`. The page opens at http://localhost:8200 once the app is up.
- **Linux:** `./run.sh`

The tabs are numbered in working order, and a line under the tab bar says what the open one is for. In
the Candy Shop tab, press **Test connection** before the first run: it sends one tiny image and records
what your server supports.

| Tab | Plain name | What you do there |
| --- | --- | --- |
| Candy Shop | 1 · Connect | Pick the backend and the Captioner (and, for Flavor Profile, a Taste Tester; for the caption check, a **Caption critic**), then Test connection. Set **Requests at once** and the **Model settings** (temperature and the rest) every step uses. Also the token counter (Wrapper Size) and the finish sound (Gumdrop Bell). |
| Pantry | 2 · Images | Open a folder. Health checks (Freshness Check) run at once. Write the **dataset hint** (what is true of every image; it is also in Label Maker and Candy Factory), and a hint for any image the model is likely to misread. |
| Flavor Profile | 3 · Style check | For style datasets: the images that do not fit the rest of the set, and pairs of images or captions that are too alike. |
| Label Maker | 4 · Tags | Tag the images, let the model check each list, review every image's tags and write tag notes where it went wrong, then save the reviewed tags to the tag files. Also the Leave-Out Jars and the dataset's tag lists. The "add a tag by hand" box offers Danbooru tags as you type and is spell checked. |
| Taste Test | 5 · Test bench | Four kinds of test, each exported for scoring. **Tagging systems:** arms of a system plus its prompt (Hybrid B, Classic; the same system twice compares two prompts) on the same images, with the tags only one system kept marked, what each removed, added and left out, and the seconds. **Captions:** caption recipes side by side on the same images, tags and seeds. **Tag check:** tag-check prompts with their thinking side by side, your tag notes replayed in every arm (the thinking test is both on against both off). **Tagger thresholds:** each image's tags at 35 to 75% (characters 50 to 80%), from one tagger run. Arms that differ in more than one thing are named. Pin images to the Sampler Box to test on a few. The code checks mark sentences with banned words (the Leave-Out Jars), hedges ("appears to", "seems") or a body part's own left or right; they only flag, and quoted text is skipped. |
| Candy Factory | 6 · Run | The whole folder, step after step: where the hints, tags, tag check and your review stand; then the captions (step 5), with pause, resume and cancel; the code checks (step 6); **Bad Apples**, the caption check (step 7), which flags the captions with a factual mistake; and **Save to the files** (step 8). Captions are kept in the app until you save them. |
| Sorting Table | 7 · Review | Optional. Every caption as a plain paragraph, the ones worth a look first: bad apples (the caption check's high flags), then flagged by the code checks, failed, cut off, out of date, then no hint. The words the critic quoted are marked in the caption; click a quote to open the editor with those words selected. Edit a caption (straight into its `_nl.txt`, the old text in history), mark it as looked at, add a hint, write it again, or use **Sweet Talk** (the review chat), which is told what the caption check found. |
| Recipe Box | 8 · Prompts | The recipes: one per version of the prompts, with thinking, grouped as the tag check (used in Label Maker), Style, Character, Concept and any kind. Each group has a default. Every recipe can be edited and reset. "Test in Taste Test" ticks a caption recipe there; "Use in Label Maker" picks a tag check. The Leave-Out Jars, each with the tags and caption words it keeps out, and the word lists are at the bottom. |

Lists are in file-name order everywhere, with numbers read as numbers, so `ta (2)` comes before `ta (16)`.
Click any picture to see it large.

### Label Maker: tag files

BluFlow pairs each image with a tag file of the same name (`ta (1).png` with `ta (1).txt`), a comma-separated
list of Danbooru-style tags. CandyCaption trains on **both the tags and the captions**, so the tags are worth
getting right, and they also help the model write the caption. Everything about tags is in **Label Maker (Tags)**.

1. **The tagger** reads each image and writes its tag file. It is a small classifier (WD EVA02 Large v3 by
   default) that runs inside CandyCaption, not on your model server. It is downloaded once, about 1.3 GB, into
   the app's `data` folder the first time you tag. How sure it must be is set under **Settings** on that card.
2. **The tag check:** the model looks at each image with its tag list, its hint and the dataset hint,
   and answers with four lines: KEEP, REMOVE, ADD and UNSURE. The prompt is picked from Recipe Box (Prompts);
   Prompt C is the default. Code settles each reply: a tag the model did not place is kept and shown, and a reply
   that is not the four lines keeps every tag and marks the image. **Nothing the model decides touches a tag file.**
3. **Your review:** every image's four fields side by side. Click a tag to take it out or put it back, add one by
   hand, or write **tag notes** in plain words under the hint. **Review and adjust tags** sends every image's tag
   notes at once, each to that image's own chat, and shows what each reply changed.
4. **Save to the tag files** writes the reviewed lists into `picture.txt`, keeping the old files in history.

**The trigger word** is set here too, under "This dataset's own lists". It leads every tag file, and it is never
sent to the model, in the tag check or the caption step, so the model cannot remove it. Changing it can change
it in every tag file and tag review at once.

**The Leave-Out Jars** are ready-made lists of tags to keep out of the tag files (and words the code checks flag
in captions), ticked per dataset. What each jar holds is edited in Recipe Box (Prompts). The dataset's own lists:

- **Put the trigger word first**, with any other tags you always want in front. BluFlow can hold the first
  tags in place while it shuffles the rest (`shuffle_keep_first_n`).
- **Tags never to write.** `*` stands for anything: `* hair, * eyes` drops every hair and eye tag.
- **Drop the plain tag when a specific one is there** leaves out `dress` next to `blue dress`.
- **Apply the jars and lists to the tag files** brings existing files in line after you change a list.

If a dataset comes with tags you trust, tick **Lock the tag files that are already here**. A tag file that
exists is then never changed by anything automatic: the tagger or the lists. Your own saves still go through.

The tagger uses the graphics card (about 2 GB of video memory). If the card cannot be used it falls back to the
CPU by itself and says so; Candy Shop has the setting to keep it on the CPU, and a local tagger folder for
offline use.

### Hybrid B: three taggers and a model audit

Label Maker has two ways to make the tag lists. The **Tagging system** switch at the top of the tab picks one
for the dataset: **Hybrid B**, which a new dataset starts with, or **Classic** (the two steps above). A second
hybrid, Hybrid A, was tried beside it and retired on 9 December after three rounds of tests; reviews and tests
made with it still open.

Hybrid B runs three taggers on every image (PixAI Tagger v1.0, WD EVA02 2026 Canary, and AnimeTimm
ConvNeXtV2-Huge dbv4) and records how sure each one is of each tag. That reading happens once per image; any
change to the thresholds is worked out from it.

A tag only one tagger gave weakly is dropped by code (never hands, held things, the camera or scenes). The rest
of what the taggers did not surely agree on goes to the model in one request with the image.

How it sorts and audits (changed over three rounds of tests, 8 December):

- The model also picks the viewpoint and the framing from fixed menus. "straight-on" is left out when the list
  already has a tilt such as "from below".
- A character name is kept by code only when one tagger is at least 80% sure, or two name it and ConvNeXtV2
  is one of them. A series name needs PixAI at 80%. The rest go to the model.
- Tags that cannot all be true (two eye colors on a solo image, two series) are never kept by code. The model
  picks, and its pick replaces the others.
- Gaze tags such as "looking at viewer" go to the model unless all three taggers vote for them.
- The model is told to be strict with tags only one tagger gave: they are removed unless it can confirm them.
- The audit has its own temperature and thinking room, set in the hybrid card (0.3 and 8192 tokens to start
  with: at 4096, dense images used all the room thinking and lost votes; Label Maker now says when a vote is
  lost). Captions and the Classic tag check keep Candy Shop's settings (temperature 0.3, thinking room 8192).

Added after round 3 (each can be switched off in the hybrid card, to test with and without it):

- **Only sure agreement skips the model.** A tag is kept without the model only when all three taggers vote for
  it and each is at least 45% sure. Other agreed tags are sent, and kept unless the image contradicts them.
- **Hint rescue.** A tag your hint states that no tagger was sure of is sent to the model as a candidate. What
  follows "not", "no" or "without" is left out. It is never kept by code.
- **Gaze menu.** The gaze is picked from a fixed menu, like the viewpoint and the framing.
- **Three votes.** The audit is asked three times and a tag is removed only when two replies say so.
- A tag your hint mentions is always sent to the model, with the hint. Code never keeps or drops it by itself,
  because "not wings" mentions wings.
- The audit prompt is a recipe. Pick it per system in Label Maker, edit or duplicate it in Recipe Box.

- **Parent and child tags.** After the audit, code drops a general tag that a kept, more specific tag covers:
  "apron" under "maid apron", "grey vest" and "sweater vest" under "grey sweater vest". A tag that says what is
  done with a thing ("holding wand") never drops the thing. Pairs with different words, such as
  "sweater vest -> sweater" or "fox ears -> animal ears", come from a list you can edit in the hybrid card.
  Each dropped tag is shown with the removed ones and one click puts it back.
- Artists and ratings are not kept. The "Ratings" Leave-Out Jar also keeps rating tags out for Classic.

Your hints and the dataset hint are sent as true, the trigger word is never sent, and the "never write" lists
apply. The result lands in the same review as Classic: click tags, write tag
notes, save to the tag files. Hover over a tag to see why it is where it is and what each tagger gave it. Nothing
is written to a tag file until you save. To compare the systems on the same images, use **Taste Test, "Tagging
systems"**.

**Install.** The three taggers need PyTorch, which is not installed by default (a few GB). On Windows,
double-click `install-taggers.bat` in the app folder, or run it in the terminal. It runs
`uv sync --extra taggers` and then swaps in the PyTorch build that can use an NVIDIA card. Once you use
Hybrid B, run it **instead of** `uv sync` after each update, because a plain `uv sync` takes PyTorch out again.
On Linux, `uv sync --extra taggers` is enough.

**Downloads.** Each tagger downloads the first time it runs (about 5 GB together) into `data/taggers`.
ConvNeXtV2 asks for a free Hugging Face login first: open
[its page](https://huggingface.co/animetimm/convnextv2_huge.dbv4-full), log in and agree to its terms, make an
access token (Settings, Access Tokens, type Read), and paste it into Candy Shop, Advanced, "Hugging Face
token". Its weights are GPL-3.0; the app downloads them and does not include them. PixAI's tagger runs its own
loading code from its Hugging Face page, which is how its makers publish it.

### Two-step captions

Since 9 December the default caption recipes ("Style, two-step" and the same for Character and Concept) send
two requests for each image, each as a batch over the whole folder:

1. **The fact sheet.** The model sees the image, the dataset hint and the image's hint, and no tags. It fills
   in nine labeled lines: color mode, style and medium, framing and crop, subject, clothing, pose and hands,
   background and props, text, and drawn effects.
2. **The caption.** The model gets the image again, first, then the fact sheet, the reviewed tags and the
   hints, and writes the caption. Your hints always win. Where the fact sheet and the tags disagree, or a tag
   names something the fact sheet missed, the model looks at the image to settle it. (A recipe can switch the
   image off in step 2, with "Step 2 sees the image too" in Recipe Box, to compare the two ways.)

The fact sheet is kept for each image and shown under its caption in Candy Factory. It is made again only when
the image, its hint, the dataset hint or the fact sheet prompt changes; a changed tag or caption prompt reuses
it. The one-request recipes ("Style", "Character", "Concept", "Writing prompt v2") are still in Recipe Box, and
Taste Test can run both kinds side by side. Any recipe becomes two-step when its "Fact sheet prompt" is filled
in, and one request again when that box is emptied.

The code checks also flag slips in form: a raw tag with an underscore, a rating code, a line break or a literal
"\n", and a double space. The word "signature" is not flagged when the image's hint speaks of one.

### Bad Apples: finding the captions with mistakes

**Candy Factory, step 7** runs after the captions are written and flags the ones worth reading first. Three
methods; A + B is the default, and in the owner's tests it flagged only captions with real mistakes:

- **A: cross-checks.** Code compares each caption with its tags. High flags: gaze, framing, eye color and hair
  color (the last three on single-character images only). Low flags: clothing color, two or more things all
  three taggers saw that the caption never names, and a caption far shorter than the rest. A flag means the
  caption and a tag disagree; either may be the mistake. No model is asked.
- **B: critic.** A second model sees the image, your hints and the caption, no tags, and lists what the image
  contradicts, as JSON: color, something that is not there, crop, gaze, text, a count. It never rewrites. Pick
  it under **Caption critic** in Candy Shop; a model from another family than the captioner is the point, since
  a model tends to agree with its own misreadings. Its prompt is the "Caption critic" recipe in Recipe Box. It
  always runs at temperature 0.2.
- **A + B.** The cross-checks, and the critic is also given the tags as leads.

A caption is "flagged" on any high flag, "worth a glance" on low flags only, and "clean" otherwise. Nothing is
changed anywhere. What the check found is shown under each caption in Candy Factory and the Sorting Table, where
flagged captions come first and the critic's quoted words are marked; **Sweet Talk** is told about it too, so
"fix what the check found" is enough. A check belongs to the exact caption it read: edit the caption and the
check is out of date until you run it again.

To compare the methods or two critic prompts on the same captions, use **Taste Test, "Caption check"**. It reads
the caption files or one recipe of a caption test, runs any of the three methods side by side, and exports the
result for scoring. The app does not judge whether a flag is right.

### The trigger word in the captions

For a character LoRA, Candy Factory's step 5 has a **Trigger word** box (the same word as in Label Maker; change
it in either place) and a checkbox, **Write it in the captions too, as the character's name**. Ticked, the step
that writes the caption is told her name is that word and to spell it exactly, so each caption names her once.
The trainer mixes tags and captions, so a trigger word that is only in the tag file is missing on every
caption-only step. A caption that comes back without the exact word is flagged in step 6. This is the only time
the trigger word is sent to the model; the tag steps and the fact sheet never see it.

### Mass add: tags for many images at once

Above the list in Label Maker, after the tags are checked:

- **Your mass add.** Type tags with commas between them (`furry forehead, horn_eyebrows`) and click **Add to
  the images shown**. They go on every image in the list; use the search box or the filter first to add them
  to only some. **Take back off** undoes it.
- **Your own tags, placed by the model.** For tags of your own that no tagger knows. Write one per line as
  `tag: what it means`, such as `horn eyebrows: small horns or spikes where the eyebrows would be`. The model
  looks at each reviewed image and adds a tag only where the image shows what the meaning says. Each image is
  asked as many times as the audit's "Votes" setting, and the majority decides.

- **Styles, placed by the model.** A second list, for style tags the taggers tend to skip, such as
  `anime coloring` or `toon (style)`. Taggers mostly tag a look only when it is unusual, so without these a
  dataset's usual look has no tag of its own and ends up tied to the trigger word. The list starts with twenty-five
  common styles and their meanings; take out the lines a dataset cannot need. It is asked apart from your own
  tags, with its own prompt, and a style an image already has from the taggers is not added a second time.

Three more tools sit in the same block:

- **Find and replace.** Type the tag to find and what to put in its place (several tags with commas, or
  nothing to only remove it), then **Replace on the images shown**. The whole tag has to match, so `hood` does
  not touch `hood up`. The old tag shows under REMOVE "by you" and the new one in FROM MASS ADD.
- **Collapse again.** After your edits, takes out a general tag that a more specific one now covers, such as
  `hood` beside `hood up`. The dropped tags go to each image's "Collapsed" fold-out, where a click puts one
  back, and a tag you put back is not collapsed a second time. The pairs with different words are listed under
  "Thresholds for Hybrid B".
- **Think while placing your own tags and the styles.** Its own switch. Off is faster and cannot run out of
  thinking room on a long list.

Both search boxes take **or** between alternatives: `hood or hood up` finds images (or tags) with either.

Style tags reach the captions too: the step that writes a caption is told which of the image's tags are on the
Styles list. It describes the style in its own words and works each style tag into that description, so the
caption does not just repeat the tags. A caption that leaves one out is flagged ("a style tag is not named"). Style
recipes are left alone, since their captions leave the style out on purpose.

The first two land in each image's **FROM MASS ADD** row, marked "by you" or "by the model", and the styles in
a **STYLES** row of their own. One click takes a tag off that image, and the model will not put it back there.
Nothing is written to a tag file until you save. To try a list and its wording first, use **Taste Test, "Own
tags and styles"**: it asks about a few images once per seed, shows where the seeds disagree, and changes no
review.

Anywhere a tag is typed by hand, commas make several tags and an underscore becomes a space: `hairbun,
long_hair` is `hairbun` and `long hair`.

### Tags as you type

In Label Maker, the "add a tag by hand" box offers Danbooru tags as you type, most used first, with each tag's
kind (character, series, artist) and how many posts use it. Up and Down pick one, Enter takes it. The list is
`src/candycaption/tagdata/danbooru_tags.csv` (about 140,000 tags: name, category, post count), from the
[a1111-sd-webui-tagcomplete](https://github.com/DominikDoom/a1111-sd-webui-tagcomplete) project (MIT license).
To update it, replace that file with a newer list in the same three columns.

### Clean Slate: starting a test over

At the bottom of Pantry, "Clean Slate" deletes a folder's tags and captions in one go: the tag files, the
caption files, and what the app remembers about them (tag reviews, captions, and, if you tick them, fact sheets
and the three taggers' readings). **Hints are never deleted**, and neither are settings, jars, recipes or old
tests. Each deleted file is first copied to the app's backup folder, `data/backups/<dataset>/cleared <date>`.

### Hints and the dataset hint

A vision model misreads some images every time: a small figure, an odd pose, an object it does not know.
A **hint** is one line you write in Pantry (Images) for such an image, such as "An elf girl sits on a tree stump
and plays an ocarina." It is given to the model as true with that image's tag check and caption. Hints were the
biggest single gain in every test. The **dataset hint** is a hint for every image: what is true of all of them,
such as who the character is. It is in Pantry, Label Maker (Tags) and Candy Factory (Run), one setting shown in
three places. It helps most for a character or concept dataset. Changing a hint or the dataset hint marks that image's tag check and caption out of date; nothing is redone by itself.

In Pantry, each hint box has **quick picks** under it for the standard things: framing (portrait, upper body,
cowboy shot...), perspective, how many characters, arms and hands, breasts size, gaze direction, time and
location, and style. A click writes the tag into the hint and a second click takes it out. Hover over a button
for a second to see what the tag means, with an example image if you have added one.

The categories are yours to change in **Recipe Box, "Quick picks for hints"**: rename, reorder, add or delete
categories and tags, say which picks replace each other, rewrite a description, and add your own example image
for any tag. The app comes with a description for each of its own tags and no images, since the pictures on
Danbooru belong to their artists. Your images stay on your computer, in the app's data folder.

**What makes a good hint.** One to three short phrases. Skip what the model sees anyway (hair color, plain
clothing, a standard pose) and spend the words on what vision models reliably get wrong:

| Worth saying | Such as |
| --- | --- |
| Angle and crop | `from above`, `strong low angle`, `from behind`, `cropped at mid-thigh`, `toes slightly cropped` |
| Gaze, when it is not obvious | `looking at viewer`, or `looking at the monitor (not at viewer)` |
| Color traps and lighting | `cream sweater tinted warm by firelight`, `red speech bubbles with white text`, `strictly black and white` |
| Unusual anatomy and shapes | `four arms (upper clasped, lower folded)`, `folded mermaid tail (not wings or pants)` |
| Who is who | `left girl (blonde, recurve bow) looks at the right girl (white hair, kyudo outfit)` |
| A quick "not" | `black bow hairband (not rabbit ears)`, `arms empty behind her back (not holding paper)` |

The same list is under every hint box, behind "What makes a good hint?".

## Update

### The app

Close CandyCaption first (close its window, or press Ctrl+C in its terminal). Then, in the `CandyCaptions`
folder:

```
git pull
uv sync
```

`git pull` downloads the latest version from GitHub and `uv sync` brings the dependencies in line with it.
Start the app again with `run.bat` or `./run.sh`. The page picks up the new version by itself. The first
time you open a folder after some updates, its images are measured again, which takes a moment.

- Your settings, recipes, project stores and backups live in the `data` folder, which Git ignores, so an
  update never touches them. Your datasets are outside the app folder altogether.
- If `git pull` says your local changes would be overwritten, you have edited a file that is part of the
  app. `git stash` sets your edits aside, `git pull` then works, and `git stash pop` puts them back.
- If you were trying a test branch, run `git switch main` first, then `git pull` and `uv sync`.
- `git log -1` shows which version you are on. To go back to an earlier one, `git checkout <commit>`
  then `uv sync`; `git switch main`, `git pull` and `uv sync` return you to the latest.

### The models

Models do not update themselves. To move to a newer upload or another quantization of the same model, run
`lms get` again (or download it in the Discover tab), then unload the old one and load the new one:

```
lms get google/gemma-4-31b --always-show-download-options
lms unload captioner
lms load google/gemma-4-31b --identifier captioner --gpu max --context-length 16384
```

Keeping the same identifier means CandyCaption needs no change. Press **Test connection** again after any
model or LM Studio update, because what the server supports can change. Old model files you no longer
want can be deleted from LM Studio's My Models page. LM Studio itself updates from inside the app.

A new model changes how captions come out. Rerun your test set in the Taste Test tab before captioning a
whole dataset with it.

## Trying the app with a fake model server

Real use always has a GPU behind it. For working on the app itself, and for the automated tests, a small
fake model server is included. It cannot see images, but it answers every prompt in a way that shows what the
request held:

```
uv run candycaption mock            # fake server on http://localhost:1234/v1
uv run candycaption serve           # the app on http://localhost:8200
```

Put `mock_wrong`, `mock_unsure`, `mock_skip` or `mock_lines` in a tag file to see the tag check remove,
doubt, miss a tag or break its four lines; `mock_error` makes the caption step fail for that image.

## How a caption is made

Every model request holds one image. The one exception in the whole app is **How does it differ?** in the
Flavor Profile tab, which shows the model four images at once so it can compare them.

1. **The caption step** (Candy Factory, step 5). With a two-step recipe, the default: first the model gets
   the image (turned upright, transparency filled, scaled to the "image long side") and your hints, no tags,
   and fills in a fact sheet. Then it gets the image again with the fact sheet, the reviewed tags (never the
   trigger word), the dataset hint and the image's hint, checks them against the image, and writes the caption.
   A one-request recipe does it in a single request. Either way the model returns only the caption, and the app
   keeps it exactly as written.
2. **The code checks** (step 6) flag sentences with banned words (the ticked Leave-Out Jars), hedges such as
   "appears to" or "seems", a body part's own left or right, or a slip in form. Text in quotation marks is
   skipped. They never change a caption.
3. **The caption check** (step 7, Bad Apples) flags the captions with a factual mistake: see above.
4. **You save** the captions into `picture_nl.txt` (step 8), with the old files kept in history.
5. **Optional review** in the Sorting Table: the captions worth a look come first. Edit by hand, or use Sweet
   Talk.

A caption recipe is chosen per dataset: each kind (Style, Character, Concept) has a default in Recipe Box, and
Writing prompt v2 is the decided prompt for any kind. Taste Test runs recipes side by side on the same images,
tags and seeds, so a change is tested against the others before a whole folder is captioned with it.

### Thinking

Some models can reason before they answer. Each caption recipe says whether its caption step thinks; Label
Maker (Tags) has its own switches for the tag check and for tag notes; Sweet Talk has one too. Thinking is paid
for out of the same token limit as the answer, so CandyCaption adds **Thinking room** (in Candy Shop's model
settings) on top of the normal limit. A loop guard stops a request that runs too long or starts repeating itself,
and marks the image.

**Test connection** finds out how your server switches thinking. If it takes a per-request switch, the app sets
thinking for each request as above. If it takes none, thinking follows the model's own setting on the server.
LM Studio's switch has changed between versions, so nothing is assumed until the test has run.

## Command line

The command line runs the same caption step and Sorting Table as the web GUI, and uses the connection saved
there unless you override it. Do the tag check and your review in the web GUI first.

```
uv run candycaption caption D:\datasets\my_lora --model gemma-4-31b --kind character --save
uv run candycaption health  D:\datasets\my_lora
uv run candycaption review  D:\datasets\my_lora
uv run candycaption caption --help
```

## LM Studio probe

`scripts/probe_lmstudio.py` answers the open questions about LM Studio on your own machine: images on
`/v1/responses`, which sampling settings and JSON schema work there, where token probabilities come from,
and whether context is split across parallel requests.

```
uv run python scripts/probe_lmstudio.py --parallel 4
```

It prints a report and saves `probe_report.json`.

## Token counter

The health checks count tags plus description against a token limit you set in the Candy Shop
tab (Wrapper Size). It starts at 1024, the limit your trainer is set to (BluFlow's own default is 512); it is
the trainer's setting, not a limit of the model, so match it to the trainer. The
tokenizer is looked for in this order: the local folder set in the Candy Shop tab (BluFlow bundles the
MOSS/Qwen tokenizer), the cached download in `data/tokenizer`, a first-run download from Hugging Face.
Only if none of those works is the count approximate, and the page says so.

## Where things are kept

Everything the app remembers is under `data/` next to the launcher (or `CANDYCAPTION_DATA`): settings,
recipes, word lists, one SQLite project store per dataset, backups of images fixed in place, the tagger and
the tokenizer cache.
Nothing but `_nl.txt` and tag files is ever written into a dataset folder (the tagger model itself lives under `data/tagger`), and the `_nl.txt` files stay the
source of truth.

## Development

```
uv sync --extra dev
uv run pytest          # every test talks to the fake model server, so GitHub can run them
```

```
src/candycaption/
├── server.py       FastAPI app the browser talks to
├── events.py       live progress for every open page
├── cli.py          command-line mode
├── wordlists.py    the Leave-Out Jars and the tag groups they take in
├── client.py       OpenAI-compatible client (chat completions and /v1/responses)
├── backends.py     what each backend honors
├── connect.py      Test connection
├── dataset.py      scanning, caption and tag files, health checks
├── tagger.py       the tagger, the dataset's tag lists and the Leave-Out Jars
├── style.py        Flavor Profile: source-quality pass, style lens, ringer test
├── similar.py      Flavor Profile: pairs of images or captions that are too alike
├── store.py        the per-dataset SQLite store
├── recipes.py      the recipes: prompts, kinds, defaults, and the model settings
├── prompts/        the built-in prompt text
├── capstep.py      the caption step: one request with the image, its tags, the dataset hint and its hint
├── trials.py       Taste Test: tests run side by side, the one-change warning, and their export
├── apples.py       Bad Apples, the caption check: Candy Factory's step 7 and Taste Test's comparison
├── hintpicks.py    The quick picks under the hint boxes: categories, descriptions, your example images
├── owntags.py      Label Maker's mass stage: the model places your own tags and the styles; its test in Taste Test
├── tagbook.py      The Danbooru tag list behind "add a tag by hand"
├── crosscheck.py   Bad Apples' method A: a caption against its tags, in code
├── tagtests.py     Taste Test: tag-check tests, with your tag notes replayed in every arm
├── multitag.py     Label Maker, on trial: the hybrid systems (three taggers, the vote, the model's audit)
├── tagsystems.py   Taste Test: the tagging systems side by side
├── thresholds.py   Taste Test: the tagger's lists at other thresholds, from its recorded confidences
├── factory.py      Candy Factory (Run): the caption step over the whole folder
├── sorting.py      Sorting Table (Review): the captions worth a look first, and the owner's edits
├── sweettalk.py    Sweet Talk (the review chat): one caption, changed only where the owner says
├── tagcheck.py     Label Maker (Tags): the tag check, tag notes, the review and saving it
├── checks.py       the code checks: banned words, hedges, a body part's own left or right (flags only)
├── tokens.py       token counter
├── imaging.py      image preparation and hashes
└── mock_server.py  the fake model server
static/             the page: plain HTML, CSS and JS, no build step
```

The look started from [Candy Echo](https://github.com/CountCandy/candyecho): its frosted panels and
rock-candy progress bar. There are two themes, both dark: Candy (plum, the default) and Midnight (blue).
The button in the top right corner switches between them.

## Flavor Profile: the odd one out, and two of a kind

For style datasets. Everything is relative to the folder you opened, and the result is a ranked shortlist
for your eye, not a verdict. A set needs at least 8 images.

- **Quality Control** (source quality) needs no model. It measures sharpness, resolution, JPEG block
  pattern and grain, and flags an image only when it stands apart from the rest. Compression the whole set
  shares is not flagged.
- **Odd One Out** uses the model: a short style note per image, one style summed up for the set, then one
  yes or no question per image, "is this made in that style?". Palette, light and texture measured from the
  pixels give a second opinion. **How does it differ?** shows a flagged image next to three typical ones.
- **Pick and Mix** (images to check) limits the checks above to the images you choose.
- **Gold Standard** lets you mark a few images as exactly the style you are aiming for. The style is then
  written from those alone and every image is checked against it, instead of against what most of the set
  shares. Use it when a set mixes two styles or when most of the set is not what you want. It costs one
  request per image however many targets you mark.
- **Plant a Ringer** ranks an image you know does not belong, without adding it to the dataset. If your
  ringer does not come out near the top, do not trust the ranking for that kind of difference.
- **Two of a Kind** lists pairs that are too alike, across the whole folder and without the model. Pictures:
  the same image resized, recolored, mirrored, cropped or with a part changed. Captions: two that say nearly
  the same thing, with words every caption uses counting for little. Two sliders set how alike a pair must
  be. It does not see the same pose drawn differently. Nothing is deleted; **These are fine** stops listing
  a pair.

## Not built yet

A style-embedding model (CSD) as a third opinion for subtle differences.

## License

MIT. The Danbooru tag list in `src/candycaption/tagdata/` comes from a1111-sd-webui-tagcomplete (MIT, Dominik Reh).
