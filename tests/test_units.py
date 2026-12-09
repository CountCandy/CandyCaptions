import math

import pytest

from candycaption.backends import sampling_body
from candycaption.wordlists import DEFAULT_WORDLISTS


def token(text, p=0.98, alts=()):
    top = [{"token": text, "logprob": math.log(p)}] + [{"token": t, "logprob": math.log(q)} for t, q in alts]
    return {"token": text, "logprob": math.log(p), "top": top}


def test_yes_probability_measured_and_fallback():
    from candycaption.style import yes_probability

    p, measured = yes_probability("yes", [token("yes", 0.7, [("no", 0.2), ("maybe", 0.1)])])
    assert measured and p == pytest.approx(0.7 / 0.9)
    assert yes_probability("No.", None) == (0.0, False)
    assert yes_probability("Yes, it is", None) == (1.0, False)


def test_sampling_never_sends_what_a_backend_ignores():
    sampling = {"temperature": 0.3, "top_p": 0.95, "top_k": 40, "min_p": 0.05, "repeat_penalty": 1.05, "seed": 42, "thinking": False}
    lm = sampling_body("lmstudio", sampling, 800)
    assert "min_p" not in lm and "chat_template_kwargs" not in lm and lm["top_k"] == 40 and lm["max_tokens"] == 800
    assert sampling_body("llamacpp", sampling, 800)["min_p"] == 0.05
    assert "chat_template_kwargs" not in sampling_body("llamacpp", sampling, 800)     # thinking is decided per request
    assert "repetition_penalty" in sampling_body("vllm", sampling, 800)
    assert set(sampling_body("other", sampling, 800)) == {"temperature", "top_p", "seed", "max_tokens"}


@pytest.mark.parametrize("given,expected", [
    ("http://127.0.0.1:1234", "http://127.0.0.1:1234/v1"), ("http://localhost:1234/", "http://localhost:1234/v1"),
    ("localhost:1234", "http://localhost:1234/v1"), ("http://localhost:1234/v1/", "http://localhost:1234/v1"),
    ("https://example.com/api/v1", "https://example.com/api/v1"), ("", ""),
])
def test_a_bare_server_address_gets_v1(given, expected):
    from candycaption.client import normalize_base_url

    assert normalize_base_url(given) == expected


def test_thinking_is_switched_only_where_asked_and_gets_its_own_room():
    from candycaption.backends import thinking_plan

    on = {"thinking": True, "max_tokens_thinking": 3000}
    # A server with a switch: on where asked, explicitly off everywhere else, room only where it thinks.
    assert thinking_plan({"thinking_control": "reasoning_effort"}, on, True) == ({"reasoning_effort": "medium"}, 3000)
    assert thinking_plan({"thinking_control": "reasoning_effort"}, on, False) == ({"reasoning_effort": "none"}, 0)
    assert thinking_plan({"thinking_control": "chat_template_kwargs"}, {"thinking": False}, True) == (
        {"chat_template_kwargs": {"enable_thinking": False}}, 0)
    # No switch: nothing is sent. The model thinks or not as the server is set, so every request gets the room.
    assert thinking_plan({"thinking_control": None}, on, False) == ({}, 3000)
    assert thinking_plan({"thinking_control": None, "thinking_seen": True}, {"thinking": False}, False) == ({}, 2048)
    assert thinking_plan({"thinking_control": None}, {"thinking": False}, True) == ({}, 0)


def test_word_lists_saved_by_the_first_design_keep_only_the_jars_and_their_groups(data_dir):
    from candycaption.config import save_json
    from candycaption.wordlists import load_wordlists

    # The first design's word lists: the review signals' categories and tag map, with the tag groups inside it.
    old = {"categories": {"colours": [["red"]]}, "tag_map": {"attributes": {}, "tag_groups": [
        {"field": "style", "patterns": ["sketch"]}, {"field": "clothing", "patterns": ["*_dress"]}]},
        "leave_out": [{"id": "style", "name": "Style and medium", "tag_groups": ["style"], "tags": [], "phrases": []}]}
    save_json("wordlists.json", old)
    loaded = load_wordlists()
    assert loaded["leave_out"][0] == old["leave_out"][0] and loaded["tag_groups"] == [{"field": "style", "patterns": ["sketch"]}]
    assert [jar["id"] for jar in loaded["leave_out"]] == ["style", "ratings"]          # a jar built in since then joins the saved ones
    # Lists saved before the jars came over get them.
    save_json("wordlists.json", {"categories": {}, "tag_map": {}})
    loaded = load_wordlists()
    assert loaded["leave_out"] == DEFAULT_WORDLISTS["leave_out"] and loaded["tag_groups"] == DEFAULT_WORDLISTS["tag_groups"]


def test_the_first_designs_code_is_gone():
    """Piece 6 removed the field form, the prefills, the autopilot, the doubt scores and the old run."""
    import importlib.util

    for name in ("autopilot", "pipeline", "prefills", "signals", "filters", "runner"):
        assert importlib.util.find_spec(f"candycaption.{name}") is None, name


def test_old_defaults_move_once_and_chosen_values_stay(data_dir):
    """7 December: the character threshold went from 85% to 80% and the token limit from 512 to 1024."""
    from candycaption.config import load_settings, save_json, save_settings

    assert load_settings()["tagger_character"] == 0.80 and load_settings()["token_limit"] == 1024
    # A settings file saved before stores the old defaults: they move.
    save_json("settings.json", {"tagger_character": 0.85, "token_limit": 512, "tagger_general": 0.4})
    settings = load_settings()
    assert (settings["tagger_character"], settings["token_limit"], settings["tagger_general"]) == (0.80, 1024, 0.4)
    # Once saved, a value set back to 85% by hand stays.
    save_settings({**settings, "tagger_character": 0.85})
    assert load_settings()["tagger_character"] == 0.85
    # A value that was not the old default never moves.
    save_json("settings.json", {"tagger_character": 0.9, "token_limit": 768})
    assert (load_settings()["tagger_character"], load_settings()["token_limit"]) == (0.9, 768)
