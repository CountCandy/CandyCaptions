"""A small fake OpenAI-style model server, so tests and demos need no GPU.

It cannot see images (only whether one is black and white). It answers each of the app's prompts in a way that
shows what the request held, and it misbehaves on request: put one of these words in an image's tag file or hint.

    In the tag check (Prompt C): mock_wrong is removed, mock_unsure is kept but doubted, mock_skip is left
    unplaced, and mock_lines breaks the four lines. Tag notes understand "remove X", "add X" and "keep X".
    In the caption step: mock_error is an HTTP 500, mock_loop repeats itself, mock_same ignores the seed.
    In Sweet Talk: "replace A with B" is applied to the last caption; mock_label puts "Caption:" in front.

Run it with ``candycaption mock`` and point the Candy Shop tab at http://localhost:1234/v1.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

TOKEN_RE = re.compile(r"\s*(?:[A-Za-z0-9]+|[^A-Za-z0-9\s])|\s+$")


def _texts_and_image(messages: list[dict[str, Any]]) -> tuple[str, str | None]:
    """All text in the request, and the first image URL if there is one."""
    texts, image = [], None
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
            continue
        for part in content or []:
            if part.get("type") in ("text", "input_text", "output_text"):
                texts.append(part.get("text", ""))
            elif part.get("type") == "image_url":
                image = image or part["image_url"]["url"]
            elif part.get("type") == "input_image":
                image = image or part.get("image_url")
    return "\n".join(texts), image


def tokenize(text: str, unsure: dict[str, tuple[str, float]] | None = None) -> list[dict[str, Any]]:
    out, pending = [], dict(unsure or {})
    for piece in TOKEN_RE.findall(text):
        word = piece.strip()
        entry = {"token": piece, "logprob": -0.02, "top_logprobs": [{"token": piece, "logprob": -0.02}]}
        if word in pending:
            alt, p = pending.pop(word)
            lead = piece[: len(piece) - len(piece.lstrip())]
            entry["logprob"] = math.log(1 - p - 0.03)
            entry["top_logprobs"] = [{"token": piece, "logprob": entry["logprob"]}, {"token": lead + alt, "logprob": math.log(p)}]
        out.append(entry)
    return out


def create_app(*, chat_logprobs: bool = True, responses: bool = True, responses_base64: bool = True,
               api_key: str | None = None, delay: float = 0.0, strict_stream: bool = True,
               thinks: bool = False, thinking_switches: tuple[str, ...] = ("reasoning_effort", "chat_template_kwargs"),
               thinking_tokens: int = 400, responses_reasoning: bool = True) -> FastAPI:
    """`thinks` is the server-side setting; `thinking_switches` are the per-request fields this server obeys.
    Thinking costs `thinking_tokens` out of the request's token limit, as it does on a real server."""
    app = FastAPI(title="CandyCaption mock model server")
    state: dict[str, Any] = {"requests": []}
    app.state.mock = state

    def answer(body: dict[str, Any], messages: list[dict[str, Any]], schema_name: str | None,
               schema: dict[str, Any] | None) -> tuple[int, str, dict[str, tuple[str, float]]]:
        text, image = _texts_and_image(messages)
        lower = text.lower()

        def is_gray(url: str | None) -> bool:
            """The one thing the mock can see: whether an image is black and white."""
            if not url or not url.startswith("data:"):
                return False
            import base64
            import io

            from PIL import Image, ImageStat

            with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as img:
                return ImageStat.Stat(img.convert("HSV")).mean[1] < 6

        if schema_name == "style_note":
            note = "monochrome pencil sketch with rough hatching" if is_gray(image) else "digital illustration with clean line work and flat shading"
            return 200, json.dumps({"style": note}), {}

        if lower.startswith("you are given style notes"):
            return 200, "Digital illustration with clean line work and flat shading. Colors are saturated and evenly lit.", {}

        if "made in that same rendering style" in lower:
            odd = is_gray(image)
            return 200, "no" if odd else "yes", {"__yes__": ("", 0.06 if odd else 0.95)}

        if "how does the first image differ" in lower:
            return 200, "The first image is a monochrome pencil sketch, while the others are flat-colored digital illustrations.", {}

        if lower.startswith("you correct one caption"):
            # Sweet Talk: "replace A with B" is done to the last caption, anything else changes nothing.
            # "mock_label" puts a label before the caption, as some models do.
            caption = re.search(r"^Caption: (.*)$", text, re.M).group(1)
            replies = [m["content"] for m in messages if m["role"] == "assistant"]
            base = replies[-1] if replies else caption
            last = messages[-1]["content"]
            says = last if isinstance(last, str) else " ".join(p.get("text", "") for p in last if p.get("type") == "text")
            says = says.split("The owner says:", 1)[-1].strip()
            swap = re.search(r"replace (.+?) with (.+?)\.?$", says, re.I)
            if swap:
                base = base.replace(swap.group(1), swap.group(2))
            return 200, ("Caption: " + base) if "mock_label" in says else base, {}

        if lower.startswith("you check the tags of one image"):
            # Prompt C. In the tag list: mock_wrong is removed, mock_unsure is kept but doubted, mock_skip is left
            # out of every line (not placed), and mock_lines makes the reply something other than the four lines.
            # Tag notes (the next user turn) understand "remove X", "add X" and "keep X", one per sentence or line.
            listed = [t.strip() for t in re.search(r"^Tags: (.*)$", text, re.M).group(1).split(",") if t.strip()]
            if "mock_lines" in listed:
                return 200, "Here is what I think about these tags: most of them look fine.", {}
            keep = [t for t in listed if t not in ("mock_wrong", "mock_skip")]
            remove = [t for t in listed if t == "mock_wrong"]
            add: list[str] = []
            notes = [m for m in messages if m.get("role") == "user"][1:]
            if notes:
                said = notes[-1]["content"] if isinstance(notes[-1]["content"], str) else notes[-1]["content"][-1]["text"]
                for verb, tag in re.findall(r"\b(remove|add|keep)\s+([^.;\n]+)", said, re.I):
                    tag = tag.strip()
                    if verb.lower() == "remove":
                        keep, remove = [t for t in keep if t != tag], remove + ([tag] if tag not in remove else [])
                    elif verb.lower() == "add":
                        add.append(tag)
                    else:
                        remove = [t for t in remove if t != tag]
                        keep += [tag] if tag not in keep else []
            unsure = [t for t in keep if t == "mock_unsure"]
            line = lambda items: ", ".join(items) if items else "none"      # noqa: E731
            return 200, f"KEEP: {line(keep)}\nREMOVE: {line(remove)}\nADD: {line(add)}\nUNSURE: {line(unsure)}", {}

        if lower.startswith("you are a strict danbooru tag auditor"):
            # The hybrid systems' audit. A candidate with "mock wrong" in it is removed; "mock json" among the
            # candidates makes the reply something other than JSON. Every conflict group gets its first tag, the
            # viewpoint is "from above" and the framing "full body". "mock menu" picks a viewpoint and a framing
            # that are not in the menus, "mock stray" asks to remove a tag that was not listed, "mock level"
            # picks "straight-on" beside "from above", and "mock sections" answers in the older sectioned shape.
            if "mock json" in lower:
                return 200, "These tags all look plausible to me.", {}
            simple = re.search(r"^Candidate tags: (.*)$", text, re.M)
            if simple:
                listed = [t.strip() for t in simple.group(1).split(",") if t.strip() and t.strip() != "(none)"]
            else:
                block = text.split("Candidate tags to audit:", 1)[-1].split("\n\n", 1)[0]
                listed = [line.split(" [", 1)[0].strip() for line in block.splitlines() if " [" in line]
            groups = {}
            if "Conflict groups (pick" in text:
                for line in text.split("Conflict groups (pick", 1)[1].split("\n\n", 1)[0].splitlines()[1:]:
                    name, _, members = line.partition(": ")
                    groups[name] = [members.split(",")[0].strip()]
            remove = [t for t in listed if "mock wrong" in t] + (["not in the list"] if "mock stray" in lower else [])
            # The gaze: the first of the taggers' suggestions, or none. "mock no gaze" answers as an older prompt would.
            looks = re.search(r"Gaze menu \(pick 0 to 2\): .*\nThe taggers suggested:\n(.+)", text)
            gaze = [looks.group(1).split(" [", 1)[0].strip()] if looks else []
            answer = {"remove": remove, "conflicts": groups, "gaze": gaze,
                      "viewpoint": ["from above", "sideways"] if "mock menu" in lower else ["from above", "straight-on"] if "mock level" in lower else ["from above"],
                      "framing": "extreme close-up" if "mock menu" in lower else "full body"}
            if simple:
                answer.pop("conflicts")
            if "Gaze menu" not in text or "mock no gaze" in lower:
                answer.pop("gaze")
            if "mock sections" in lower:
                answer["objects_setting"] = {"remove": answer.pop("remove")}
            return 200, "```json\n" + json.dumps(answer) + "\n```", {}

        if lower.startswith("you decide which of an owner's own tags belong on one image") or lower.startswith("you decide which style tags fit one image"):
            # Your own tags. A listed tag whose meaning has "mock yes" is present, "mock no" absent; "mock flip" is
            # present on an odd seed only; "mock_prose" anywhere answers without JSON. Any other tag is present.
            if "mock_prose" in text:
                return 200, "I think the horns are there.", {}
            seed = int(body.get("seed") or 1)
            present, absent = [], []
            for line in re.split(r"The (?:owner's|style) tags and what each means:", text, maxsplit=1)[-1].split("\n\n", 1)[0].splitlines():
                name, _, meaning = line.strip().lstrip("- ").partition(":")
                if not name.strip():
                    continue
                yes = "mock no" not in meaning and ("mock flip" not in meaning or seed % 2 == 1)
                (present if yes else absent).append(name.strip())
            return 200, json.dumps({"present": present, "absent": absent}), {}
        if lower.startswith("you are a strict fact checker for image captions"):
            # Bad Apples' critic. "mock_bad" in the caption is reported; "mock_loose" quotes words that are not there;
            # "mock_prose" answers without JSON. A request that carries tags says so in a low issue.
            caption = text.split("Caption to check:", 1)[-1].split("\n\n", 1)[0].strip()
            if "mock_prose" in caption:
                return 200, "The caption looks fine to me.", {}
            issues = []
            if "mock_bad" in caption:
                issues.append({"category": "color", "severity": "high", "quote": "mock_bad", "problem": "The image shows two plain squares."})
            if "mock_loose" in caption:
                issues.append({"category": "hallucination", "severity": "high", "quote": "words that are nowhere", "problem": "Not in the image."})
            if "Tags for this image" in text and "mock_tagged" in caption:
                issues.append({"category": "gaze", "severity": "low", "quote": "mock_tagged", "problem": "The tags were given."})
            return 200, json.dumps({"ok": not issues, "issues": issues}), {}
        if lower.rstrip().endswith("say ok."):
            return 200, "ok", {}

        if "fill in the fact sheet for this image" in lower:
            # Step 1 of a two-step caption recipe: a fact sheet that shows what the request held. It must hold an
            # image and no tags. "mock_sheet_error" in a hint fails it; "mock_bw" makes the image black and white.
            if "mock_sheet_error" in lower:
                return 500, "mock server error", {}
            hint = re.search(r"^Note from the owner: (.*)$", text, re.M)
            facts = re.search(r"^Facts about every image in this dataset, from the owner: (.*)$", text, re.M)
            lines = [f"COLOR MODE: {'black and white' if 'mock_bw' in lower else 'full color'}",
                     "STYLE AND MEDIUM: flat digital drawing",
                     "FRAMING AND CROP: two squares, centered, nothing cut off",
                     f"SUBJECT: two squares, seed {int(body.get('seed') or 0)}",
                     "CLOTHING AND ACCESSORIES: none",
                     "POSE, HANDS AND EXPRESSION: none",
                     f"BACKGROUND AND PROPS: a flat background{'; the owner says: ' + hint.group(1).strip() if hint else ''}",
                     f"TEXT: {'tags were sent' if re.search(r'^Tags: ', text, re.M) else 'none'}",
                     f"EFFECTS: {'no image was sent' if not image else 'none'}{'; dataset: ' + facts.group(1).strip() if facts else ''}"]
            return 200, "\n".join(lines), {}

        if ("write the caption for this image" in lower or "please describe this image in full detail" in lower
                or "write the caption from this fact sheet" in lower or "and write the final caption" in lower):
            # The new caption step: one paragraph, different for each seed, that shows what the request held.
            if "mock_loop" in lower:
                return 200, "The same sentence comes around again. " * 60, {}
            if "mock_error" in lower:
                return 500, "mock server error", {}
            tags_line = re.search(r"(?:^Tags|following tags): (.*)$", text, re.M)
            count = len([t for t in tags_line.group(1).split(",") if t.strip()]) if tags_line else 0
            hint = re.search(r"^Note from the owner: (.*)$", text, re.M)
            words = ["quiet", "bright", "plain", "busy"]
            sentence = f"A {words[int(body.get('seed') or 0) % len(words)]} drawing of two squares on a flat background."
            sentence += f" The request listed {count} tags." if count else " The request listed no tags."
            if "write the caption from this fact sheet" in lower or "and write the final caption" in lower:
                # Step 2: the fact sheet, with the image again or (the recipe's choice) without it.
                sheet = re.search(r"^SUBJECT: (.*)$", text, re.M)
                sentence += f" Written from a fact sheet ({sheet.group(1).strip() if sheet else 'missing'})" \
                            f"{', with an image' if image else ', with no image'}."
            if hint:
                sentence += f" The owner's hint says: {hint.group(1).strip()}"
            # A name the request gives for the character is used, unless the hint says "mock_noname".
            called = re.search(r"^The character's name is (\S+?)\. ", text, re.M)
            if called and "mock_noname" not in lower:
                sentence = f"{called.group(1)} is shown. {sentence}"
            if "mock_same" in lower:
                sentence = "A drawing that reads the same whatever the seed."
            return 200, sentence, {}

        if image:
            return 200, "Red and blue squares on white.", {}
        return 200, "ok", {}

    def thinking(body: dict[str, Any]) -> bool:
        if "reasoning_effort" in thinking_switches:
            effort = body.get("reasoning_effort") or (body.get("reasoning") or {}).get("effort")
            if effort:
                return effort != "none"
        if "chat_template_kwargs" in thinking_switches and "enable_thinking" in (body.get("chat_template_kwargs") or {}):
            return bool(body["chat_template_kwargs"]["enable_thinking"])
        return thinks

    def with_logprobs(text: str, unsure: dict[str, tuple[str, float]]) -> list[dict[str, Any]]:
        if "__yes__" in unsure:
            p = unsure["__yes__"][1]
            pair = [{"token": "yes", "logprob": math.log(p)}, {"token": "no", "logprob": math.log(1 - p)}]
            pair.sort(key=lambda t: -t["logprob"])
            return [{"token": text, "logprob": pair[0]["logprob"], "top_logprobs": pair}]
        return tokenize(text, unsure)

    def unauthorized(request: Request) -> JSONResponse | None:
        if api_key and request.headers.get("authorization") != f"Bearer {api_key}":
            return JSONResponse({"error": {"message": "Invalid API key."}}, status_code=401)
        return None

    @app.get("/v1/models")
    async def models(request: Request):
        return unauthorized(request) or {"object": "list", "data": [{"id": "mock-captioner"}, {"id": "mock-verifier"}]}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        if (denied := unauthorized(request)):
            return denied
        body = await request.json()
        state["requests"].append({"path": "chat", "body": body})
        if strict_stream and "stream" not in body:
            return JSONResponse({"error": {"message": "stream must be set explicitly"}}, status_code=400)
        fmt = (body.get("response_format") or {}).get("json_schema") or {}
        status, text, unsure = answer(body, body["messages"], fmt.get("name"), fmt.get("schema"))
        if status != 200:
            return JSONResponse({"error": {"message": text}}, status_code=status)
        if delay:
            await asyncio.sleep(delay)
        tokens = with_logprobs(text, unsure) if text else []
        want = chat_logprobs and body.get("logprobs")
        thought, finish, spent = "", "stop", 0
        if thinking(body):
            thought, spent = "Let me look at this carefully before answering.", thinking_tokens
            if int(body.get("max_tokens") or 0) < thinking_tokens + len(tokens):
                text, tokens, finish = "", [], "length"       # the limit ran out while still thinking
        usage = {"prompt_tokens": 300, "completion_tokens": spent + len(tokens), "total_tokens": 300 + spent + len(tokens)}
        base = {"id": "mock", "object": "chat.completion", "created": int(time.time()), "model": body.get("model")}

        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": text}
            if thought:
                message["reasoning_content"] = thought
            choice: dict[str, Any] = {"index": 0, "message": message, "finish_reason": finish}
            if want:
                choice["logprobs"] = {"content": tokens}
            return {**base, "choices": [choice], "usage": usage}

        async def stream():
            if thought:
                first = {"index": 0, "delta": {"reasoning_content": thought}, "finish_reason": None}
                yield f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', 'choices': [first]})}\n\n"
            for tok in tokens:
                choice = {"index": 0, "delta": {"content": tok["token"]}, "finish_reason": None}
                if want:
                    choice["logprobs"] = {"content": [tok]}
                yield f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', 'choices': [choice]})}\n\n"
                if delay:
                    await asyncio.sleep(delay / max(1, len(tokens)))
            yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]})}\n\n"
            yield f"data: {json.dumps({**base, 'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/v1/responses")
    async def respond(request: Request):
        if (denied := unauthorized(request)):
            return denied
        if not responses:
            return JSONResponse({"error": {"message": "Unknown endpoint"}}, status_code=404)
        body = await request.json()
        state["requests"].append({"path": "responses", "body": body})
        if "reasoning" in body and not responses_reasoning:
            return JSONResponse({"error": {"message": "Unrecognized key: reasoning"}}, status_code=400)
        messages = body["input"] if isinstance(body["input"], list) else [{"role": "user", "content": body["input"]}]
        _, image = _texts_and_image(messages)
        if image and image.startswith("data:") and not responses_base64:
            return JSONResponse({"error": {"message": "image_url must be an http(s) URL"}}, status_code=400)
        fmt = (body.get("text") or {}).get("format") or {}
        status, text, unsure = answer(body, messages, fmt.get("name"), fmt.get("schema"))
        if status != 200:
            return JSONResponse({"error": {"message": text}}, status_code=status)
        part: dict[str, Any] = {"type": "output_text", "text": text}
        tokens = with_logprobs(text, unsure) if text else []
        if "message.output_text.logprobs" in (body.get("include") or []):
            part["logprobs"] = tokens
        output: list[dict[str, Any]] = [{"type": "message", "role": "assistant", "content": [part]}]
        status_word, spent = "completed", 0
        if thinking(body):
            spent = thinking_tokens
            output.insert(0, {"type": "reasoning", "summary": []})
            if int(body.get("max_output_tokens") or 0) < thinking_tokens + len(tokens):
                output, status_word = output[:1], "incomplete"
        return {"id": "mock", "object": "response", "status": status_word, "model": body.get("model"),
                "output": output, "usage": {"input_tokens": 300, "output_tokens": spent + len(tokens)}}

    return app


app = create_app()
