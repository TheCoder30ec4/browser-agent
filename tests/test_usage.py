"""The request log and the JSON MCP tools. Fake agent, no network, no model, no browser."""

import json
import socket

import pytest
from starlette.testclient import TestClient
from test_server import ORIGIN, FakeAgent, rpc, tool

from jev_ultrafast import llm, usage
from jev_ultrafast.keys import KeyStore
from jev_ultrafast.results import ResultStore
from jev_ultrafast.runner import TaskRunner
from jev_ultrafast.server import Config, create_app, make_forbidden
from jev_ultrafast.usage import UsageStore, cost_of

GROQ = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}


class Reporter(FakeAgent):
    """Makes one logged Groq call per step and one OpenRouter call for the answer."""

    def command(self, name, body=None):
        if name == "predict":
            usage.logged("Groq", "openai/gpt-oss-20b", "next step", lambda: GROQ, lambda r: r)
        return super().command(name, body)

    def report(self):
        usage.logged("OpenRouter", "qwen/q", "write result", lambda: {"cost": 0.5, "prompt_tokens": 7}, lambda r: r)
        return {
            "title": "Mugs", "goal": self.goal, "status": "done", "reason": None, "summary": "One mug.",
            "data": {"results": [{"name": "Blue mug", "price": 9}]}, "missing": [],
            "sources": [{"title": "Shop", "url": self.url}], "created_at": "2026-12-14T10:00:00+00:00", "note": "n",
        }


@pytest.fixture
def app(tmp_path):
    FakeAgent.made, FakeAgent.finish_after = [], 2
    FakeAgent.gate = FakeAgent.entered = FakeAgent.fail_on = None
    config = Config(data=tmp_path / "data")
    runner = TaskRunner(Reporter, forbidden=make_forbidden(config), results=ResultStore(tmp_path / "results"))
    return create_app(config, runner, KeyStore(config.data / "keys.db"))


@pytest.fixture
def client(app):
    with TestClient(app, base_url=ORIGIN) as client:
        yield client


def use(client, key, name, **arguments):
    return rpc(client, key, "tools/call", {"name": name, "arguments": arguments})


def test_run_returns_the_answer_as_structured_json_with_cost_per_api(client, app):
    key = app.ctx.keys.create("Laptop")["key"]
    reply = use(client, key, "browser_task_run", url="https://shop.test/", goal="Find a mug")
    failed, got = tool(reply)
    assert not failed and reply.json()["result"]["structuredContent"] == got
    assert got["finished"] and got["status"] == "done"
    assert got["data"] == {"results": [{"name": "Blue mug", "price": 9}]}
    assert "steps" not in got and "page_text" not in got
    costs = {a["model"]: (a["calls"], a["cost_usd"], a["cost_source"]) for a in got["usage"]["apis"]}
    assert costs == {"openai/gpt-oss-20b": (2, 1.06, "estimated"), "qwen/q": (1, 0.5, "reported")}
    assert got["usage"]["cost_usd"] == 1.56
    saved = json.loads(next((app.ctx.runner.results.folder).iterdir()).read_text())
    assert saved["usage"]["cost_usd"] == 1.56


def test_the_json_tools_declare_their_shape(client, app):
    key = app.ctx.keys.create("t")["key"]
    tools = {t["name"]: t for t in rpc(client, key, "tools/list").json()["result"]["tools"]}
    for name in ("browser_task_run", "browser_task_result"):
        assert {"data", "finished", "usage"} <= set(tools[name]["outputSchema"]["properties"])
        assert "context" not in tools[name]["inputSchema"]["properties"]


def test_a_long_task_is_collected_later(client, app):
    key = app.ctx.keys.create("t")["key"]
    FakeAgent.finish_after = 10**9
    _failed, got = tool(use(client, key, "browser_task_run", url="https://a.test/", goal="x", wait_seconds=0))
    assert got["finished"] is False and got["data"] is None and "browser_task_result" in got["note"]
    FakeAgent.finish_after = 1
    _failed, got = tool(use(client, key, "browser_task_result", task_id=got["task_id"], wait_seconds=10))
    assert got["finished"] and got["title"] == "Mugs"
    assert tool(use(client, key, "browser_task_result", task_id="t_nope"))[0]
    assert tool(use(client, key, "browser_task_run", url="https://a.test/", goal="x", wait_seconds=9999))[0]


def test_every_mcp_request_is_logged_with_its_key_and_the_dashboard_shows_it(client, app):
    made = app.ctx.keys.create("Laptop")
    use(client, made["key"], "browser_task_run", url="https://shop.test/", goal="Find a mug")
    use(client, made["key"], "browser_task_run", url="file:///etc/passwd", goal="x")
    _failed, report = tool(use(client, made["key"], "browser_usage"))
    assert report["total"]["cost_usd"] == 1.56 and report["total"]["tasks"] == 1
    assert "goal" not in report["tasks"][0] and report["tasks"][0]["usage"]["calls"] == 3
    assert client.get("/api/usage").status_code == 401
    client.post("/login", data={"token": app.ctx.login["token"]})
    seen = client.get("/api/usage?days=7").json()
    assert [(r["tool"], r["status"], r["key_name"]) for r in seen["requests"]] == [
        ("browser_usage", "ok", "Laptop"), ("browser_task_run", "refused", "Laptop"),
        ("browser_task_run", "ok", "Laptop"),
    ]
    assert seen["tasks"][0]["goal"] == "Find a mug" and seen["tasks"][0]["status"] == "done"
    assert {a["model"]: a["cost_per_task_usd"] for a in seen["apis"]} == {"openai/gpt-oss-20b": 1.06, "qwen/q": 0.5}
    assert made["key"] not in json.dumps(seen)
    assert client.get("/api/usage?days=x").status_code == 400


def test_costs_are_reported_estimated_or_unknown_but_never_guessed(monkeypatch):
    assert cost_of("OpenRouter", "m", {"cost": 0.01}) == (0.01, "reported")
    assert cost_of("Groq", "openai/gpt-oss-20b", GROQ) == (0.53, "estimated")
    assert cost_of("Groq", "openai/gpt-oss-20b", {}) == (None, "unknown")
    assert cost_of("Gateway", "gemma", GROQ) == (None, "unknown")
    monkeypatch.setenv("JEV_PRICES", "groq/new=1/2, broken, groq/openai/gpt-oss-20b=2/2")
    assert cost_of("Groq", "new", GROQ) == (3, "estimated")
    assert cost_of("Groq", "openai/gpt-oss-20b", GROQ) == (4, "estimated")


def test_failed_calls_are_logged_and_the_error_still_reaches_the_agent(tmp_path, monkeypatch):
    store = UsageStore(tmp_path / "usage.db")
    monkeypatch.setattr(llm, "get_jev_client", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    with usage.track(store, "t_1"), pytest.raises(RuntimeError, match="down"):
        llm.jev({"state": {}})
    call = store.report()["calls"][0]
    assert (call["task_id"], call["service"], call["purpose"], call["status"]) == (
        "t_1", "OpenRouter", "pick element", "failed")
    assert usage.logged("s", "m", "p", lambda: 5, lambda r: {}) == 5  # outside a task: nothing to log
    assert len(store.report()["calls"]) == 1


def test_a_broken_log_never_stops_a_task(tmp_path, capsys):
    store = UsageStore(tmp_path / "usage.db")
    with store.db() as db:
        db.execute("DROP TABLE calls")
    with usage.track(store, "t_1"):
        assert usage.logged("s", "m", "p", lambda: 5, lambda r: {}) == 5
    assert "usage log not written" in capsys.readouterr().err


def test_private_addresses_are_refused_only_when_asked(monkeypatch):
    answers = {"meta.test": "169.254.169.254", "shop.test": "93.184.216.34", "mapped.test": "::ffff:10.0.0.1"}

    def lookup(host, *_a, **_k):
        return [(0, 0, 0, "", (answers.get(host, host), 0))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    closed = make_forbidden(Config(origin="https://agent.test", block_private=True))
    for url in ("http://meta.test/", "http://169.254.169.254/latest", "http://10.1.2.3/", "http://mapped.test/",
                "http://127.0.0.1:9222/json", "http://meta.test/fixture.html"):
        assert "private" in closed(url)
    assert closed("https://shop.test/") is False and closed("https://agent.test/") is True
    assert make_forbidden(Config())("http://10.1.2.3/") is False
