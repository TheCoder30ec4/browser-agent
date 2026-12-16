"""Server, keys, MCP and task guards. Fake agent and fake browser: no Chrome, no network, no model."""

import json
import threading
import time

import pytest
from starlette.testclient import TestClient

from jev_ultrafast import agent as loop
from jev_ultrafast.keys import KeyStore
from jev_ultrafast.runner import Busy, TaskRunner
from jev_ultrafast.server import Config, create_app, make_forbidden

ORIGIN = "http://127.0.0.1:8766"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


class FakeAgent:
    """Stands in for Agent. `gate` blocks predict so tests can stop a task mid-flight."""

    made = []
    finish_after = 2
    gate = None
    entered = None
    fail_on = None

    def __init__(self, url, goal, **options):
        self.url, self.goal, self.options = url, goal, options
        self.acts = self.closed = 0
        self.state = dict(
            status="ready", reason=None, decision=None, history=[], elapsed_ms=0, browser=None,
            page={"url": url, "title": "Title", "text": "T" * 3000, "fingerprint": "f1", "screenshot": "",
                  "actions": [], "marker": "internal"},
        )
        FakeAgent.made.append(self)

    def command(self, name, body=None):
        if name == "predict":
            if FakeAgent.entered:
                FakeAgent.entered.set()
            if FakeAgent.gate:
                FakeAgent.gate.wait(10)
            if FakeAgent.fail_on == "predict":
                raise RuntimeError("model down")
            self.state.update(status="predicted", decision={"choice": "e1", "operation": "CLICK"})
        elif name == "act":
            self.acts += 1
            time.sleep(0.005)  # keep a never-finishing task slow enough to observe
            self.state["history"].append({"step": self.acts, "action": "Go", "operation": "CLICK"})
            self.state.update(status="done" if self.acts >= FakeAgent.finish_after else "ready", decision=None)
        return self.snapshot()

    def snapshot(self):
        return {**{k: v for k, v in self.state.items() if k != "browser"}, "elements": []}

    def picture(self):
        return {"url": self.url + "now", "title": "Now", "image": "bGl2ZQ=="}  # "live"

    def close(self):
        self.closed += 1


@pytest.fixture(autouse=True)
def reset_fake():
    FakeAgent.made, FakeAgent.finish_after = [], 2
    FakeAgent.gate = FakeAgent.entered = FakeAgent.fail_on = None


@pytest.fixture
def app(tmp_path):
    config = Config(data=tmp_path / "data")
    runner = TaskRunner(FakeAgent, forbidden=make_forbidden(config))
    return create_app(config, runner, KeyStore(config.data / "keys.db"))


@pytest.fixture
def client(app):
    with TestClient(app, base_url=ORIGIN) as client:
        yield client


@pytest.fixture
def signed(client, app):
    reply = client.post("/login", data={"token": app.ctx.login["token"]}, follow_redirects=False)
    assert reply.status_code == 303
    return client


def start(client, **body):
    body = {"url": "https://example.test/", "goal": "do it", **body}
    return client.post("/api/task/start", json=body)


def wait_for(client, status, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        state = client.get("/api/state").json()
        if state["status"] == status:
            return state
        time.sleep(0.02)
    raise AssertionError(f"never reached {status}: {state['status']}")


def rpc(client, key, method, params=None, id=1):
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {key}"}
    body = {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}
    return client.post("/mcp", headers=headers, json=body)


def tool(response):
    """The tool's JSON result, or its error text."""
    result = response.json()["result"]
    text = result["content"][0]["text"]
    return result.get("isError", False), (text if result.get("isError") else json.loads(text))


# --- /mcp keys ---------------------------------------------------------------------------------------------
def test_mcp_refuses_missing_wrong_and_revoked_keys(client, app):
    made = app.ctx.keys.create("t")
    assert client.post("/mcp", headers=MCP_HEADERS, json={}).status_code == 401
    assert rpc(client, "jev_wrong", "tools/list").status_code == 401
    assert client.post("/mcp", headers={**MCP_HEADERS, "Authorization": "Basic abc"}, json={}).status_code == 401
    assert rpc(client, made["key"], "tools/list").status_code == 200
    assert app.ctx.keys.revoke(made["id"])
    assert rpc(client, made["key"], "tools/list").status_code == 401


def test_mcp_initialize_and_tool_calls(client, app):
    key = app.ctx.keys.create("t")["key"]
    init = rpc(client, key, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert init.status_code == 200 and init.json()["result"]["serverInfo"]["name"] == "jev-ultrafast"
    names = {t["name"] for t in rpc(client, key, "tools/list").json()["result"]["tools"]}
    assert names == {
        "browser_task_run", "browser_task_result", "browser_task_start", "browser_task_status", "browser_task_stop",
        "browser_usage", "browser_screenshot",
    }
    failed, started = tool(rpc(client, key, "tools/call", {
        "name": "browser_task_start", "arguments": {"url": "https://example.test/", "goal": "x", "max_steps": 5}}))
    assert not failed
    task_id = started["task_id"]
    ask = {"arguments": {"task_id": task_id}}
    failed, status = tool(rpc(client, key, "tools/call", {"name": "browser_task_status", **ask}))
    assert not failed and status["task_id"] == task_id and "untrusted" in status["note"]
    failed, stopped = tool(rpc(client, key, "tools/call", {"name": "browser_task_stop", **ask}))
    assert not failed and stopped["status"] == "stopped"
    assert FakeAgent.made[0].closed == 1


def test_mcp_second_task_is_a_tool_error(client, app):
    key = app.ctx.keys.create("t")["key"]
    FakeAgent.finish_after = 10**9
    args = {"name": "browser_task_start", "arguments": {"url": "https://example.test/", "goal": "x"}}
    assert not tool(rpc(client, key, "tools/call", args))[0]
    failed, message = tool(rpc(client, key, "tools/call", args))
    assert failed and "already running" in message
    bad = {"name": "browser_task_start", "arguments": {"url": "file:///etc/passwd", "goal": "x"}}
    assert tool(rpc(client, key, "tools/call", bad))[0]
    unknown = {"name": "browser_task_status", "arguments": {"task_id": "t_nope"}}
    assert tool(rpc(client, key, "tools/call", unknown))[0]


def test_mcp_checks_host(client, app):
    key = app.ctx.keys.create("t")["key"]
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {key}", "Host": "evil.test"}
    assert client.post("/mcp", headers=headers, json={}).status_code == 403


def test_keys_store_hashes_only_and_modes(app):
    made = app.ctx.keys.create("a")
    assert made["key"].startswith("jev_") and made["prefix"] == made["key"][:8]
    assert "key" not in app.ctx.keys.list()[0] and "hash" not in app.ctx.keys.list()[0]
    path = app.ctx.config.data / "keys.db"
    assert made["key"].encode() not in path.read_bytes()
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    assert app.ctx.keys.verify(made["key"]) == made["id"] and app.ctx.keys.list()[0]["last_used_at"]
    assert app.ctx.keys.verify("jev_other") is None


# --- dashboard auth ----------------------------------------------------------------------------------------
def test_dashboard_api_needs_cookie(client):
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/keys").status_code == 401
    assert client.post("/api/task/start", json={}).status_code == 401
    assert client.get("/").status_code == 401 and "link" in client.get("/").text
    assert client.get("/fixture.html").status_code == 200


def test_foreign_host_and_origin_refused(signed):
    assert signed.get("/api/state", headers={"Host": "evil.test"}).status_code == 403
    assert signed.get("/api/state", headers={"Host": "localhost:8766"}).status_code == 403
    for origin in ("http://evil.test", "http://localhost:8766", "null"):
        assert signed.post("/api/task/stop", json={}, headers={"Origin": origin}).status_code == 403
    assert signed.post("/api/task/stop", json={}, headers={"Origin": ORIGIN}).status_code == 200


def test_post_content_type_and_size(signed):
    assert signed.post("/api/task/stop", content=b"{}", headers={"Content-Type": "text/plain"}).status_code == 400
    body = b'{"name":"' + b"a" * 20000 + b'"}'
    big = signed.post("/api/keys", content=body, headers={"Content-Type": "application/json"})
    assert big.status_code == 400


def test_security_headers(signed):
    for path in ("/api/state", "/", "/nope"):
        headers = signed.get(path).headers
        assert headers["cache-control"] == "no-store" and headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in headers["content-security-policy"]


def test_login_link_is_one_time_and_get_does_not_use_it(client, app):
    token = app.ctx.login["token"]
    for _ in range(3):
        page = client.get(f"/login?token={token}")
        assert page.status_code == 200 and "Sign in" in page.text and token in page.text
    assert client.get("/api/state").status_code == 401  # GET set no cookie
    assert client.post("/login", data={"token": "wrong"}, follow_redirects=False).status_code == 403
    ok = client.post("/login", data={"token": token}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/"
    cookie = ok.headers["set-cookie"].lower()
    assert "jev_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
    assert client.get("/api/state").status_code == 200
    other = TestClient(app, base_url=ORIGIN)  # no lifespan needed here
    assert other.post("/login", data={"token": token}, follow_redirects=False).status_code == 403
    assert other.get("/api/state").status_code == 401


def test_login_token_expires(client, app):
    app.ctx.login["expires"] = time.monotonic() - 1
    assert client.post("/login", data={"token": app.ctx.login["token"]}).status_code == 403


def test_logout(signed):
    assert signed.post("/api/logout", json={}).json() == {"ok": True}
    signed.cookies.clear()
    assert signed.get("/api/state").status_code == 401


def test_https_origin_marks_cookie_secure(tmp_path):
    config = Config(origin="https://jev.example.test", data=tmp_path)
    app = create_app(config, TaskRunner(FakeAgent), KeyStore(tmp_path / "k.db"))
    with TestClient(app, base_url="https://jev.example.test") as client:
        reply = client.post("/login", data={"token": app.ctx.login["token"]}, follow_redirects=False)
        assert "secure" in reply.headers["set-cookie"].lower()


def test_key_routes(signed):
    created = signed.post("/api/keys", json={"name": "laptop"}).json()
    assert created["key"].startswith("jev_")
    listed = signed.get("/api/keys").json()["keys"]
    assert [k["id"] for k in listed] == [created["id"]] and "key" not in listed[0]
    assert signed.post("/api/keys", json={"name": ""}).status_code == 400
    assert signed.post("/api/keys", json={"name": "x" * 61}).status_code == 400
    assert signed.post("/api/keys/revoke", json={"id": created["id"]}).json() == {"ok": True}
    assert signed.post("/api/keys/revoke", json={"id": created["id"]}).status_code == 404


# --- tasks -------------------------------------------------------------------------------------------------
def test_only_http_and_https_start_urls(signed):
    bad = ("file:///etc/passwd", "javascript:alert(1)", "ftp://example.test/", "chrome://settings", "example.test", "")
    for url in bad:
        assert start(signed, url=url).status_code == 400, url
    assert not FakeAgent.made
    assert start(signed, url="http://example.test/").status_code == 200
    wait_for(signed, "done")


def test_start_validates_limits(signed):
    for bad in ({"goal": ""}, {"goal": "x" * 2001}, {"max_steps": 0}, {"max_steps": 201}, {"max_steps": "5"},
                {"allowed_hosts": "a.test"}, {"allowed_hosts": [1]}):
        assert start(signed, **bad).status_code == 400, bad
    assert not FakeAgent.made


def test_task_runs_to_done_and_closes_tab(signed):
    state = start(signed, allowed_hosts=["cdn.test"], max_steps=7).json()
    assert state["source"] == "dashboard" and state["max_steps"] == 7 and state["mcp_url"] == ORIGIN + "/mcp"
    done = wait_for(signed, "done")
    assert [h["step"] for h in done["history"]] == [1, 2] and "marker" not in done["page"]
    assert FakeAgent.made[0].options["allowed_hosts"] == ["cdn.test"] and FakeAgent.made[0].options["max_steps"] == 7
    assert FakeAgent.made[0].closed == 1


def test_second_concurrent_task_refused_with_409(signed):
    FakeAgent.finish_after = 10**9
    assert start(signed).status_code == 200
    again = start(signed)
    assert again.status_code == 409 and "already running" in again.json()["error"]
    assert len(FakeAgent.made) == 1
    signed.post("/api/task/stop", json={})
    assert start(signed).status_code == 200  # free again after stop


def test_stop_ends_before_next_action_and_closes_tab(signed):
    FakeAgent.gate, FakeAgent.entered = threading.Event(), threading.Event()
    start(signed)
    assert FakeAgent.entered.wait(5)  # worker is inside a model call
    result = []
    stopper = threading.Thread(target=lambda: result.append(signed.post("/api/task/stop", json={}).json()))
    stopper.start()
    time.sleep(0.1)
    FakeAgent.gate.set()  # model call returns after stop was requested
    stopper.join(10)
    agent = FakeAgent.made[0]
    assert result[0]["status"] == "stopped"
    assert agent.acts == 0 and agent.closed == 1
    assert signed.get("/api/state").json()["status"] == "stopped"


def test_stop_during_open_closes_tab(tmp_path):
    release = threading.Event()

    def slow(url, goal, **options):
        release.wait(5)
        return FakeAgent(url, goal, **options)

    runner = TaskRunner(slow)
    runner.start("https://example.test/", "x")
    stopper = threading.Thread(target=runner.stop)
    stopper.start()
    release.set()
    stopper.join(10)
    assert runner.state()["status"] == "stopped"
    assert FakeAgent.made[0].closed == 1 and FakeAgent.made[0].acts == 0


def test_failure_closes_tab_and_reports(signed):
    FakeAgent.fail_on = "predict"
    start(signed)
    state = wait_for(signed, "failed")
    assert "model down" in state["error"] and FakeAgent.made[0].closed == 1
    assert start(signed).status_code == 200  # a failed task does not hold the slot


def test_open_failure_is_failed(tmp_path):
    def boom(*_a, **_k):
        raise RuntimeError("no chrome")

    runner = TaskRunner(boom)
    runner.start("https://example.test/", "x")
    end = time.time() + 5
    while runner.state()["status"] == "starting" and time.time() < end:
        time.sleep(0.02)
    assert runner.state()["status"] == "failed" and "no chrome" in runner.state()["error"]


def test_shutdown_closes_tab(app):
    FakeAgent.finish_after = 10**9
    FakeAgent.gate = threading.Event()
    with TestClient(app, base_url=ORIGIN) as client:
        client.post("/login", data={"token": app.ctx.login["token"]})
        assert start(client, auto=False).status_code == 200
        FakeAgent.gate.set()
        wait_for(client, "ready")
        assert FakeAgent.made[0].closed == 0
    assert FakeAgent.made[0].closed == 1  # lifespan exit


def test_manual_predict_and_act(signed):
    FakeAgent.finish_after = 10**9
    start(signed, auto=False)
    wait_for(signed, "ready")
    assert signed.post("/api/task/predict", json={}).json()["status"] == "predicted"
    state = signed.post("/api/task/act", json={"fingerprint": "f1"}).json()
    assert state["status"] == "ready" and len(state["history"]) == 1
    assert signed.post("/api/task/auto", json={}).json()["status"] in {"running", "ready"}
    wait_for(signed, "running")
    signed.post("/api/task/stop", json={})
    assert FakeAgent.made[0].closed == 1


def test_finished_tasks_are_queryable(signed, app):
    task_id = start(signed).json()["task_id"]
    wait_for(signed, "done")
    status = app.ctx.runner.status(task_id)
    assert status["status"] == "done" and len(status["page_text"]) == 2000 and len(status["steps"]) == 2


# --- live picture ------------------------------------------------------------------------------------------
def test_live_picture_in_the_dashboard_and_over_mcp_during_a_step(signed, app):
    assert signed.get("/api/screen").status_code == 404  # no task yet
    key = app.ctx.keys.create("Laptop")["key"]
    FakeAgent.gate, FakeAgent.entered = threading.Event(), threading.Event()
    failed, started = tool(rpc(signed, key, "tools/call", {
        "name": "browser_task_start", "arguments": {"url": "https://example.test/", "goal": "x"}}))
    assert not failed and FakeAgent.entered.wait(5)  # the model is now "thinking"
    try:
        state = signed.get("/api/state").json()
        assert state["source"] == "mcp" and state["client"] == "Laptop"
        shot = signed.get("/api/screen").json()
        assert shot["live"] and shot["image"] == "bGl2ZQ==" and shot["url"] == "https://example.test/now"
        for arguments in ({}, {"task_id": started["task_id"]}):
            result = rpc(signed, key, "tools/call", {"name": "browser_screenshot", "arguments": arguments})
            picture, details = result.json()["result"]["content"]
            assert picture["type"] == "image" and picture["mimeType"] == "image/jpeg"
            assert picture["data"] == "bGl2ZQ=="
            details = json.loads(details["text"])
            assert details["live"] and details["task_id"] == started["task_id"] and "image" not in details
    finally:
        FakeAgent.gate.set()
    unknown = {"name": "browser_screenshot", "arguments": {"task_id": "t_nope"}}
    assert tool(rpc(signed, key, "tools/call", unknown))[0]


def test_picture_after_the_end_is_the_last_one_seen(signed, app):
    start(signed)
    wait_for(signed, "done")
    task = app.ctx.runner.task
    task["thread"].join(5)
    key = app.ctx.keys.create("t")["key"]
    assert tool(rpc(signed, key, "tools/call", {"name": "browser_screenshot", "arguments": {}}))[0]  # none was kept
    task["snap"]["page"]["screenshot"] = "bGFzdA=="
    shot = signed.get("/api/screen").json()
    assert not shot["live"] and shot["image"] == "bGFzdA==" and shot["steps_done"] == 2 and shot["taken_at"]


def test_live_picture_needs_sign_in(client):
    assert client.get("/api/screen").status_code == 401


def test_no_picture_of_a_page_the_task_may_not_use(monkeypatch):
    places = ["https://a.test/", "https://a.test/"]

    class Moving(FakeBrowser):
        def evaluate(self, _script):
            return {"url": places.pop(0), "title": "T"}

        def picture(self):
            taken.append(1)
            return "cGlj"

    taken = []
    monkeypatch.setattr(loop, "Browser", Moving)
    agent = loop.Agent("https://a.test/", "goal")
    assert agent.picture() == {"url": "https://a.test/", "title": "T", "image": "cGlj"}
    places[:] = ["https://a.test/", "https://evil.test/"]  # it moved while the picture was taken
    assert agent.picture() is None and len(taken) == 2
    places[:] = ["https://evil.test/"]
    assert agent.picture() is None and len(taken) == 2  # no picture at all
    assert agent.state["status"] == "ready"


# --- the real Agent's guards, with a fake browser -----------------------------------------------------------
class FakeBrowser:
    fresh_result = True

    def __init__(self, url):
        self.url, self.closed = url, False

    def observe(self, screenshot=True):
        return {"url": self.url, "title": "", "text": "", "actions": [], "fingerprint": "fp", "screenshot": ""}

    def fresh(self, page, action=None):
        return FakeBrowser.fresh_result

    def close(self):
        self.closed = True


@pytest.fixture
def real_agent(monkeypatch):
    monkeypatch.setattr(loop, "Browser", FakeBrowser)
    FakeBrowser.fresh_result = True
    done = {"choice": "DONE", "operation": "DONE", "target": None, "text": None, "reason": "ok", "omitted": 0,
            "model": "m", "usage": {}, "latency_ms": 1, "request": {}}
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dict(done))
    return loop.Agent


def test_agent_stops_when_leaving_allowed_hosts(real_agent):
    agent = real_agent("https://example.test/", "x")
    agent.browser.url = "https://sub.example.test/ok"
    agent.command("predict")  # subdomains are allowed
    agent.browser.url = "https://evil.test/"
    agent.state["page"] = agent.browser.observe()
    with pytest.raises(loop.Refused):
        agent.command("predict")
    assert agent.state["status"] == "blocked" and "evil.test" in agent.state["reason"]
    with pytest.raises(loop.Refused):
        real_agent("https://example.test/", "x", allowed_hosts=["cdn.test"]).check_url("https://other.test/")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8766/", "http://localhost:8766/api/state", "http://[::1]:8766/", "http://LOCALHOST:8766/x",
])
def test_agent_never_operates_dashboard(real_agent, url):
    forbidden = make_forbidden(Config())
    with pytest.raises(loop.Refused):
        real_agent(url, "x", forbidden=forbidden)
    hosts = ["127.0.0.1", "localhost", "::1"]
    agent = real_agent("https://example.test/", "x", allowed_hosts=hosts, forbidden=forbidden)
    agent.browser.url = url  # a redirect or click lands on the dashboard
    agent.state["page"] = agent.browser.observe()
    with pytest.raises(loop.Refused):
        agent.command("predict")
    assert agent.state["status"] == "blocked"


def test_forbidden_rules():
    forbidden = make_forbidden(Config())
    assert not forbidden("http://127.0.0.1:8766/fixture.html?scenario=travel")
    assert not forbidden("http://localhost:3000/") and not forbidden("https://example.test/")
    assert forbidden("http://[::1]:8766/") and forbidden("http://localhost:8766")
    public = make_forbidden(Config(origin="https://jev.example.test"))
    assert public("https://jev.example.test/") and not public("https://jev.example.test/fixture.html")
    assert public("http://127.0.0.1:8766/")


def test_start_refuses_dashboard_url(signed):
    assert start(signed, url="http://[::1]:8766/").status_code == 400
    assert start(signed, url="http://localhost:8766/api/keys").status_code == 400
    assert not FakeAgent.made


def test_done_needs_unchanged_page_after_settle(real_agent, monkeypatch):
    sleeps = []
    monkeypatch.setattr(loop.time, "sleep", lambda s: sleeps.append(s))
    agent = real_agent("https://example.test/", "x")
    agent.command("predict")
    FakeBrowser.fresh_result = False  # the page changed during the settle pause
    with pytest.raises(loop.StalePage):
        agent.command("act", {"fingerprint": "fp"})
    assert sleeps == [loop.SETTLE_SECONDS] and agent.state["status"] == "ready"
    FakeBrowser.fresh_result = True
    agent.command("predict")
    assert agent.command("act", {"fingerprint": "fp"})["status"] == "done"
    assert sleeps == [loop.SETTLE_SECONDS] * 2


def test_busy_is_a_runtime_error():
    assert issubclass(Busy, RuntimeError)


# --- security review regressions ---------------------------------------------------------------------------
DISGUISED = [
    "http://127.1:8766/", "http://2130706433:8766/", "http://0x7f.1:8766/", "http://017700000001:8766/",
    "http://127.0.0.1.:8766/", "http://localhost.:8766/", "http://127.5.5.5:8766/", "http://0.0.0.0:8766/",
    "http://[::ffff:127.0.0.1]:8766/", "http://[::ffff:7f00:1]:8766/", "http://foo.localhost:8766/",
    "http://[0:0:0:0:0:0:0:1]:8766/", "http://LocalHost.:8766/x",
]


@pytest.mark.parametrize("url", DISGUISED)
def test_disguised_loopback_is_forbidden(signed, real_agent, url):
    assert make_forbidden(Config())(url)
    assert start(signed, url=url).status_code == 400
    with pytest.raises(loop.Refused):
        real_agent(url, "x", forbidden=make_forbidden(Config()))
    assert not FakeAgent.made


@pytest.mark.parametrize("url", [
    "https://example.test\\@evil.test/", "https://example.test/\x00", "https://example.test/\nx",
    "https://user:pw@example.test/", "https://example.test@evil.test/", "https://exa mple.test/",
])
def test_odd_start_urls_refused(signed, url):
    assert start(signed, url=url).status_code == 400
    assert not FakeAgent.made


class RedirectBrowser(FakeBrowser):
    """Reports `where` as its URL from the first observation (load redirect) or after an action."""

    where = None
    on_load = True
    instances = []

    def __init__(self, url):
        super().__init__(url)
        RedirectBrowser.instances.append(self)

    def observe(self, screenshot=True):
        if RedirectBrowser.where and RedirectBrowser.on_load:
            self.url = RedirectBrowser.where
        action = {"id": "e1", "kind": "click", "label": "Go", "role": "button", "value": "", "node": 1}
        return {"url": self.url, "title": "SECRET-TITLE", "text": "SECRET-TEXT", "screenshot": "SECRET-IMG",
                "actions": [action], "fingerprint": "fp" + self.url, "w": 1, "h": 1}

    def act(self, action, page, text=None):
        self.url = RedirectBrowser.where or "https://example.test/next"

    def evaluate(self, _expression):
        """What the result reader sees: nothing on the start site, secrets once the page has moved away."""
        if self.url == "https://example.test/":
            return None
        return {"url": self.url, "title": "SECRET-TITLE", "text": "SECRET-TEXT", "links": []}


@pytest.fixture
def redirecting(monkeypatch):
    RedirectBrowser.where, RedirectBrowser.on_load, RedirectBrowser.instances = None, True, []
    monkeypatch.setattr(loop, "Browser", RedirectBrowser)
    click = {"choice": "e1", "operation": "CLICK", "target": "1", "text": None, "reason": None, "omitted": 0,
             "model": "m", "usage": {}, "latency_ms": 1, "request": {}}
    seen = []

    def choose(page, *a, **k):
        seen.append(page)
        return dict(click)

    monkeypatch.setattr(loop, "choose", choose)
    return seen


def assert_scrubbed(view, url):
    assert view["status"] == "blocked" and view["reason"]
    assert view["page"]["url"] == url
    assert not view["page"]["title"] and not view["page"]["text"] and not view["page"]["screenshot"]
    assert not view["page"]["actions"] and not view["elements"]
    assert "SECRET" not in json.dumps(view)


@pytest.mark.parametrize("where", ["http://[::1]:8766/", "http://127.1:8766/", "https://evil.test/x"])
def test_redirect_on_load_leaks_nothing(signed, app, redirecting, where):
    app.ctx.runner.factory = loop.Agent
    RedirectBrowser.where = where
    task_id = start(signed).json()["task_id"]
    view = wait_for(signed, "blocked")
    assert_scrubbed(view, where)
    assert "SECRET" not in json.dumps(app.ctx.runner.status(task_id))
    assert not redirecting  # the model never saw the page
    assert RedirectBrowser.instances[0].closed


@pytest.mark.parametrize("where", ["http://localhost.:8766/", "https://evil.test/x"])
def test_redirect_mid_run_leaks_nothing(signed, app, redirecting, where):
    app.ctx.runner.factory = loop.Agent
    RedirectBrowser.where, RedirectBrowser.on_load = where, False  # only a click leads there
    start(signed)
    view = wait_for(signed, "blocked")
    assert_scrubbed(view, where)
    assert len(redirecting) == 1 and RedirectBrowser.instances[0].closed
    assert "SECRET" not in json.dumps(app.ctx.runner.status(view["task_id"]))


def test_agent_observes_check_url_first(redirecting):
    RedirectBrowser.where = "https://evil.test/"
    agent = loop.Agent("https://example.test/", "x")
    assert agent.state["status"] == "blocked" and agent.state["page"]["text"] == ""
    with pytest.raises(ValueError):
        agent.command("predict")


def test_stop_during_manual_predict_sticks(signed):
    FakeAgent.finish_after = 10**9
    start(signed, auto=False)
    wait_for(signed, "ready")
    FakeAgent.gate, FakeAgent.entered = threading.Event(), threading.Event()
    answers = []
    predictor = threading.Thread(target=lambda: answers.append(signed.post("/api/task/predict", json={})))
    predictor.start()
    assert FakeAgent.entered.wait(5)
    assert signed.post("/api/task/stop", json={}).json()["status"] == "stopped"
    FakeAgent.gate.set()
    predictor.join(10)
    assert signed.get("/api/state").json()["status"] == "stopped"  # not overwritten with "predicted"
    assert signed.post("/api/task/act", json={"fingerprint": "f1"}).status_code in {400, 409}
    assert FakeAgent.made[0].acts == 0 and FakeAgent.made[0].closed == 1
    assert start(signed).status_code == 200  # nothing is stuck


def test_no_action_starts_after_stop_returns(app):
    FakeAgent.finish_after = 10**9
    runner = app.ctx.runner
    runner.start("https://example.test/", "x", auto=False)
    end = time.time() + 5
    while runner.state()["status"] != "ready" and time.time() < end:
        time.sleep(0.01)
    task = runner.task
    runner.stop()
    assert runner.run_act(task, "act", {"fingerprint": "f1"}) is False
    assert FakeAgent.made[0].acts == 0


def test_stop_waits_for_running_action(app):
    runner = app.ctx.runner
    runner.start("https://example.test/", "x", auto=False)
    end = time.time() + 5
    while runner.state()["status"] != "ready" and time.time() < end:
        time.sleep(0.01)
    task, order = runner.task, []
    original = FakeAgent.command

    def slow(self, name, body=None):
        if name == "act":
            time.sleep(0.2)
            order.append("act done")
        return original(self, name, body)

    FakeAgent.command = slow
    try:
        runner_thread = threading.Thread(target=lambda: runner.run_act(task, "act", {"fingerprint": "f1"}))
        runner_thread.start()
        time.sleep(0.05)
        runner.stop()
        order.append("stop returned")
        runner_thread.join(5)
    finally:
        FakeAgent.command = original
    assert order == ["act done", "stop returned"]


def test_error_messages_have_no_class_name(signed):
    FakeAgent.fail_on = "predict"
    start(signed)
    assert wait_for(signed, "failed")["error"] == "model down"
    assert signed.post("/api/task/act", json={"fingerprint": "x"}).json()["error"] == "No task is running."


def test_extra_headers_and_plain_pages(client):
    page = client.get("/")
    assert page.status_code == 401 and "<title>Browser agent</title>" in page.text and "/style.css" in page.text
    assert client.get("/style.css").status_code == 200  # public, no secrets
    login = client.get("/login?token=x")
    assert "<title>Browser agent</title>" in login.text and "/style.css" in login.text
    for reply in (page, login, client.get("/fixture.html")):
        assert reply.headers["referrer-policy"] == "same-origin"
        assert "frame-ancestors 'none'" in reply.headers["content-security-policy"]


@pytest.mark.parametrize("host", ["127\u30020\u30020\u30021", "12\u00ad7.0.0.1", "l\u200bocalhost", "localhost\u3002"])
def test_start_addresses_chrome_would_fold_into_loopback_are_refused(host):
    from jev_ultrafast.agent import Refused, clean_start_url

    with pytest.raises(Refused, match="ASCII"):
        clean_start_url(f"http://{host}:8766/")


def test_results_need_sign_in_and_a_listed_name(client, app, tmp_path):
    app.ctx.runner.results.folder = tmp_path / "results"
    name = app.ctx.runner.results.save({"title": "A", "goal": "g", "status": "done", "created_at": "now"})
    assert client.get("/api/results").status_code == client.get(f"/api/results/{name}").status_code == 401
    client.post("/login", data={"token": app.ctx.login["token"]}, follow_redirects=False)
    assert client.get("/api/results").json()["results"][0]["file"] == name
    assert client.get(f"/api/results/{name}").json()["title"] == "A"
    assert client.get("/api/results/..%2F..%2Fkeys.db").status_code in {400, 404}
