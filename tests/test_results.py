"""Offline checks for the JSON result and the hosted brain."""

import json
import stat
from unittest.mock import Mock

import httpx2
import pytest

from jev_ultrafast import llm, results
from jev_ultrafast.runner import TaskRunner

PAGE = {
    "url": "https://stay.test/search", "title": "Stays", "text": "Cabin 40 EUR. See https://stay.test/help.",
    "links": [{"url": "https://stay.test/rooms/1?x=2", "text": "Cabin"}],
}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in (
        "BRAIN_MODEL", "RESULT_MODEL", "JEV_API_KEY", "JEV_BASE_URL", "GROQ_API_KEY", "XAI_API_KEY", "LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    llm.get_brain_client.cache_clear()


def brain(monkeypatch, *replies):
    chat = Mock(side_effect=[(r if isinstance(r, str) else json.dumps(r), {}) for r in replies])
    monkeypatch.setattr(llm, "brain_chat", chat)
    return chat


def test_links_come_only_from_visited_pages(monkeypatch):
    entry = {
        "name": "Cabin", "price": 40, "link": "L1", "page": "[L2]", "bad": "https://evil.test/", "gone": "L99",
        "help": "https://stay.test/help",
    }
    brain(monkeypatch, {"title": "Cheap stays", "summary": "One. See https://evil.test/a now", "missing": ["rating"],
                        "data": {"results": [entry]}})
    out = results.build("Find a cheap stay", "done", None, [PAGE])
    assert out["data"]["results"][0] == {
        "name": "Cabin", "price": 40, "link": "https://stay.test/rooms/1?x=2", "page": "https://stay.test/search",
        "bad": None, "gone": None, "help": "https://stay.test/help",
    }
    assert "evil" not in json.dumps(out)
    assert out["sources"] == [{"title": "Stays", "url": "https://stay.test/search"}] and out["missing"] == ["rating"]


def test_unusable_replies_get_one_more_try(monkeypatch):
    chat = brain(monkeypatch, "nope", '```json\n{"title": "T", "data": {"a": 1}}\n```')
    assert results.build("g", "done", None, [PAGE])["data"] == {"a": 1} and chat.call_count == 2
    brain(monkeypatch, "[]", '{"data": "text"}')
    with pytest.raises(ValueError, match="no usable result"):
        results.build("g", "done", None, [PAGE])


def test_an_early_stop_is_said_in_the_prompt_and_result(monkeypatch):
    chat = brain(monkeypatch, {"title": "T", "data": {}})
    out = results.build("g", "blocked", "Stopped at the 5-action limit.", [PAGE])
    assert out["status"] == "blocked" and "5-action limit" in chat.call_args.args[0][1]["content"]


@pytest.mark.parametrize("value", [None, [], "x", {"url": 1, "title": "", "text": ""}])
def test_bad_page_readings_are_ignored(value):
    assert results.clean_reading(value) is None


def test_script_links_are_dropped():
    links = [{"url": "javascript:alert(1)", "text": "x"}, {"url": "https://a.test/", "text": "ok"}, "no"]
    assert results.clean_reading({**PAGE, "links": links})["links"] == [{"url": "https://a.test/", "text": "ok"}]


def test_store_is_private_and_refuses_other_files(tmp_path):
    store = results.ResultStore(tmp_path / "results")
    assert store.list() == []
    name = store.save({"title": "../../Über cheap!", "goal": "g", "status": "done", "created_at": "now"})
    path = tmp_path / "results" / name
    assert path.parent == tmp_path / "results" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert store.read(name)["goal"] == "g" and store.list()[0]["file"] == name
    (tmp_path / "keys.json").write_text("{}")
    for bad in ("../keys.json", "keys.json", "", None, name + "/../x"):
        with pytest.raises(ValueError):
            store.read(bad)


class Reporter:
    def __init__(self, *_args, **_options):
        self.state = {"status": "ready", "reason": None, "page": {"fingerprint": "f"}}

    def command(self, name, _body=None):
        self.state["status"] = "done" if name == "act" else "predicted"

    def snapshot(self):
        return {"page": None, "history": []}

    def report(self):
        return {"title": "Answer", "data": {"a": 1}}

    def close(self):
        pass


def run(runner):
    task_id = runner.start("https://example.test/", "g")
    runner.task["thread"].join(5)
    return runner.status(task_id)


def test_runner_saves_the_result_before_the_task_is_done(tmp_path):
    runner = TaskRunner(Reporter, results=results.ResultStore(tmp_path))
    status = run(runner)
    assert status["status"] == "done" and status["result"]["data"] == {"a": 1}
    assert json.loads((tmp_path / status["result_file"]).read_text())["title"] == "Answer"


def test_a_failed_result_does_not_change_the_outcome(tmp_path, monkeypatch):
    monkeypatch.setattr(Reporter, "report", Mock(side_effect=ValueError("no result")))
    status = run(TaskRunner(Reporter, results=results.ResultStore(tmp_path)))
    assert status["status"] == "done" and status["result"] is None and status["result_error"] == "no result"


@pytest.mark.parametrize("model, key, url, sent", [
    ("groq/openai/gpt-oss-20b", "GROQ_API_KEY", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b"),
    ("xai/grok-x", "XAI_API_KEY", "https://api.x.ai/v1", "grok-x"),
    ("qwen/qwen4-35b-a3b", "JEV_API_KEY", "https://openrouter.ai/api/v1", "qwen/qwen4-35b-a3b"),
])
def test_each_provider_gets_only_its_own_key(monkeypatch, model, key, url, sent):
    monkeypatch.setenv("BRAIN_MODEL", model)
    for name in ("GROQ_API_KEY", "XAI_API_KEY", "JEV_API_KEY", "LLM_API_KEY", "CF_ACCESS_CLIENT_SECRET"):
        monkeypatch.setenv(name, f"secret-{name}")
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx2.Response(429, json={"error": {"message": "slow down"}})
        return httpx2.Response(200, json={"id": "1", "object": "chat.completion", "created": 1, "model": "m",
                                          "choices": [{"index": 0, "finish_reason": "stop",
                                                       "message": {"role": "assistant", "content": "{}"}}]})

    monkeypatch.setattr(llm.time, "sleep", Mock())
    offline = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = llm.make_brain_client(llm.brain_route()[0], http_client=offline)
    monkeypatch.setattr(llm, "get_brain_client", lambda _provider: client)
    assert llm.brain_chat([{"role": "user", "content": "x"}]) == ("{}", {})
    assert len(seen) == 2 and str(seen[1].url) == url + "/chat/completions"
    assert json.loads(seen[1].content)["model"] == sent
    assert [v for v in seen[1].headers.values() if "secret" in v] == [f"Bearer secret-{key}"]


def test_a_dropped_hosted_connection_is_retried(monkeypatch):
    monkeypatch.setenv("JEV_API_KEY", "secret")
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) < 3:
            raise httpx2.ConnectError("dropped")
        return httpx2.Response(200, json={"answers": {}})

    monkeypatch.setattr(llm.time, "sleep", Mock())
    client = llm.make_jev_client(http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    monkeypatch.setattr(llm, "get_jev_client", lambda: client)
    assert llm.jev({"state": {}, "questions": {}}) == {"answers": {}} and len(calls) == 3


@pytest.mark.parametrize("value, expected", [
    ("₹4,376 for 5 nights", 4376), ("£23.21", 23.21), ("1.234,50 €", 1234.5), ("1,000", 1000), ("4.86 (14)", 4.86),
    (7, 7), ("free", None), (None, None), (True, None),
])
def test_numbers_are_read_from_text(value, expected):
    assert results.number(value) == expected


def test_code_sorts_and_cuts_the_list(monkeypatch):
    rows = [{"n": "a", "price": "₹12,210"}, {"n": "b", "price": "₹4,376 for 5 nights"}, {"n": "c", "price": None},
            {"n": "b", "price": "₹4,376 for 5 nights"}, {"n": "d", "price": "₹6,995"}]
    reply = {"title": "T", "data": {"results": rows}, "sort": {"field": "price", "descending": False}, "limit": 2}
    down = {**reply, "sort": {"field": "price", "descending": True}, "limit": None}
    brain(monkeypatch, reply, down, {**reply, "sort": 5})
    names = [[r["n"] for r in results.build("g", "done", None, [PAGE])["data"]["results"]] for _ in range(3)]
    assert names == [["b", "d"], ["a", "d", "b", "c"], ["a", "b"]]


def test_entries_without_a_link_are_left_out_when_most_have_one():
    rows = [{"n": 1, "link": "https://a.test/1"}, {"n": 2, "link": None}, {"n": 3, "link": "https://a.test/3"}]
    assert [r["n"] for r in results.arrange({"results": rows}, None, None)["results"]] == [1, 3]
    assert len(results.arrange({"results": [{"n": 1}, {"n": 2}]}, None, None)["results"]) == 2


def test_the_result_can_have_its_own_model(monkeypatch):
    chat = brain(monkeypatch, {"title": "T", "data": {}})
    monkeypatch.setenv("RESULT_MODEL", "qwen/qwen4-35b-a3b")
    results.build("g", "done", None, [PAGE])
    assert chat.call_args.kwargs["name"] == "qwen/qwen4-35b-a3b"
    monkeypatch.setenv("BRAIN_MODEL", "groq/openai/gpt-oss-20b")
    assert llm.brain_route() == ("groq", "openai/gpt-oss-20b")
    assert llm.brain_route(llm.result_model()) == ("openrouter", "qwen/qwen4-35b-a3b")
