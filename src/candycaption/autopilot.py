"""The Conveyor Belt (autopilot): what an image goes through by itself around its first caption.

Each stage is optional and set per dataset:

- verify:  before the caption is written, every single claim in the notes is put to the Taste Tester with the
           image, and a claim it will not confirm is taken out. True beats long: what is left may be short.
- judge:   a caption with nothing left in doubt is approved without a person
- repair:  each doubt the checks raised is put to the model with the image, and the fields are corrected

Nothing here can turn a finished caption into a failure: a stage that goes wrong is recorded and skipped.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from .client import ModelClient, image_part, text_part
from .signals import yes_probability

DEFAULT_AUTO = {
    "repair": True,         # settle flagged doubts with the model
    "judge": True,          # approve what is clean
    "approve_bar": 0.8,     # how much "yes" a claim needs to stay, and so how sure an approved caption is
    "verify": True,         # check each claim against the image before the caption is written
    "confirm_tags": True,   # Label Maker: settle doubtful tags with yes/no questions
}
MAX_ROUNDS = 2
MAX_DOUBTS = 8
MAX_CLAIMS = 80             # per image; a form that long is not one this stage was made for


def auto_settings(snapshot_or_ds: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULT_AUTO, **(snapshot_or_ds.get("auto") or {})}


# -- repair ----------------------------------------------------------------

def doubts(signals: dict[str, Any]) -> list[dict[str, str]]:
    """Every open doubt about this caption as {"field", "message"}, worst first, one per field and kind."""
    found: list[tuple[float, str, str]] = []
    for item in (signals.get("tags") or {}).get("items") or []:
        found.append((item.get("score", 1.0) + 1, item.get("field") or "", item["message"]))
    for item in (signals.get("checks") or {}).get("items") or []:
        found.append((item.get("score", 0.5) + 0.5, item.get("field") or "", item["message"]))
    for item in (signals.get("uncertain") or {}).get("items") or []:
        other = ", ".join(a["word"] for a in item.get("alternatives") or [] if a.get("word")) or "something else"
        found.append((item.get("score", 0.3), item.get("field") or "",
                      f"{item.get('field_name') or item.get('field')}: wrote \"{item.get('word')}\" but nearly wrote {other}"))
    found.sort(key=lambda entry: -entry[0])
    out, seen = [], set()
    for _, field, message in found:
        if (field, message) not in seen:
            seen.add((field, message))
            out.append({"field": field, "message": message})
    return out[:MAX_DOUBTS]


def repair_request(open_doubts: list[dict[str, str]]) -> str:
    """What the model is asked, in place of a person typing into Sweet Talk."""
    lines = "\n".join(f"- {d['message']}" for d in open_doubts)
    return ("Settle these doubts by looking at the image again. For each one, decide what the image really shows and "
            "correct the field if it is wrong. If the field is right, leave it exactly as it is; a tag or a second "
            "opinion can be the one that is wrong. Change nothing else.\n" + lines)


# -- sentences ---------------------------------------------------------------

def sentences(text: str) -> list[str]:
    """Split the way the trainer does: after . ! or ? followed by a space, keeping quoted text whole."""
    parts, start, quoted = [], 0, False
    for n, char in enumerate(text):
        if char == '"':
            quoted = not quoted
        elif char in ".!?" and not quoted and (n + 1 == len(text) or text[n + 1] == " "):
            piece = text[start:n + 1].strip()
            if piece:
                parts.append(piece)
            start = n + 1
    rest = text[start:].strip()
    return parts + ([rest] if rest else [])


def without(body: str, removed: list[str]) -> str:
    return " ".join(s for s in sentences(body) if s not in set(removed))


# -- verify: one claim at a time, before the caption is written --------------

CLAIM_SYSTEM = (
    "You check one statement about one image. Say yes only when the image clearly shows exactly what the statement "
    "says. Say no when any part of it is wrong, when the thing is not in the image, or when it cannot be seen well "
    "enough to be sure. Answer with one word: yes or no."
)
EMPTY = ("none", "n/a", "nothing", "")


def claims(value: str) -> list[str]:
    """One field's notes as single claims. The look step writes phrases separated by semicolons; a model that
    writes sentences or a comma list instead is split at those. Text in quotation marks is never split."""
    value = " ".join(str(value or "").split())
    if value.lower().strip(". ") in EMPTY:
        return []

    def split(text: str, marks: str) -> list[str]:
        parts, start, quoted = [], 0, False
        for n, char in enumerate(text):
            if char == '"':
                quoted = not quoted
            elif not quoted and char in marks and (char == ";" or n + 1 == len(text) or text[n + 1] == " "):
                parts.append(text[start:n])
                start = n + 1
        return [p.strip(" .;") for p in parts + [text[start:]] if p.strip(" .;")]

    parts = split(value, ";.!?")
    if len(parts) == 1 and parts[0].count(",") >= 2:
        # One long comma list ("long red hair, blue eyes, pale skin"): each item is its own claim.
        parts = [re.sub(r"^and\s+", "", p) for p in split(parts[0], ",")]
    out = []
    for part in parts:
        quotes = re.findall(r'"[^"]*"', part)
        left = re.sub(r'"[^"]*"', "", part)
        if len(quotes) >= 2 and len(re.findall(r"[A-Za-z]{3,}", left)) <= 1:
            # Several pieces of visible text in one breath ('"IT IS" "WINDY"', '"A" and "B"'): each is its own
            # claim, so one misread word does not cost the text that was read right.
            out += quotes
        else:
            out.append(part)
    return out


_VAGUE = re.compile(r"\b(?:objects?|something|items?|things?)\b|\w-like\b", re.I)


def vague(claim: str) -> bool:
    """A claim that names no thing ("a large white object", "a cat-like creature") is the Captioner not knowing
    what it is looking at. It can stay, but only on a surer yes."""
    return bool(_VAGUE.search(re.sub(r'"[^"]*"', "", claim)))


def core(claim: str) -> str:
    """The plain middle of a long claim: "a necklace with an orange pendant and two beads" is, at its core,
    "a necklace". When the whole claim is refused, the core may still be true. "" when there is nothing shorter."""
    quoted, cut = False, len(claim)
    for n, char in enumerate(claim):
        if char == '"':
            quoted = not quoted
        elif not quoted and (char == "," or claim.startswith((" with ", " and ", " while ", " that ", " which "), n)):
            cut = n
            break
    short = claim[:cut].strip(" ,;")
    return short if cut < len(claim) and len(short.split()) >= 2 else ""


def join_claims(parts: list[str]) -> str:
    return "; ".join(parts) if parts else "none"


def claim_messages(image_url: str, item: dict[str, Any], claim: str) -> list[dict[str, Any]]:
    """Image first, then the question, so the server reads the image once for all of an image's claims."""
    # For a description written in one pass, the claim is one of its sentences, and the field's own text is a long
    # list of everything a description covers, which would only get in the way of a yes or no.
    holds = "one sentence from a description of this image" if item.get("direct") else item["holds"]
    question = (f"Field: {item['name']} ({holds}).\nClaim: {claim}\n"
                "Does the image clearly show this? Answer yes or no.")
    return [{"role": "system", "content": CLAIM_SYSTEM},
            {"role": "user", "content": [image_part(image_url), text_part(question)]}]


async def prune_fields(client: ModelClient, snapshot: dict[str, Any], image_url: str, items: list[dict[str, Any]],
                       fields: dict[str, str], bar: float,
                       doubted: Callable[[str], bool] | None = None,
                       backed: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """Ask the Taste Tester yes or no about every claim in the given fields, and take out what it will not confirm.

    `items` are the recipe's field definitions to check. `doubted` marks a claim that names something the
    tagger did not see at all; such a claim needs a surer yes to stay, and so does one that names no thing
    ("a white object"). `backed` marks a claim that says what a tag the tagger was sure of says: there the
    Captioner and the tagger agree, two against one, and the claim stays whatever the Taste Tester answers. Returns
    {"fields", "values", "pruned", "asked", "measured", "refused", "seconds"}: the fields as they stand after,
    the lowest "yes" among each field's remaining claims, and what was taken out as "Field: claim".
    When more than half of all claims are refused, that is a Taste Tester misreading the image and not a
    set of notes that bad, so nothing is changed and "refused" says so.
    """
    started = time.monotonic()
    sampling = {**snapshot["sampling"], "temperature": 0.0}
    asked: list[tuple[dict[str, Any], str, float]] = []
    measured = True
    items = [item for item in items if item.get("check", True)]

    async def ask(item: dict[str, Any], claim: str) -> float:
        nonlocal measured
        reply = await client.complete(snapshot["verifier_model"], claim_messages(image_url, item, claim),
                                      sampling=sampling, max_tokens=4, want_logprobs=True, top_logprobs=10)
        p, exact = yes_probability(reply.text, reply.tokens)
        measured = measured and exact
        return p

    # A sure tag can stand behind a short claim ("green eyes"). A whole sentence says several things, and one
    # tag behind one of them says nothing for the rest, so sentences are judged by the Taste Tester alone.
    prose = {id(item) for item in items if item.get("direct")}
    current: list[dict[str, Any]] = [{}]

    def is_backed(claim: str) -> bool:
        return bool(backed) and id(current[0]) not in prose and backed(claim)

    def stays(claim: str, p: float) -> bool:
        if is_backed(claim):
            return True
        return p >= (max(bar, 0.9) if vague(claim) or (doubted and doubted(claim)) else bar)

    def worth(claim: str, p: float) -> float:
        return max(p, bar) if is_backed(claim) else p

    trimmed: list[str] = []
    for item in items:
        current[0] = item
        for claim in claims(fields.get(item["key"], "")):
            if len(asked) >= MAX_CLAIMS:
                break
            p = await ask(item, claim)
            # In prose, a core of two or three words ("A girl") is not a sentence worth keeping in place of one.
            short_ok = core(claim) and (not item.get("direct") or len(core(claim).split()) >= 5)
            if not stays(claim, p) and short_ok:
                # One wrong detail should not cost the whole thing: "teal hair with yellow streaks" may be
                # refused for the streaks. The plain core is asked on its own, and kept if it is confirmed.
                short = core(claim)
                p_short = await ask(item, short)
                if stays(short, p_short):
                    trimmed.append(f"{item['name']}: {claim} (kept: {short})")
                    claim, p = short, p_short
            asked.append((item, claim, p))

    out: dict[str, Any] = {"fields": dict(fields), "values": {}, "pruned": [], "asked": len(asked), "measured": measured,
                           "refused": False, "opening": "", "seconds": 0.0}
    shortened = {note.rsplit(" (kept: ", 1)[1][:-1] for note in trimmed}
    gone = []
    for item, claim, p in asked:
        current[0] = item
        if not stays(claim, p):
            gone.append((item, claim))
    if asked and len(gone) * 2 > len(asked):
        out.update(refused=True, seconds=time.monotonic() - started,
                   values={item["key"]: min(p for i, _, p in asked if i is item) for item, _, _ in asked})
        return out
    for item in items:
        current[0] = item
        mine = [(claim, p) for i, claim, p in asked if i is item]
        if not mine:
            continue
        kept = [(claim, p) for claim, p in mine if stays(claim, p)]
        if item.get("direct") and mine and not stays(*mine[0]):
            # The opening sentence of a description says who or what the rest is about. Without it the rest
            # reads "She wears...", so it stays, and the caption is left for a person to look at.
            kept = [mine[0]] + kept
            out["opening"] = mine[0][0]
        if len(kept) != len(mine) or any(claim in shortened for claim, _ in kept):
            if item.get("direct"):
                # A description written in one pass is prose: what is left is put back together as sentences.
                out["fields"][item["key"]] = " ".join(c if c[-1] in '.!?"' else c + "." for c, _ in kept) or "none"
            else:
                out["fields"][item["key"]] = join_claims([claim for claim, _ in kept])
            out["pruned"] += [f"{item['name']}: {claim}" for claim, p in mine if not stays(claim, p) and claim != out["opening"]]
        if kept:
            out["values"][item["key"]] = min(worth(claim, p) for claim, p in kept)
    out["pruned"] += trimmed
    out["seconds"] = time.monotonic() - started
    return out


_SMALL = {"a", "an", "the", "of", "on", "over", "own", "in", "at", "to", "with", "up", "and"}


def tag_backing(tags: list[str], scores: dict[str, float], settled: set[str], sure: float = 0.85) -> Callable[[str], bool] | None:
    """A test for "this claim says what one of the image's tags says, and the tagger was sure of that tag".

    Only tags of two or more words count ("green eyes", "hair over one eye"): a one-word tag such as "holding"
    is too loose to stand behind a whole claim. A tag a person typed or the tag check corrected counts as sure.
    None when the image has no such tags."""
    same = lambda tag: " ".join(tag.lower().replace("_", " ").split())
    stem = lambda word: word[:-1] if len(word) > 3 and word.endswith("s") else word
    known = {same(t): float(s) for t, s in (scores or {}).items()}
    strong = []
    for tag in tags:
        name = same(tag)
        words = [stem(w) for w in re.findall(r"[a-z0-9]+", name) if w not in _SMALL]
        if len(name.split()) >= 2 and len(words) >= 2 and (name in settled or known.get(name, 0.0) >= sure):
            strong.append(set(words))
    if not strong:
        return None

    def backed(claim: str) -> bool:
        said = {stem(w) for w in re.findall(r"[a-z0-9]+", claim.lower())}
        return any(words <= said for words in strong)

    return backed


def tagger_doubts(known: set[str] | None, seen: dict[str, float], tags: list[str]) -> Callable[[str], bool] | None:
    """The tagger as a second witness. Returns a test for "this claim names something the tagger knows and gave no
    weight at all on this image", or None when there is nothing to go on (no tagger on disk, image never tagged).

    `known` is every tag the tagger has, `seen` the ones it gave any real weight here, `tags` the tag file.
    """
    if not known or not seen:
        return None
    same = lambda tag: " ".join(tag.lower().replace("_", " ").split())
    present = {same(t) for t in seen} | {same(t) for t in tags}
    absent = {same(t) for t in known} - present
    # A claim that uses a word the tagger did see is about a thing that is there, whatever else it says of it.
    present_words = {word for tag in present for word in tag.split()}

    def doubted(claim: str) -> bool:
        words = re.findall(r"[a-z][a-z'-]+", claim.lower())
        for size in (3, 2, 1):
            for start in range(len(words) - size + 1):
                phrase = " ".join(words[start:start + size])
                single = phrase[:-1] if size == 1 and phrase.endswith("s") else phrase
                for candidate in {phrase, single}:
                    if len(candidate) >= 4 and candidate in absent and not (size == 1 and candidate in present_words):
                        return True
        return False

    return doubted


# -- approve ---------------------------------------------------------------

def is_clean(signals: dict[str, Any], bar: float) -> bool:
    """Nothing in doubt: no flag of any kind, everything confirmed by the Taste Tester, no stage gone wrong.

    Claims taken out before the caption was written do not count against it: what is left was confirmed.
    A caption whose opening sentence failed a code check, or that came out very short, is left for a person."""
    if signals.get("error"):
        return False
    for kind in ("uncertain", "tags", "checks", "template"):
        if (signals.get(kind) or {}).get("items"):
            return False
    checks = signals.get("checks") or {}
    values = checks.get("values") or {}
    if not checks.get("available") or not values or min(values.values()) < bar:
        return False
    auto = signals.get("auto") or {}
    return not auto.get("removed") and not auto.get("error") and not auto.get("flagged")
