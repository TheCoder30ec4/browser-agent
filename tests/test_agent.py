"""Offline contracts for a dynamic operation/target policy. No paid APIs."""

import json
import threading
import time
from copy import deepcopy
from unittest.mock import Mock

import pytest

from jev_ultrafast import agent as loop
from jev_ultrafast import browser as browser_module
from jev_ultrafast import model
from jev_ultrafast.browser import StalePage, browser_operation, fingerprint


@pytest.fixture(autouse=True)
def no_picture_pause(monkeypatch):
    monkeypatch.setattr(browser_module.capture, "resume_at", 0)


def page():
    state = {
        "url": "https://example.test/",
        "title": "Search",
        "text": "Search",
        "scroll": {"y": 0},
        "actions": [
            {"id": "e1", "kind": "fill", "label": "Search", "role": "textbox", "value": "", "node": 10},
            {"id": "e2", "kind": "click", "label": "Open Search", "role": "textbox", "value": "", "node": 10},
            {"id": "e3", "kind": "click", "label": "Go", "role": "button", "value": "", "node": 20},
            {"id": "wait", "kind": "wait", "label": "Wait"},
        ],
    }
    state["fingerprint"] = fingerprint(state)
    return state


def decision(action="e1"):
    return {
        "choice": action,
        "operation": "TYPE_TEXT",
        "target": "1",
        "text": "book",
        "reason": None,
        "omitted": 0,
        "model": "test",
        "latency_ms": 10,
        "usage": {},
    }


def reply(action, **extra):
    return {"action": action, "model": "test", "usage": {}, "latency_ms": 5, **extra}


def decide_with(monkeypatch, answer):
    sent = []

    def decide(body, session_id=None):
        sent.append(body)
        return answer

    monkeypatch.setattr(model.llm, "decide", decide)
    return sent


def test_one_index_per_node_with_operation_specific_targets():
    elements, targets, controls = model.action_space(page()["actions"])
    assert len(elements) == 2
    assert elements[0]["operations"] == ["TYPE_TEXT", "CLICK"]
    assert targets["TYPE_TEXT"]["1"]["id"] == "e1"
    assert targets["CLICK"]["1"]["id"] == "e2"
    assert targets["CLICK"]["2"]["id"] == "e3"
    assert "WAIT" in controls


def test_request_uses_the_decide_format(monkeypatch):
    sent = decide_with(monkeypatch, reply({"type": "click", "index": 2}))
    d = model.choose(page(), "Find a book", [{"operation": "TYPE_TEXT", "text": "x", "action": "Search"}])
    body = sent[0]
    assert body["instruction"] == "Find a book" and body["history"] == ["TYPE_TEXT x"]
    first = body["page"]["elements"][0]
    assert first["index"] == 1 and first["tag"] == "input" and first["operations"] == ["TYPE_TEXT", "CLICK"]
    assert first["label"] == first["name"] == first["text"] == "Search"
    assert body["page"]["elements"][1]["tag"] == "button"
    assert d["choice"] == "e3" and d["operation"] == "CLICK" and d["target"] == "2"


def test_click_on_an_editable_field_uses_its_open_action(monkeypatch):
    decide_with(monkeypatch, reply({"type": "click", "index": 1}))
    assert model.choose(page(), "Find a book", [])["choice"] == "e2"


def select_page():
    p = page()
    p["actions"] += [
        {"id": "e4", "kind": "select", "label": "Category → Design", "role": "combobox", "node": 40,
         "value": "design", "current_value": "All"},
        {"id": "e5", "kind": "select", "label": "Category → Art", "role": "combobox", "node": 40,
         "value": "art", "current_value": "All"},
    ]
    return p


def test_select_is_sent_with_options_and_matches_label_or_value(monkeypatch):
    sent = decide_with(monkeypatch, reply({"type": "select", "index": 3, "value": "Art"}))
    d = model.choose(select_page(), "Pick art", [])
    element = sent[0]["page"]["elements"][2]
    assert element["tag"] == "select" and element["options"] == ["Design", "Art"] and element["value"] == "All"
    assert d["choice"] == "e5" and d["target"] == "3:2"
    decide_with(monkeypatch, reply({"type": "select", "index": 3, "value": "design"}))
    assert model.choose(select_page(), "Pick design", [])["choice"] == "e4"


@pytest.mark.parametrize(
    "action",
    [
        {"type": "click", "index": 999},
        {"type": "click", "index": "1"},
        {"type": "click", "index": True},
        {"type": "click"},
        {"type": "select", "index": 1, "value": "x"},  # SELECT not offered for a text field
        {"type": "type", "index": 3, "text": "x"},  # TYPE_TEXT not offered for a button
        {"type": "select", "index": 3, "value": "Sculpture"},  # option never observed
        {"type": "select", "index": 3, "value": 5},
        {"type": "type", "index": 1, "text": ""},
        {"type": "type", "index": 1, "text": "x" * 2001},
        {"type": "type", "index": 1, "text": 7},
        {"type": "scroll_up"},  # control not offered on this page
        {"type": "teleport"},
        {"type": None},
    ],
)
def test_unoffered_or_malformed_actions_are_rejected(monkeypatch, action):
    decide_with(monkeypatch, reply(action))
    with pytest.raises(ValueError, match="Invalid decision; no action executed."):
        model.choose(select_page(), "Find a book", [])


@pytest.fixture(autouse=True)
def no_option_picker(monkeypatch):
    """The select fallback asks a model; offline it finds no usable option. No Jev key: /decide mode."""
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=('{"option":null}', {})))


def test_non_dict_action_is_rejected(monkeypatch):
    decide_with(monkeypatch, {"action": "click", "model": "m"})
    with pytest.raises(ValueError, match="Invalid decision"):
        model.choose(page(), "Find a book", [])


def test_typed_text_comes_from_the_reply(monkeypatch):
    decide_with(monkeypatch, reply({"type": "type", "index": 1, "text": "Alan Turing", "submit": True}))
    d = model.choose(page(), "Find a book", [])
    assert d["choice"] == "e1" and d["text"] == "Alan Turing" and d["operation"] == "TYPE_TEXT"


def test_quoted_task_text_still_uses_the_llm(monkeypatch):
    chat = Mock(return_value=('{"text":"Zurich"}', {}))
    monkeypatch.setattr(model.llm, "stream_chat", chat)
    context = {"goal": 'Fly from "Zurich" to London'}
    assert model.field_text(context, session_id="s") == "Zurich"
    assert chat.call_count == 1
    assert json.loads(chat.call_args.args[0][1]["content"])["goal"] == 'Fly from "Zurich" to London'


def test_scroll_and_wait_replies_map_to_controls(monkeypatch):
    p = page()
    p["actions"].insert(-1, {"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": 560})
    decide_with(monkeypatch, reply({"type": "scroll", "direction": "down"}))
    assert model.choose(p, "g", [])["choice"] == "scroll_down"
    decide_with(monkeypatch, reply({"type": "wait"}))
    assert model.choose(p, "g", [])["choice"] == "wait"
    decide_with(monkeypatch, reply({"type": "blocked"}))
    assert model.choose(p, "g", [])["choice"] == "BLOCKED"


@pytest.fixture
def runner():
    a = loop.Agent.__new__(loop.Agent)
    a.screenshots = False
    a.allowed_hosts = ["example.test"]
    a.forbidden = lambda _url: False
    a.max_steps = 30
    a.session_id = "s1"
    p = page()
    a.browser = Mock(fresh=Mock(return_value=True), observe=Mock(return_value=p))
    a.state = {
        "browser": a.browser,
        "page": p,
        "decision": decision(),
        "goal": "Find a book",
        "history": [],
        "decisions": [],
        "status": "predicted",
        "started_at": time.perf_counter(),
        "record": False,
    }
    return a


def test_stale_decision_is_consumed_before_any_mutation(runner):
    runner.state["browser"].act.side_effect = StalePage("Page changed")  # Browser.act checks freshness first.
    with pytest.raises(StalePage):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert runner.state["decision"] is None
    assert runner.state["history"] == []
    with pytest.raises(ValueError, match="Observe and choose"):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert runner.state["browser"].act.call_count == 1


def test_loading_waits_do_not_trigger_no_progress_stop(runner):
    for _ in range(5):
        runner.state["decision"] = decision("wait")
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert len(runner.state["history"]) == 5 and runner.state["status"] == "ready"


def test_stale_observation_preserves_executed_action(runner):
    runner.state["decision"] = decision("e3")
    runner.state["browser"].observe.side_effect = StalePage("changed")
    with pytest.raises(StalePage):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert runner.state["history"][-1]["action"] == "Go"
    runner.state["browser"].act.assert_called_once()


def test_observation_is_one_atomic_browser_read(monkeypatch):
    import jev_ultrafast.browser as browser

    p = page()
    cdp = Mock(return_value={"result": {"value": p}})
    monkeypatch.setattr(browser, "cdp", cdp)
    actual = browser_operation({"operation": "observe", "session": "test", "screenshot": False})
    assert actual["actions"] == p["actions"]
    assert cdp.call_count == 1
    assert cdp.call_args.args[0] == "Runtime.evaluate"


def test_executor_rejects_a_stale_page_before_browser_input(monkeypatch):
    import jev_ultrafast.browser as browser

    b = browser.Browser.__new__(browser.Browser)
    b.fresh = Mock(return_value=False)
    operation = Mock()
    monkeypatch.setattr(browser, "browser_operation", operation)
    with pytest.raises(StalePage):
        b.act(page()["actions"][0], page(), "book")
    operation.assert_not_called()


@pytest.mark.parametrize("response", [{"exceptionDetails": {}}, {"result": {}}])
def test_interrupted_dropdown_mutation_cannot_be_retried_as_stale(monkeypatch, response):
    import jev_ultrafast.browser as browser

    # A navigation can destroy the evaluation result after the change event already fired.
    if "exceptionDetails" in response:
        response["exceptionDetails"] = {"text": "Execution context destroyed"}
    cdp = Mock(return_value=response)
    monkeypatch.setattr(browser, "cdp", cdp)
    with pytest.raises(RuntimeError, match="Dropdown execution"):
        browser_operation({"operation": "act", "session": "test", "action": {
            "id": "e1", "kind": "select", "node": 1, "value": "Design",
        }})
    assert cdp.call_count == 1


def test_fingerprint_tracks_values_and_identity_not_screenshots():
    p = page()
    other = deepcopy(p)
    other["screenshot"] = "changed"
    assert fingerprint(p) == fingerprint(other)
    other["actions"][0]["node"] = 99
    assert fingerprint(p) != fingerprint(other)


@pytest.mark.parametrize("changed", ["Departure", "Where from?", "Where to?", "year"])
def test_flight_verification_rejects_wrong_trip(changed):
    from examples.flights import verify

    actual = {
        "url": "https://www.google.com/travel/flights/search?tfs=example",
        "text": "Track prices from Zürich to London departing 2026-09-20",
        "actions": [
            {"label": k, "value": v}
            for k, v in [
                ("Change ticket type. One way", "One way"),
                ("Where from?", "Zürich"),
                ("Where to?", "London"),
                ("Departure", "Sun, Sep 20"),
                ("Nonstop flight on Sunday, September 20. Select flight", ""),
            ]
        ],
    }
    assert verify(actual)["passed"]
    if changed == "year":
        actual["text"] = actual["text"].replace("2026", "2027")
    else:
        next(a for a in actual["actions"] if a["label"] == changed)["value"] = "wrong"
    assert not verify(actual)["passed"]


@pytest.mark.parametrize(
    "content", ["Thinking: Zurich", '{"text":null}', '{"text":"Zurich","extra":true}', '{"text":123}', '{"text":" "}']
)
def test_text_helper_rejects_invalid_values(monkeypatch, content):
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=(content, {})))
    with pytest.raises(ValueError, match="nothing typed"):
        model.field_text({"goal": "Find a flight"})


def test_navigation_during_prediction_reobserves_without_action(runner):
    runner.state["browser"].fresh.side_effect = StalePage("Document navigating")
    runner.command("tick")
    assert runner.state["status"] == "ready"
    assert runner.state["decision"] is None
    runner.state["browser"].act.assert_not_called()


def test_leaving_allowed_hosts_blocks_before_any_model_call(runner, monkeypatch):
    choose = Mock()
    monkeypatch.setattr(loop, "choose", choose)
    runner.state["page"]["url"] = "https://evil.test/"
    runner.state["status"] = "ready"
    with pytest.raises(loop.Refused, match="evil.test"):
        runner.command("predict")
    assert runner.state["status"] == "blocked" and "evil.test" in runner.state["reason"]
    choose.assert_not_called()


def test_subdomain_of_an_allowed_host_is_allowed(runner):
    runner.check_url("https://www.example.test/x")
    with pytest.raises(loop.Refused):
        runner.check_url("https://notexample.test/")


def test_forbidden_url_is_refused(runner):
    runner.forbidden = lambda url: "dashboard" in url
    with pytest.raises(loop.Refused, match="dashboard"):
        runner.check_url("https://example.test/dashboard")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "ftp://example.test/", "about:blank"])
def test_non_http_url_is_refused(runner, url):
    with pytest.raises(loop.Refused, match="http"):
        runner.check_url(url)


def test_act_on_an_out_of_bounds_page_does_not_execute(runner):
    runner.state["page"]["url"] = "https://evil.test/"
    with pytest.raises(loop.Refused):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    runner.state["browser"].act.assert_not_called()
    assert runner.state["status"] == "blocked"


def test_max_steps_stops_before_the_next_action(runner):
    runner.max_steps = 2
    runner.state["history"] = [{"kind": "click"}, {"kind": "click"}]
    with pytest.raises(loop.Refused, match="2-action limit"):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    runner.state["browser"].act.assert_not_called()
    assert runner.state["status"] == "blocked"


def test_model_call_limit_stops_prediction(runner, monkeypatch):
    choose = Mock()
    monkeypatch.setattr(loop, "choose", choose)
    runner.max_steps = 1
    runner.state["decisions"] = [{}, {}]
    runner.state["status"] = "ready"
    with pytest.raises(loop.Refused, match="model-call limit"):
        runner.command("predict")
    choose.assert_not_called()


def test_done_needs_an_unchanged_page_after_the_settle_pause(runner, monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(loop.time, "sleep", sleep)
    runner.state["decision"] = {**decision("DONE"), "reason": "all set"}
    runner.state["browser"].fresh.return_value = False
    with pytest.raises(StalePage):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    sleep.assert_called_once_with(loop.SETTLE_SECONDS)
    assert runner.state["status"] == "ready" and runner.state["decision"] is None


def test_done_is_accepted_when_the_page_stays_put(runner, monkeypatch):
    monkeypatch.setattr(loop.time, "sleep", Mock())
    runner.state["decision"] = {**decision("DONE"), "reason": "all set"}
    runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert runner.state["status"] == "done" and runner.state["reason"] == "all set"
    runner.state["browser"].act.assert_not_called()


def test_blocked_is_final_without_a_settle_pause(runner, monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(loop.time, "sleep", sleep)
    runner.state["decision"] = {**decision("BLOCKED"), "reason": "stuck"}
    runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert runner.state["status"] == "blocked"
    sleep.assert_not_called()


def test_idle_limit_reports_stuck_after_only_waiting(runner, monkeypatch):
    monkeypatch.setattr(loop.time, "sleep", Mock())
    for _ in range(loop.MAX_IDLE_STEPS):
        runner.state["decision"] = decision("wait")
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    assert runner.state["status"] == "blocked"
    assert "waiting and scrolling" in runner.state["reason"]


def test_fill_without_text_types_nothing(runner):
    runner.state["decision"] = {**decision("e1"), "text": None}
    with pytest.raises(ValueError, match="nothing typed"):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    runner.state["browser"].act.assert_not_called()


def test_act_without_a_matching_fingerprint_is_refused(runner):
    with pytest.raises(ValueError, match="Observe and choose"):
        runner.command("act", {"fingerprint": "other"})
    runner.state["browser"].act.assert_not_called()


def test_no_valid_step_blocks_the_run_without_acting(runner, monkeypatch):
    monkeypatch.setattr(loop, "choose", Mock(side_effect=model.Invalid()))
    runner.state.update(decision=None, status="ready")
    runner.command("tick")
    assert runner.state["status"] == "blocked" and "No valid next step" in runner.state["reason"]
    runner.browser.act.assert_not_called()


def test_a_failed_click_is_told_to_the_next_decision_once(runner, monkeypatch):
    runner.browser.act.side_effect = StalePage("covered")
    with pytest.raises(StalePage):
        runner.command("act", {"fingerprint": runner.state["page"]["fingerprint"]})
    choose = Mock(return_value=decision())
    monkeypatch.setattr(loop, "choose", choose)
    runner.command("predict")
    assert "covers it" in choose.call_args.kwargs["notice"] and "notice" not in runner.state


def test_observation_waits_for_a_slow_navigation_and_still_gives_up(monkeypatch):
    import jev_ultrafast.browser as browser

    naps = []
    monkeypatch.setattr(browser.time, "sleep", naps.append)
    tab = object.__new__(browser.Browser)
    tab.session = "s"
    operation = Mock(side_effect=[StalePage("navigating")] * 20 + [{"url": "https://a.test"}])
    monkeypatch.setattr(browser, "browser_operation", operation)
    assert tab.observe()["url"] == "https://a.test"
    operation.side_effect = StalePage("navigating")
    naps.clear()
    with pytest.raises(StalePage):
        tab.observe()
    assert 4 < sum(naps) < 7


def test_a_site_that_does_not_load_is_refused_with_a_clear_reason(runner):
    with pytest.raises(loop.Refused, match="could not be opened"):
        runner.check_url("chrome-error://chromewebdata/")


def test_a_failed_page_picture_never_ends_a_task(monkeypatch):
    import jev_ultrafast.browser as browser

    def cdp(method, **_params):
        if method == "Page.captureScreenshot":
            raise TimeoutError("slow")
        return {"result": {"value": page()}}

    monkeypatch.setattr(browser, "cdp", cdp)
    seen = browser_operation({"operation": "observe", "session": "test", "screenshot": True})
    assert seen["screenshot"] == "" and seen["actions"]


def test_after_a_picture_times_out_none_is_taken_for_a_while(monkeypatch):
    import jev_ultrafast.browser as browser

    slow = Mock(side_effect=TimeoutError("slow"))
    with pytest.raises(TimeoutError):
        browser.capture(slow)
    with pytest.raises(RuntimeError, match="paused"):
        browser.capture(slow)
    assert slow.call_count == 1


def test_a_picture_never_overlaps_input_or_another_picture(monkeypatch):
    """Overlaps make Chrome lose typing or move every later click, so each waits for the other."""
    import jev_ultrafast.browser as browser

    order, photographing, release = [], threading.Event(), threading.Event()

    def slow_picture(*_args, **_params):
        order.append("picture starts")
        photographing.set()
        release.wait(5)
        order.append("picture ends")
        return {"data": "cGlj"}

    monkeypatch.setattr(browser, "cdp", slow_picture)
    monkeypatch.setattr(browser, "browser_operation", lambda _request: order.append("input"))
    b = browser.Browser.__new__(browser.Browser)
    b.session, b.fresh = "s", Mock(return_value=True)
    camera = threading.Thread(target=b.picture)
    camera.start()
    assert photographing.wait(5)
    hand = threading.Thread(target=b.act, args=(page()["actions"][0], page(), "book"))
    hand.start()
    hand.join(0.1)
    second = threading.Thread(target=browser.capture, args=(b.call,))
    second.start()
    second.join(0.1)
    assert order == ["picture starts"]
    release.set()
    camera.join(5)
    hand.join(5)
    second.join(5)
    assert sorted(order) == ["input", "picture ends", "picture ends", "picture starts", "picture starts"]
    for at, event in enumerate(order):
        assert event != "picture starts" or order[at + 1] == "picture ends"


@pytest.mark.parametrize("agent, fronted", [("HeadlessChrome/156", True), ("Chrome/158", False)])
def test_only_a_headless_browser_brings_the_tab_to_the_front(monkeypatch, agent, fronted):
    replies = {
        "Target.createTarget": {"targetId": "t"}, "Target.attachToTarget": {"sessionId": "s"},
        "Browser.getVersion": {"userAgent": agent}, "Runtime.evaluate": {"result": {"value": "complete"}},
    }
    called = []
    monkeypatch.setattr(browser_module, "ensure_daemon", lambda: None)
    monkeypatch.setattr(browser_module, "cdp", lambda method, **_: called.append(method) or replies.get(method, {}))
    browser_module.Browser("https://example.test/")
    assert ("Page.bringToFront" in called) is fronted
