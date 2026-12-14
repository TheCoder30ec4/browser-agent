"""Offline checks for two-model mode: the brain plans, Jev picks, and the code refuses anything not offered."""

import json
from unittest.mock import Mock

import httpx2
import pytest

from jev_ultrafast import brain, llm, model


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("LLM_MODEL", "LLM_TEXT_MODEL", "JEV_MODEL", "JEV_BASE_URL", "BRAIN_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JEV_API_KEY", "sk-or-secret")
    llm.get_jev_client.cache_clear()
    brain.checklist.cache_clear()


def page():
    return {
        "url": "https://shop.test/private?id=7", "title": "Shop", "text": "PAGE SECRET", "fingerprint": "f",
        "actions": [
            {"id": "e1", "kind": "fill", "node": 1, "label": "Search", "role": "searchbox", "value": ""},
            {"id": "e2", "kind": "click", "node": 2, "label": "Go", "role": "button"},
            {"id": "e3", "kind": "select", "node": 3, "label": "Size → Small", "role": "combobox", "value": "s",
             "current_value": "Any"},
            {"id": "e4", "kind": "select", "node": 3, "label": "Size → Large", "role": "combobox", "value": "l",
             "current_value": "Any"},
            {"id": "wait", "kind": "wait", "label": "Wait"},
        ],
    }


def step(action, target=None, value=None, finished=False):
    return json.dumps({"finished": {"1": finished}, "action": action, "target": target, "value": value})


def models(monkeypatch, steps, picks=(), items=("Find a mug",)):
    """Scripted replies. Returns the chat mock and the bodies sent to Jev."""
    chat = Mock(side_effect=[(json.dumps({"items": list(items)}), {}), *((s, {}) for s in steps)])
    sent, picks = [], list(picks)

    def jev(body):
        sent.append(body)
        return {"answers": {"target": {"choice": picks.pop(0), "confidence": 0.9}}, "usage": {"cost": 0.1}}

    monkeypatch.setattr(llm, "brain_chat", chat)
    monkeypatch.setattr(llm, "jev", jev)
    monkeypatch.setattr(llm, "decide", Mock(side_effect=AssertionError("/decide must not be used")))
    return chat, sent


def test_brain_supplies_text_and_jev_picks_only_among_text_fields(monkeypatch):
    chat, sent = models(monkeypatch, [step("type", "Search", "blue\nmug")], ["1"])
    d = model.choose(page(), "Find a blue mug", [])
    assert (d["choice"], d["operation"], d["text"]) == ("e1", "TYPE_TEXT", "blue mug")
    assert set(sent[0]["questions"]["target"]["criteria"]) == {"1", "none"}
    assert d["request"]["jev"]["confidence"] == 0.9
    assert chat.call_count == 2


def test_jev_picks_a_dropdown_option(monkeypatch):
    _chat, sent = models(monkeypatch, [step("select", "Size", "Large")], ["3:2"])
    assert model.choose(page(), "Large mug", [])["choice"] == "e4"
    assert set(sent[0]["questions"]["target"]["criteria"]) == {"3:1", "3:2", "none"}


def test_page_text_and_address_are_not_sent_to_jev(monkeypatch):
    _chat, sent = models(monkeypatch, [step("click", "Go")], ["2"])
    model.choose(page(), "Find a mug", [])
    assert "PAGE SECRET" not in json.dumps(sent) and "shop.test" not in json.dumps(sent)


def test_none_gets_one_more_try_and_tells_the_brain(monkeypatch):
    chat, _sent = models(monkeypatch, [step("click", "Buy"), step("click", "Go")], ["none", "2"])
    assert model.choose(page(), "Find a mug", [])["choice"] == "e2"
    assert 'REFUSED, not done: click "Buy"' in chat.call_args.args[0][1]["content"]


def test_a_step_refused_every_time_executes_nothing(monkeypatch):
    models(monkeypatch, [step("click", "Buy")] * model.ATTEMPTS, ["none"] * model.ATTEMPTS)
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(page(), "Find a mug", [])


@pytest.mark.parametrize("pick", ["1", "99", None, ["2"]])
def test_an_unoffered_jev_choice_executes_nothing(monkeypatch, pick):
    models(monkeypatch, [step("click", "Go")], [pick])
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(page(), "Find a mug", [])


@pytest.mark.parametrize("value", [None, "", "\u0000", "x" * 3000])
def test_unusable_text_is_not_typed(monkeypatch, value):
    models(monkeypatch, [step("type", "Search", value)] * model.ATTEMPTS, ["1"] * model.ATTEMPTS)
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(page(), "Find a mug", [])


@pytest.mark.parametrize("reply", ["", "{}", "[]", "null", step("buy"), '{"finished":{},"action":"click"}'])
def test_an_invalid_brain_reply_executes_nothing(monkeypatch, reply):
    _chat, sent = models(monkeypatch, [reply, reply])
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(page(), "Find a mug", [])
    assert not sent


def test_done_counts_only_when_every_item_is_finished(monkeypatch):
    models(monkeypatch, [step("done", finished=True)])
    assert model.choose(page(), "Find a mug", [])["choice"] == "DONE"


def test_done_with_an_unfinished_item_is_refused(monkeypatch):
    chat, _sent = models(monkeypatch, [step("done"), step("click", "Go")], ["2"])
    assert model.choose(page(), "Find a mug", [])["choice"] == "e2"
    assert "REFUSED, not done: done: these items" in chat.call_args.args[0][1]["content"]


def test_checklist_is_written_once_and_falls_back_to_the_goal(monkeypatch):
    chat = Mock(return_value=("not json", {}))
    monkeypatch.setattr(llm, "brain_chat", chat)
    assert brain.checklist("Find a mug") == brain.checklist("Find a mug") == ("Find a mug",)
    assert chat.call_count == 1


def test_jev_client_is_separate_and_errors_hide_the_key(monkeypatch):
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cf-secret")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(401, json={"error": {"message": "bad sk-or-secret"}})

    client = llm.make_jev_client(http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    monkeypatch.setattr(llm, "get_jev_client", lambda: client)
    with pytest.raises(RuntimeError, match="Jev decision failed: HTTP 401") as caught:
        llm.jev({"state": {}, "questions": {}})
    assert "secret" not in str(caught.value)
    assert str(seen[0].url) == "https://openrouter.ai/api/v1/systemone"
    assert not any(name.startswith("cf-") for name in seen[0].headers)
    assert json.loads(seen[0].content)["model"] == "typesafe/jev-1.14"


def test_same_named_elements_carry_nearby_text_and_the_brain_hears_why_an_action_failed(monkeypatch):
    chat, sent = models(monkeypatch, [step("click", "Go")], ["2"])
    state = page()
    state["actions"][1]["near"] = "Blue mug 9 EUR Go"
    history = [{"kind": "click", "action": "Home", "url": "https://shop.test/a"}]
    model.choose(state, "Find a mug", history, notice="covered")
    assert 'next to "Blue mug 9 EUR Go"' in sent[0]["questions"]["target"]["criteria"]["2"]
    prompt = chat.call_args.args[0][1]["content"]
    assert "REFUSED, not done: covered" in prompt and "https://shop.test/a" in prompt


@pytest.mark.parametrize(
    "last, offered",
    [
        ({"kind": "fill", "action": "Search", "text": "mug"}, {"1", "2", "3", "none"}),
        ({"kind": "click", "action": "Home"}, {"1", "2", "3", "4", "none"}),
    ],
)
def test_after_typing_only_the_button_of_the_filled_form_is_offered(monkeypatch, last, offered):
    _chat, sent = models(monkeypatch, [step("click", "Go")], ["2"])
    state = page()
    state["actions"] = [
        {"id": "e1", "kind": "fill", "node": 1, "label": "Search", "role": "searchbox", "value": "mug", "form": 10},
        {"id": "e2", "kind": "click", "node": 1, "label": "Open Search", "role": "searchbox", "value": "mug",
         "form": 10},
        {"id": "e3", "kind": "click", "node": 2, "label": "Go", "role": "button", "form": 10},
        {"id": "e4", "kind": "fill", "node": 3, "label": "Search", "role": "searchbox", "value": "", "form": 20},
        {"id": "e5", "kind": "click", "node": 3, "label": "Open Search", "role": "searchbox", "value": "", "form": 20},
        {"id": "e6", "kind": "click", "node": 4, "label": "Go", "role": "button", "form": 20},
    ]
    assert model.choose(state, "Find a mug", [last])["choice"] == "e3"
    assert set(sent[0]["questions"]["target"]["criteria"]) == offered
