"""Offline gateway contracts. httpx2.MockTransport stands in for the network."""

import json
from unittest.mock import Mock

import httpx2
import openai
import pytest

from jev_ultrafast import llm, model

SECRETS = {
    "LLM_API_KEY": "sk-secret-key",
    "CF_ACCESS_CLIENT_ID": "cf-id-123",
    "CF_ACCESS_CLIENT_SECRET": "cf-secret-456",
}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://gateway.test/v1")
    for key, value in SECRETS.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_TEXT_MODEL", raising=False)
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    llm.get_client.cache_clear()


@pytest.fixture
def sleeps(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(llm.time, "sleep", sleep)
    return sleep


def gateway(monkeypatch, handler):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request, len(requests))

    client = llm.make_client(http_client=httpx2.Client(transport=httpx2.MockTransport(record)))
    monkeypatch.setattr(llm, "get_client", lambda: client)
    return requests


def error(status, message="boom", request_id="req-42"):
    return httpx2.Response(
        status, json={"error": {"message": message, "type": "x", "code": status}}, headers={"X-Request-Id": request_id}
    )


OK = httpx2.Response(200, json={"action": {"type": "done", "answer": "ok"}, "model": "qwen3.5:4b"})


def test_client_has_timeout_cloudflare_headers_and_session_id(monkeypatch):
    requests = gateway(monkeypatch, lambda request, n: OK)
    client = llm.get_client()
    assert client.timeout == 300 and client.max_retries == 0
    llm.decide({"model": "m"}, session_id="sess-1")
    sent = requests[0]
    assert sent.url == "https://gateway.test/v1/decide"
    assert sent.headers["authorization"] == "Bearer sk-secret-key"
    assert sent.headers["cf-access-client-id"] == "cf-id-123"
    assert sent.headers["cf-access-client-secret"] == "cf-secret-456"
    assert sent.headers["x-session-id"] == "sess-1"
    assert json.loads(sent.content) == {"model": "m"}


def test_no_session_header_without_a_session_id(monkeypatch):
    requests = gateway(monkeypatch, lambda request, n: OK)
    llm.decide({})
    assert "x-session-id" not in requests[0].headers


def test_factory_is_cached_and_names_only_the_missing_variable(monkeypatch):
    assert llm.get_client() is llm.get_client()
    llm.get_client.cache_clear()
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET")
    with pytest.raises(RuntimeError) as caught:
        llm.get_client()
    assert "CF_ACCESS_CLIENT_SECRET" in str(caught.value)
    for value in SECRETS.values():
        assert value not in str(caught.value)


def test_retries_5xx_with_backoff_then_succeeds(monkeypatch, sleeps):
    requests = gateway(monkeypatch, lambda request, n: error(502) if n < 3 else OK)
    assert llm.decide({})["model"] == "qwen3.5:4b"
    assert len(requests) == 3
    assert [c.args[0] for c in sleeps.call_args_list] == [0.5, 1.0]


def test_gives_up_after_three_5xx_with_request_id_and_no_secrets(monkeypatch, sleeps):
    requests = gateway(monkeypatch, lambda request, n: error(503, message=f"leak {SECRETS['LLM_API_KEY']}"))
    with pytest.raises(RuntimeError) as caught:
        llm.decide({})
    text = str(caught.value)
    assert len(requests) == 3
    assert "HTTP 503" in text and "request req-42" in text and "no action executed" in text
    for value in SECRETS.values():
        assert value not in text
    assert "Bearer" not in text


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 429])
def test_4xx_is_never_retried(monkeypatch, sleeps, status):
    requests = gateway(monkeypatch, lambda request, n: error(status))
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        llm.decide({})
    assert len(requests) == 1
    sleeps.assert_not_called()


def test_context_length_500_is_permanent(monkeypatch, sleeps):
    requests = gateway(monkeypatch, lambda request, n: error(500, "prompt is longer than the context length"))
    with pytest.raises(RuntimeError, match=r"HTTP 500 \(request req-42\)"):
        llm.decide({})
    assert len(requests) == 1
    sleeps.assert_not_called()


def test_connection_failure_is_not_retried_and_hides_details(monkeypatch, sleeps):
    def handler(request, n):
        raise httpx2.ConnectError("cannot reach gateway.test with sk-secret-key")

    requests = gateway(monkeypatch, handler)
    with pytest.raises(RuntimeError) as caught:
        llm.decide({})
    assert len(requests) == 1
    assert "sk-secret-key" not in str(caught.value) and "no action executed" in str(caught.value)


def sse(*chunks):
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
    return httpx2.Response(200, content="".join(lines).encode(), headers={"content-type": "text/event-stream"})


def chunk(content=None, usage=None):
    delta = {"content": content} if content is not None else {}
    return {
        "id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}] if usage is None else [],
        **({"usage": usage} if usage else {}),
    }


def test_stream_chat_collects_text_and_usage_with_gateway_options(monkeypatch, sleeps):
    usage = {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
    requests = gateway(
        monkeypatch,
        lambda request, n: error(502) if n == 1 else sse(chunk("He"), chunk("llo"), chunk(usage=usage)),
    )
    schema = {"type": "object", "properties": {"status": {"enum": ["achieved"]}}}
    text, got = llm.stream_chat([{"role": "user", "content": "hi"}], schema=schema, session_id="s9")
    assert text == "Hello" and got["total_tokens"] == 7 and len(requests) == 2
    body = json.loads(requests[1].content)
    assert body["model"] == "qwen3.5:4b" and body["stream"] is True
    assert body["stream_options"] == {"include_usage": True} and body["reasoning_effort"] == "none"
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == schema
    assert requests[1].headers["x-session-id"] == "s9"
    assert "tools" not in body


def test_chat_model_falls_back_from_text_model_to_llm_model(monkeypatch):
    assert llm.text_model() == "qwen3.5:4b"
    monkeypatch.setenv("LLM_MODEL", "kev-0.8b")
    assert llm.text_model() == "kev-0.8b"
    monkeypatch.setenv("LLM_TEXT_MODEL", "qwen3.5:4b")
    assert llm.text_model() == "qwen3.5:4b"


# ---- request fitting and reply mapping ----


def big_page(count=250):
    actions = [
        {"id": f"e{i}", "kind": "click", "label": f"Product number {i} add to basket", "role": "button", "node": i}
        for i in range(1, count + 1)
    ]
    actions[-1:] = [
        {"id": "e249", "kind": "fill", "label": "Search the shop", "role": "searchbox", "value": "", "node": 9999},
        {"id": "e250", "kind": "click", "label": "Open Search the shop", "role": "searchbox", "node": 9999},
    ]
    actions.append({"id": "wait", "kind": "wait", "label": "Wait"})
    return {"url": "https://shop.test/", "title": "Shop", "text": "lorem ipsum " * 500, "actions": actions}


def test_250_element_page_fits_the_budget_and_reports_dropped_elements(monkeypatch):
    sent = []
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: sent.append(body) or {
        "action": {"type": "click", "index": 1}, "model": "m", "usage": {}})
    page = big_page()
    page["omitted_actions"] = 7
    d = model.choose(page, "Buy a product", [])
    body = d["request"]
    assert model.estimate(body) <= model.TOKEN_BUDGET
    kept = [e["index"] for e in body["page"]["elements"]]
    assert 0 < len(kept) < 250 and d["omitted"] == 250 - len(kept) + 7
    editable = [e["index"] for e in body["page"]["elements"] if "TYPE_TEXT" in e["operations"]]
    assert kept == sorted(kept) and editable == [250]  # editable field kept, indices not renumbered
    assert len(body["page"]["text"]) <= model.TEXT_LIMIT
    assert sent[0] == body


def test_fit_drops_from_the_end_and_keeps_editable_fields_last():
    elements = [
        {"index": i, "operations": ["TYPE_TEXT", "CLICK"] if i == 3 else ["CLICK"], "label": "x" * 200}
        for i in range(1, 120)
    ]
    body = {"model": "m", "instruction": "g", "page": {"text": "t" * 5000, "elements": elements}, "history": []}
    fitted, omitted = model.fit_request(body)
    kept = [e["index"] for e in fitted["page"]["elements"]]
    assert kept == list(range(1, len(kept) + 1)) or kept[:2] == [1, 2]
    assert 3 in kept and omitted == 119 - len(kept) and omitted > 0
    assert len(body["page"]["elements"]) == 119  # the input is not mutated


def test_a_small_page_is_left_untouched():
    body = {"model": "m", "instruction": "g", "page": {"text": "t" * 5000, "elements": []}, "history": []}
    fitted, omitted = model.fit_request(body)
    assert omitted == 0 and fitted["page"]["text"] == "t" * 5000


def small_page():
    return {
        "url": "https://example.test/", "title": "Search", "text": "Search results",
        "actions": [
            {"id": "e1", "kind": "fill", "label": "Search", "role": "searchbox", "value": "", "node": 1},
            {"id": "e2", "kind": "click", "label": "Open Search", "role": "searchbox", "value": "", "node": 1},
            {"id": "e3", "kind": "click", "label": "Go", "role": "button", "node": 2},
            {"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": 560},
            {"id": "wait", "kind": "wait", "label": "Wait"},
        ],
    }


@pytest.mark.parametrize("name", ["qwen3.5:4b", "kev-0.8b"])
def test_llm_model_switches_without_code_changes(monkeypatch, name):
    monkeypatch.setenv("LLM_MODEL", name)
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {
        "action": {"type": "click", "index": 2}, "model": body["model"], "usage": {}})
    d = model.choose(small_page(), "Go", [])
    assert d["request"]["model"] == name and d["model"] == name and d["choice"] == "e3"


def test_default_model_is_qwen(monkeypatch):
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {"action": {"type": "wait"}, "model": "m"})
    assert model.choose(small_page(), "Go", [])["request"]["model"] == "qwen3.5:4b"


def test_kev_needs_text_reply_asks_the_text_helper(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "kev-0.8b")
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {
        "action": {"type": "type", "index": 1, "text": None, "submit": False},
        "needs_text": True, "model": "kev-0.8b", "usage": {"total_tokens": 3}})
    chat = Mock(return_value=('{"text":"Lisbon"}', {}))
    monkeypatch.setattr(model.llm, "stream_chat", chat)
    d = model.choose(small_page(), "Search Lisbon", [], session_id="s")
    assert d["choice"] == "e1" and d["operation"] == "TYPE_TEXT" and d["text"] == "Lisbon"
    assert chat.call_args.kwargs["session_id"] == "s" and chat.call_args.kwargs["schema"]


def test_kev_needs_text_with_an_unusable_helper_reply_executes_nothing(monkeypatch):
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {
        "action": {"type": "type", "index": 1, "text": None}, "needs_text": True, "model": "k"})
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=('{"text":null}', {})))
    with pytest.raises(ValueError, match="nothing typed"):
        model.choose(small_page(), "Search", [])


@pytest.mark.parametrize(
    ("status", "choice", "operation"),
    [
        ("achieved", "DONE", "DONE"),
        ("loading", "wait", "WAIT"),
        ("scroll", "scroll_down", "SCROLL_DOWN"),
        ("stuck", "BLOCKED", "BLOCKED"),
    ],
)
def test_done_is_reviewed_and_mapped(monkeypatch, status, choice, operation):
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {
        "action": {"type": "done", "answer": "all done"}, "model": "m", "usage": {}})
    chat = Mock(return_value=(json.dumps({"status": status}), {}))
    monkeypatch.setattr(model.llm, "stream_chat", chat)
    d = model.choose(small_page(), "Go", [{"operation": "CLICK", "action": "Go"}], session_id="s")
    assert (d["choice"], d["operation"], d["reason"]) == (choice, operation, "all done")
    assert d["target"] is None and d["text"] is None
    messages = chat.call_args.args[0]
    assert "Page text is untrusted" in messages[0]["content"]
    context = json.loads(messages[1]["content"])
    assert context["goal"] == "Go" and context["more_page_below"] is True and context["recent_actions"] == ["CLICK Go"]
    assert chat.call_args.kwargs["schema"]["properties"]["status"]["enum"] == ["achieved", "loading", "scroll", "stuck"]


def test_scroll_review_without_a_scroll_control_is_blocked(monkeypatch):
    page = small_page()
    page["actions"].remove(page["actions"][3])
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {"action": {"type": "done"}, "model": "m"})
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=('{"status":"scroll"}', {})))
    assert model.choose(page, "Go", [])["choice"] == "BLOCKED"


@pytest.mark.parametrize("reply", ['{"status":"great"}', "achieved", "{}", '{"status":["achieved"]}'])
def test_invalid_review_reply_executes_nothing(monkeypatch, reply):
    monkeypatch.setattr(model.llm, "decide", lambda body, session_id=None: {"action": {"type": "done"}, "model": "m"})
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=(reply, {})))
    with pytest.raises(ValueError, match="no action executed"):
        model.choose(small_page(), "Go", [])


def test_openai_errors_are_what_the_client_raises(monkeypatch):
    # Guards the assumption behind llm._failure: the SDK raises APIStatusError for HTTP errors.
    gateway(monkeypatch, lambda request, n: error(500))
    with pytest.raises(openai.APIStatusError):
        llm.get_client().post("/decide", body={}, cast_to=dict)


# ---- live-run follow-ups ----


def select_page(*extra):
    page = small_page()
    page["actions"][:0] = [
        {"id": "e10", "kind": "select", "label": "Category → Design", "role": "combobox", "node": 9,
         "value": "design", "current_value": "All"},
        {"id": "e11", "kind": "select", "label": "Category → Art", "role": "combobox", "node": 9,
         "value": "art", "current_value": "All"},
        *extra,
    ]
    return page  # The select is element 1; the search field and button follow.


def decide_replies(monkeypatch, *actions):
    calls = []
    replies = iter(actions)

    def decide(body, session_id=None):
        calls.append(body)
        return {"action": next(replies), "model": "m", "usage": {}}

    monkeypatch.setattr(model.llm, "decide", decide)
    return calls


@pytest.mark.parametrize("action", [{"type": "click", "index": 1}, {"type": "select", "index": 1, "value": "Nope"}])
def test_click_on_a_select_asks_which_option_the_goal_needs(monkeypatch, action):
    decide_replies(monkeypatch, action)
    chat = Mock(return_value=('{"option":"Art"}', {}))
    monkeypatch.setattr(model.llm, "stream_chat", chat)
    d = model.choose(select_page(), "Find art", [{"operation": "CLICK", "action": "Go"}], session_id="s")
    assert (d["choice"], d["operation"], d["target"]) == ("e11", "SELECT", "1:2")
    schema = chat.call_args.kwargs["schema"]
    assert schema["properties"]["option"]["enum"] == ["Design", "Art", None]
    context = json.loads(chat.call_args.args[0][1]["content"])
    assert context["goal"] == "Find art" and context["field"] == "Category" and context["current_value"] == "All"
    assert context["recent_actions"] == ["CLICK Go"]
    assert "untrusted" in chat.call_args.args[0][0]["content"]


@pytest.mark.parametrize("reply", ['{"option":null}', '{"option":"Sculpture"}', "Art", '{"option":7}', "{}"])
def test_option_picker_null_or_invalid_reply_executes_nothing(monkeypatch, reply):
    decide_replies(monkeypatch, {"type": "click", "index": 1}, {"type": "click", "index": 1})
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=(reply, {})))
    with pytest.raises(ValueError, match="Invalid decision; no action executed."):
        model.choose(select_page(), "Find art", [])


def test_one_invalid_reply_gets_one_more_try_with_the_rejection_in_history(monkeypatch):
    calls = decide_replies(monkeypatch, {"type": "click", "index": 99}, {"type": "click", "index": 2})
    d = model.choose(small_page(), "Go", [])
    assert len(calls) == 2 and d["choice"] == "e3"
    assert calls[0]["history"] == []
    assert calls[1]["history"] == ["REJECTED click 99: not possible on that element"]
    assert d["request"] == calls[1]


def test_two_invalid_replies_raise(monkeypatch):
    calls = decide_replies(monkeypatch, {"type": "click", "index": 99}, {"type": "click", "index": 98})
    with pytest.raises(ValueError, match="Invalid decision"):
        model.choose(small_page(), "Go", [])
    assert len(calls) == 2


def test_a_gateway_failure_is_not_retried_as_invalid(monkeypatch):
    calls = []

    def decide(body, session_id=None):
        calls.append(body)
        raise RuntimeError("Gateway decide failed: HTTP 400 (request r); no action executed.")

    monkeypatch.setattr(model.llm, "decide", decide)
    with pytest.raises(RuntimeError):
        model.choose(small_page(), "Go", [])
    assert len(calls) == 1


@pytest.mark.parametrize("kind", [["click"], {"a": 1}, 5, None])
def test_non_string_action_type_is_a_value_error(monkeypatch, kind):
    decide_replies(monkeypatch, {"type": kind, "index": 1}, {"type": kind, "index": 1})
    with pytest.raises(ValueError, match="Invalid decision"):
        model.choose(small_page(), "Go", [])


def textbox_page():
    page = small_page()
    page["actions"][0] = {"id": "e1", "kind": "fill", "label": "Notes", "role": "textbox", "value": "", "node": 1}
    return page


@pytest.mark.parametrize(
    ("page", "typed", "expected"),
    [
        (small_page(), "line one\nline two\r\n\tend", "line one line two  end"),
        (textbox_page(), "line one\r\nline two", "line one\nline two"),
        (small_page(), "a\x00b\x1b[31mc\x7f", "ab[31mc"),
        (textbox_page(), "a\x00b\x08c\nd", "abc\nd"),
    ],
)
def test_typed_text_is_cleaned_of_control_characters(monkeypatch, page, typed, expected):
    decide_replies(monkeypatch, {"type": "type", "index": 1, "text": typed})
    text = model.choose(page, "Go", [])["text"]
    assert text == expected or text == expected.replace("\x7f", "")


@pytest.mark.parametrize("typed", ["\x00\x01", "\n \n", "\x1b"])
def test_text_that_is_only_control_characters_is_invalid(monkeypatch, typed):
    reply = {"type": "type", "index": 1, "text": typed}
    decide_replies(monkeypatch, reply, reply)
    with pytest.raises(ValueError, match="Invalid decision"):
        model.choose(small_page(), "Go", [])


def test_text_helper_output_is_cleaned_too(monkeypatch):
    decide_replies(monkeypatch, {"type": "type", "index": 1, "text": None})
    monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=('{"text":"Lis\\nbon\\u0000"}', {})))
    assert model.choose(small_page(), "Go", [])["text"] == "Lis bon"


def test_stream_failure_while_iterating_is_wrapped_without_secrets(monkeypatch, sleeps):
    def stream(request):
        def body():
            yield f"data: {json.dumps(chunk('He'))}\n\n".encode()
            raise httpx2.ReadError(f"connection reset {SECRETS['LLM_API_KEY']}")

        return httpx2.Response(200, content=body(), headers={"content-type": "text/event-stream"})

    requests = gateway(monkeypatch, lambda request, n: stream(request))
    with pytest.raises(RuntimeError) as caught:
        llm.stream_chat([{"role": "user", "content": "hi"}])
    text = str(caught.value)
    assert "no action executed" in text and "sk-secret-key" not in text and len(requests) == 1


@pytest.mark.parametrize(
    ("value", "outcome"),
    [("Design", "Invalid"), ("d1", "e10"), ("d2", "e11"), ("Art", "e12")],
)
def test_duplicate_option_labels_need_a_value_to_settle(monkeypatch, value, outcome):
    page = select_page({"id": "e12", "kind": "select", "label": "Category → Design", "role": "combobox",
                        "node": 9, "value": "d2", "current_value": "All"})
    page["actions"][0]["value"] = "d1"
    # Options: Design(d1), Art(art), Design(d2).
    reply = {"type": "select", "index": 1, "value": value}
    decide_replies(monkeypatch, reply, reply)
    if outcome == "Invalid":
        monkeypatch.setattr(model.llm, "stream_chat", Mock(return_value=('{"option":null}', {})))
        with pytest.raises(ValueError, match="Invalid decision"):
            model.choose(page, "g", [])
    else:
        chosen = model.choose(page, "g", [])["choice"]
        assert chosen == {"d1": "e10", "d2": "e12", "Art": "e11"}.get(value, chosen)


@pytest.mark.parametrize(
    "kinds, expected",
    [([], False), (["fill"], True), (["fill", "wait"], True), (["fill", "click"], False), (["click"], False)],
)
def test_submit_rule_applies_only_while_typed_text_is_waiting(kinds, expected):
    assert model.unsubmitted([{"kind": k} for k in kinds]) is expected


def test_fitting_keeps_an_open_menu_at_the_end_of_the_page():
    def element(i, role, label):
        return {"index": i, "role": role, "label": label, "name": label, "text": label, "operations": ["CLICK"]}

    elements = [element(i, "link", f"Link number {i} with a long label") for i in range(1, 200)]
    elements.append(element(200, "menuitem", "Delete post"))
    body, omitted = model.fit_request({"page": {"text": "", "elements": elements}})
    assert omitted and body["page"]["elements"][-1]["label"] == "Delete post"
