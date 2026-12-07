# CandyCaption 🍬

CandyCaption is a local web app that captions a LoRA dataset one image at a time through any
OpenAI-compatible model server, then shows which captions are most likely wrong. It is built first for
MOSS-Image LoRAs (style, character and concept) trained with BluFlow-Trainer. Images only ever go to the
model server you connect, normally on the same PC.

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

The design targets a 96 GB card, which fits a captioner and a separate verifier at 8-bit with room for
parallel requests. On a smaller card, use one model for both jobs or pick a smaller quantization.

| Role | Model | LM Studio key |
| --- | --- | --- |
| Captioner | Gemma 4 31B, the family MOSS-Image's own captions came from | `google/gemma-4-31b` |
| Verifier (optional) | Qwen3.5-27B, a different family so it does not share Gemma's blind spots | `qwen/qwen3.5-27b` |

Check on the model's LM Studio page that the verifier you pick accepts images. Field checks send it one.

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
   lms load qwen/qwen3.5-27b --identifier verifier --gpu max --context-length 16384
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
| Candy Shop | 1 · Connect | Pick the backend and the Captioner, then Test connection. Set **Requests at once** and the **Model settings** (temperature and the rest) every step of the new design uses. Also the token counter (Wrapper Size) and the finish sound (Gumdrop Bell). |
| Pantry | 2 · Images | Open a folder. Health checks (Freshness Check) run at once. Each image has an optional hint line. |
| Flavor Profile | 3 · Style check | For style datasets: the images that do not fit the rest of the set, and pairs of images or captions that are too alike. |
| Label Maker | 4 · Tags | Tag the images, let the model check each list, review every image's tags and write tag notes where it went wrong, then save the reviewed tags to the tag files. Also the Leave-Out Jars and the dataset's tag lists. |
| Taste Test | 5 · Test bench | Run recipes side by side on the same images, tags and seeds, and export each test for scoring. Pin images to the Sampler Box to test on a few. The code checks mark sentences with banned words (the Leave-Out Jars), hedges ("appears to", "seems") or a body part's own left or right; they only flag, and quoted text is skipped. |
| Candy Factory | 6 · Run | The whole folder, step after step: where the hints, tags, tag check and your review stand; the tag check started from here; then the captions, one request per image with the reviewed tags and hint, with pause, resume and cancel. Captions are kept in the app and flagged by the code checks until **Save to the files** writes them to `_nl.txt`, with the reviewed tags to the tag files and the old files in history. **Export** gives every image step by step. |
| Sorting Table | 7 · Review | Optional. Every caption as a plain paragraph, the ones worth a look first: flagged by the code checks, failed, cut off, out of date, then no hint. Edit a caption (straight into its `_nl.txt`, the old text in history), mark it as looked at, add a hint, write it again in Candy Factory, or use **Sweet Talk** (the review chat): say what is wrong, and the model answers with the caption changed only there, the changed sentences marked. Nothing is saved until you click "Use this caption". |
| Recipe Box | 8 · Prompts | The recipes: one per version of the prompts, with thinking, grouped as the tag check (used in Label Maker), Style, Character, Concept and any kind. Each group has a default. Every recipe can be edited and reset. "Test in Taste Test" ticks a caption recipe there; "Use in Label Maker" picks a tag check. The word lists (the Leave-Out Jars' tags and the tag map) are at the bottom. |

Lists are in file-name order everywhere, with numbers read as numbers, so `ta (2)` comes before `ta (16)`.
Click any picture to see it large.

### Label Maker: tag files

BluFlow pairs each image with a tag file of the same name (`ta (1).png` with `ta (1).txt`), a comma-separated
list of Danbooru-style tags. MOSS-Image understands tag prompts as well as sentences, and BluFlow's mixed
caption modes train on the tags part of the time. If your images have no tag files, the **Label Maker** card in
the Pantry makes them.

1. **The tagger reads the image.** It is a small classifier (WD EVA02 Large v3 by default) that runs inside
   CandyCaption, not on your model server. It is downloaded once, about 1.3 GB, into the app's `data` folder
   the first time you tag. Character names come first, then the other tags from most to least sure.
2. **Your Captioner model checks the tags**, if you leave that box ticked. One request per image: it strikes a
   tag that is clearly wrong, or swaps it for the right one (red hair that is plainly orange hair). It keeps a
   tag whenever it is unsure, never adds tags of its own, and never touches the trigger word.

Every change the model makes is listed with the image, in the Pantry list and in the Sorting Table. Click a
struck or corrected tag to undo it. If the model wants to change more than half of an image's tags, nothing is
changed and the image is marked for you to check by hand, because that is a model misreading the image, not a
tagger that bad.

Tag files you already have are never replaced by the tagger unless you choose **Tag every image again**, and
then the old tags stay in the image's history. They can still be changed in two other ways: the model's
check strikes and corrects tags in any file it has not checked yet, and the dataset's tag lists are applied
to every file.

If a dataset comes with tags you trust, tick **Lock the tag files that are already here** before running
anything. A tag file that exists is then never changed by the tagger, the model's check, the lists or Run
everything. Images with no tag file still get one, you can still edit tags by hand, and the captioner still
reads the locked tags as hints.

**This dataset's tag lists**, on the same card, shape every tag file the Label Maker writes or checks:

- **Put the trigger word first**, with any other tags you always want in front. BluFlow can hold the first
  tags in place while it shuffles the rest (`shuffle_keep_first_n`), which only works if the trigger word
  leads the file.
- **Tags never to write.** For a character LoRA, list the fixed traits the trigger word should carry, so they
  are left out of the tags. `*` stands for anything: `* hair, * eyes` drops every hair and eye tag.
- **Drop the plain tag when a specific one is there** leaves out `dress` next to `blue dress`, or `hair`
  next to `long hair`. Only a whole word at the end counts, so `hair` stays next to `hair ornament`. Leave it
  off if you want the LoRA to answer to the plain tag on its own as well.
- **Apply the lists to the tag files now** brings existing files in line after you change a list.

The tagger uses the graphics card. The NVIDIA libraries it needs are installed with the app by `uv sync`
(a download of a few GB the first time), and it takes about 2 GB of video memory. If the card cannot be used
it falls back to the CPU by itself and the card says so; an out-of-date NVIDIA driver is the usual cause. The
Candy Shop tab has the setting to keep it on the CPU, the two thresholds (how sure the tagger must be), and a
local tagger folder for offline use.

Tags help the captioner too: they are given to it as hints, and Flavor Clash flags a caption that disagrees
with them.

### Trigger words: the tag files and the descriptions

The two files get their trigger words separately. The trigger word is set in Label Maker (Tags), under
"This dataset's own lists" (the old Candy Factory card shows it too). Changing it there can change it in every
tag file and every tag review at once. It is never sent to the model in the new design: not in the tag check,
where the model kept removing it, and not in the caption step.

- **Trigger word** is the made-up word itself, such as `KountKandy`. The Label Maker puts it first in every
  tag file. The Character and Concept recipes also use it to name the subject. The Style recipe does not
  write it into descriptions, because a model asked to weave a word in rewords it or drops it.
- **Caption opening** is for the descriptions. Whatever you type, such as
  `KountKandy, painterly and soft shading`, becomes the first sentence of every description. The app adds it
  after the model has finished, so it is identical on every image, the model never sees it, and the recipe's
  banned words do not apply to it. It is always kept to one sentence, so BluFlow's
  `nl_keep_first_sentence` can hold it in place. Same Old Flavor and Two of a Kind ignore it.

**Put it on the existing descriptions** adds the opening to descriptions written earlier, swaps an old
opening for a new one, or takes it off when the box is empty. A description without it is flagged in the
Freshness Check.

**Suggest style words** has the Captioner read the Style and medium notes it wrote while captioning this
dataset and propose the two to four style words most of them share, plus the closest tags. Only tags the
tagger knows are offered. Nothing changes until you press **Use for the descriptions** or **Use for the tag
files**, and you can edit the opening afterwards.

### Tags and descriptions together

Tags come from the tagger, descriptions from the model, and each is used to check the other:

- When an image is captioned, its tags are given to the model as hints that may be wrong. They are sorted
  under the field each belongs to (hair under Appearance, garments under Clothing), and each carries how
  sure the tagger was, such as `red hair 41%`. A tag you typed in yourself, or one the model's check
  corrected, carries no percentage and is described to the model as more reliable than any percentage.
- The model's tag check is told which tags the tagger was least sure about.
- Flavor Clash flags a description that disagrees with a tag.
- Sweet Talk (the review chat) is given the image's tags and hint along with the fields and caption, so you
  can ask it to add what the tags say.
- In the Sorting Table, **Tagged, but not found in the caption** lists things the tagger named that the
  description does not seem to mention. It is a rough word match, so some will be covered in other words.

Tag files that were made before confidence was recorded, or by another tagger, have no percentages. In the
Label Maker, choose **Do not change any tags; only record how sure the tagger is** to add them without
touching a single tag file. Which tags sort under which field is an editable list (Recipe Box, at the
bottom, under Word lists).

Once you have been through the tags, tick **I have checked the tags** on the Label Maker card. The model is
then told the tags were checked by a person and that everything they name belongs in the description; the
percentages are no longer shown, since every tag is now a fact. It
takes effect when an image is captioned again: Regenerate one image, or run the batch with existing
descriptions set to be replaced.

### Hints

A vision model misreads some images every time: a small figure, an odd pose, an object it does not know.
In the Pantry list, **Pictures** sets how large each image is shown, up to Extra large, so you can write
hints down the list without opening each image. A **Hint** is one line you write for such an image, such as "An elf girl sits on a tree stump and plays an
ocarina." It is given to the model as fact whenever that image's tags are checked or it is captioned, and it stays
with the image. Fill hints in from the Pantry list before a batch, only for the images that need one.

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

- Your settings, prefills, project stores and backups live in the `data` folder, which Git ignores, so an
  update never touches them. Your datasets are outside the app folder altogether.
- If `git pull` says your local changes would be overwritten, you have edited a file that is part of the
  app. `git stash` sets your edits aside, `git pull` then works, and `git stash pop` puts them back.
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
fake model server is included. It cannot see
images, but it answers like a model would:

```
uv run candycaption mock            # fake server on http://localhost:1234/v1
uv run candycaption serve           # the app on http://localhost:8200
```

Put `mock_unsure`, `mock_contradict`, `mock_doubt`, `mock_bad_json`, `mock_flaky`, `mock_banned`,
`mock_empty` or `mock_error` in an image's tag file to make the fake server waver, disagree with the
tagger, or fail for that image.

## How a caption is made

Each image gets two short requests, and every request stands alone with exactly one image in it. The one
exception in the whole app is **How does it differ?** in the Flavor Profile tab, which shows the model four
images at once so it can compare them.

1. **Look.** The image (turned upright, transparency filled, downscaled), its tags and its hint, if it
   has one, go to the model, which fills in the recipe's fields as JSON, a few sentences each. The
   built-in recipes have fifteen, including where things are in the frame, small details, and anything else.
2. **Compose.** A text-only request turns the fields the prefill keeps into one paragraph of 110 to
   160 words, the long caption MOSS-Image was trained on. Switching prefill later only reruns this step (**Recompose only**).
3. Banned words trigger one rewrite, the caption is written to disk at once, and the fields are scored.
   Captions are written in American English.

Four measured signals flag captions for review. The model is never asked to rate its own confidence.

| Flag | Plain name | Catches | Needs |
| --- | --- | --- | --- |
| Mixed Flavors | uncertain words | the model wavered between two different facts, such as red or orange | token probabilities |
| Taste Check | field checks | a field value the model, or the verifier, will not confirm when asked yes or no | one short request per field |
| Flavor Clash | tag contradictions | a field disagrees with the tagger: a color, a count, an opposite (sitting or standing, indoors or outdoors, day or night, long or short hair, the framing), or a thing the field says is not there | a tag file |
| Same Old Flavor | template repetition | the caption repeats long phrases found in many others | nothing |

Which word pairs count as "different facts", which tags are checked against which field, and which things
count as opposites are editable lists (Recipe Box, at the bottom). Flavor Clash only flags a disagreement; a
tag the caption does not mention is never a clash.

### The Conveyor Belt: letting a run settle itself

The app is good at spotting captions that may be wrong. The Conveyor Belt card in the Candy Factory has it
deal with as many of those as it can, so that what reaches you is only what it could not settle. Each stage
is a tick box, kept per dataset, and applies to every batch.

| Stage | What it does | Extra requests per image | On at first |
| --- | --- | --- | --- |
| Settle doubts | For every flag, the model is shown the image and the doubt, and corrects the field if it is wrong. Up to two rounds. What it stands by stays flagged. | one per round, only for flagged images | yes |
| Judge and approve | The Taste Tester answers yes or no about every field. A caption with no flag left and every field confirmed is approved by the autopilot. | one short one per field | yes |
| Drop what is not there | The Taste Tester marks sentences the image does not support, and they are taken out. A caption that lost a sentence is left for you. | one | no |
| Closer look | The model also looks at four enlarged quarters of the image and adds small things it finds to Small details. Skipped under 1024 pixels. | four with an image each | no |
| Settle doubtful tags | In the Label Maker, a yes or no question for each tag the tagger was unsure of: confirmed near-misses are added, rejected ones removed. | up to twelve short ones | yes |

**Run everything** tags the images that have no tag file, has the model check the tags, then captions the
folder with the ticked stages, and ends with a count: how many were captioned, how many the autopilot
approved, and how many are waiting for you.

Captions the autopilot approved leave the normal Sorting Table queue. The **✓ Autopilot** chip there lists
them, so you can spot-check, and putting one back in the queue takes its approval away. Each caption shows
what was done to it: which fields were corrected, what was found up close, and which sentences were taken
out. Every earlier version is in the caption's history.

The autopilot's approval is only as good as the second opinion behind it. Use a different model as Taste
Tester than as Captioner, and score a change on your pinned Taste Test images before trusting it on a whole
dataset: the stages run in the Taste Test too.

### Thinking

Some models can reason before they answer. Tick **Thinking** in the recipe's sampling settings (Taste Test
or Candy Factory) to use it. It is used where the image is read: the look step and Sweet Talk. Composing the
caption and the yes or no checks never think, because it only slows them down.

Thinking is paid for out of the same token limit as the answer, which is why a thinking model can return an
empty reply. CandyCaption adds **Thinking room** (2048 tokens by default) on top of the normal limit, and if
a reply still comes back as thinking only, it asks once more with more room before giving up.

**Test connection** finds out how your server switches thinking:

- If the server takes a per-request switch, CandyCaption turns thinking on for the look step and off for
  everything else, whatever the model's own setting is.
- If it takes none, thinking follows the model's setting on the server. Turn it on there, tick Thinking in
  the recipe, and every request gets the room.

LM Studio's switch has changed between versions, so nothing is assumed about it until the test has run.

A recipe saved by an older version of the app is brought up to date once, by itself: the three new fields are
added, and the prompt and word range change only if you had left them at the old defaults.

## Command line

The command-line mode shares the captioning core with the web GUI, and uses the connection saved there
unless you override it.

```
uv run candycaption caption D:\datasets\my_lora --model gemma-4-31b --prefill character --trigger kyarine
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

Review and the health checks count tags plus description against a token limit you set in the Candy Shop
tab (Wrapper Size). It starts at 512, BluFlow's default; that is the trainer's setting, not a limit of the
model, so raise it if you raise it in the trainer. The
tokenizer is looked for in this order: the local folder set in the Candy Shop tab (BluFlow bundles the
MOSS/Qwen tokenizer), the cached download in `data/tokenizer`, a first-run download from Hugging Face.
Only if none of those works is the count approximate, and the page says so.

## Where things are kept

Everything the app remembers is under `data/` next to the launcher (or `CANDYCAPTION_DATA`): settings,
prefills, one SQLite project store per dataset, backups of images fixed in place, and the tokenizer cache.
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
├── cli.py          command-line mode
├── runner.py       the queue: parallel requests, pause/resume, retry list, live progress
├── pipeline.py     look, compose, field checks, scoring, review chat
├── prefills.py     prefills, fields, presets, and the requests built from them
├── signals.py      the four review signals
├── wordlists.py    editable word lists and tag map
├── client.py       OpenAI-compatible client (chat completions and /v1/responses)
├── backends.py     what each backend honors
├── connect.py      Test connection
├── dataset.py      scanning, caption files, health checks, find and replace
├── autopilot.py    The Conveyor Belt: settle doubts, closer look, drop what is not there, approve
├── tagger.py       Label Maker: tag files from the image, and the model's check of them
├── style.py        Flavor Profile: source-quality pass, style lens, ringer test
├── similar.py      Flavor Profile: pairs of images or captions that are too alike
├── store.py        the per-dataset SQLite store
├── recipes.py      the recipes: prompts and thinking, and the model settings
├── capstep.py      the caption step: one request with the image, its tags and its hint
├── trials.py       Taste Test: recipe tests run side by side, and their export
├── factory.py      Candy Factory (Run): the caption step over the whole folder
├── sorting.py      Sorting Table (Review): the captions worth a look first, and the owner's edits
├── sweettalk.py    Sweet Talk (the review chat): one caption, changed only where the owner says
├── tagcheck.py     Label Maker (Tags): the tag check, tag notes, the review and saving it
├── checks.py       the code checks: banned words, hedges, a body part's own left or right (flags only)
├── filters.py      review filters with AND, OR, NOT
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

A style-embedding model (CSD) as a third opinion for subtle differences, dataset-specific banned words
from the style card, a full tag editor, the watched folder and the BluFlow export.

## License

MIT.
