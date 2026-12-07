"""Build piece 3: the code checks flag banned words, hedges and a body part's own left or right, and nothing else.
They never change a caption, and text in quotation marks is never judged."""

import pytest

from candycaption import checks, trials

# Sentences planted to be flagged, with the check that must catch each.
PLANTED = [
    ("She appears to be smiling.", "hedge"),
    ("The girls appear to be sisters.", "hedge"),
    ("It seems to be night.", "hedge"),
    ("The figure is seemingly asleep.", "hedge"),
    ("Possibly a cat sits behind her.", "hedge"),
    ("She holds the cup as if it were hot.", "hedge"),
    ("The pose is suggesting motion.", "hedge"),
    ("The smoke suggests a fire.", "hedge"),
    ("Her left hand rests on her hip.", "side"),
    ("A ring sits on the right hand.", "side"),
    ("Her right eye is closed.", "side"),
    ("The left leg is raised.", "side"),
    ("A bow is tied around her left wrist.", "side"),
    ("A watermark sits in the corner.", "banned"),
    ("The artist's signature is at the bottom.", "banned"),
    ("It is a masterpiece of color.", "banned"),
]
BANNED = ["watermark", "signature", "masterpiece", "depth of field"]

# Sentences that must pass: true statements, sides of the image, and quoted text.
CLEAN = [
    "A girl with long orange hair stands in a field.",
    "Leaves appear at the left edge of the image.",           # "appear" without "to" states a fact
    "A tree stands on the left side of the image.",
    "One hand holds a wand and the other hand rests on her hip.",
    'The speech bubble reads "IT SEEMS WIMDY, left hand".',   # quoted text is copied from the image
    "The sign reads “possibly closed, watermark”.",
    "She looks to the right.",
]


@pytest.mark.parametrize("sentence,kind", PLANTED)
def test_every_planted_sentence_is_flagged(sentence, kind):
    flags = checks.check(sentence, BANNED)
    assert len(flags) == 1 and kind in flags[0]["kinds"] and flags[0]["sentence"] == sentence


@pytest.mark.parametrize("sentence", CLEAN)
def test_true_sentences_and_quoted_text_are_not_flagged(sentence):
    assert checks.check(sentence, BANNED) == []


def test_a_caption_is_checked_sentence_by_sentence_and_never_changed():
    caption = ('A girl stands by a window. She seems tired. The sign reads "WE APPEAR TO BE CLOSED. Left hand." '
               "Her left hand holds a cup. Depth of field blurs the room.")
    before = caption
    flags = checks.check(caption, BANNED)
    assert caption == before
    assert [(f["number"], f["kinds"]) for f in flags] == [(1, ["hedge"]), (3, ["side"]), (4, ["banned"])]
    assert flags[2]["found"] == {"banned": ["depth of field"]}
    assert checks.summary(flags) == "3 sentences flagged: banned words (depth of field); hedges (seems); left or right (left hand)"
    assert checks.summary([]) == "No flags." and checks.check("", BANNED) == []


def test_one_sentence_can_trip_several_checks():
    flags = checks.check("Her right hand seems to hold a watermark.", BANNED)
    assert flags[0]["kinds"] == ["banned", "hedge", "side"]


def test_a_saved_test_gets_flags_when_read_and_in_its_export():
    trial = {"id": 1, "label": "old test", "created": 0, "state": "done",
             "config": {"model": "m", "hints": "without", "seeds": [1], "arms": [{"id": "a", "name": "A", "request": "Write.", "thinking": {}}]},
             "results": [{"image_id": 1, "rel": "x.png", "arm": "a", "seed": 1, "hints": False, "tags": "", "note": "",
                          "caption": "A girl stands. She seems happy.", "words": 5, "seconds": 1, "thought": False,
                          "thinking": "", "error": "", "shown": {"tags": 0, "hint": False}},
                         {"image_id": 2, "rel": "y.png", "arm": "a", "seed": 1, "hints": False, "tags": "", "note": "",
                          "caption": "A watermark is in the corner.", "words": 6, "seconds": 1, "thought": False,
                          "thinking": "", "error": "", "shown": {"tags": 0, "hint": False}}]}
    page = trials.detail(trial, ["watermark"])
    cells = {block["rel"]: block["cells"]["without|a"][0] for block in page["images"]}
    assert cells["x.png"]["flags"][0]["sentence"] == "She seems happy." and "hedges (seems)" in cells["x.png"]["flag_line"]
    assert page["summary"][0]["flagged"] == 2 and page["banned"] == ["watermark"]
    assert trials.detail(trial)["summary"][0]["flagged"] == 1          # with no leave-out words, only the hedge
    text = trials.export_markdown(trial, ["watermark"])
    assert "Banned words checked: watermark" in text and '- "She seems happy."' in text
    assert trials.export_json(trial, ["watermark"])["results"][1]["flags"][0]["kinds"] == ["banned"]
