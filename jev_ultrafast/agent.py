"""The complete agent loop. Typed choices, observable state, bounded execution."""

import base64
import time
from pathlib import Path
from urllib.parse import urlsplit

from .browser import Browser, StalePage
from .model import Invalid, action_space, choose
from .questions import MAX_STEPS
from .results import MAX_PAGES, READ_PAGE, build, clean_reading

SETTLE_SECONDS = 0.8  # DONE counts only if the page is still unchanged after this pause.
MAX_REPEATS = 3  # The same action leading to the same page this often means the run is going in circles.
MAX_IDLE_STEPS = 6  # Consecutive waits and scrolls before the run is reported as stuck.


def clean_start_url(url):
    """Refuse start URLs that urlsplit and Chrome could read differently."""
    if isinstance(url, str) and not (urlsplit(url).netloc).isascii():
        # Chrome folds look-alike characters into other hosts, including loopback.
        raise Refused("Use the plain ASCII (punycode) form of the site address.")
    if not isinstance(url, str) or any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url):
        raise Refused("The start URL has spaces, control characters or backslashes.")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise Refused("Only http and https pages are allowed.")
    if "@" in parts.netloc:
        raise Refused("Start URLs with a user name or password are not allowed.")
    return url


def refuse_forbidden(verdict):
    """verdict: what forbidden(url) returned; text is the reason to show."""
    if verdict:
        raise Refused(verdict if isinstance(verdict, str) else "The agent may not operate its own dashboard.")


class Refused(ValueError):
    """The page is outside what this task may touch. Nothing was executed."""


def host_allowed(host, allowed):
    return any(host == a or host.endswith("." + a) for a in allowed)


class Agent:
    def __init__(
        self, url, goals, *, record_dir=None, screenshots=False,
        allowed_hosts=None, forbidden=None, max_steps=MAX_STEPS, session_id=None,
    ):
        """allowed_hosts: hosts (and subdomains) this run may act on; default is the start host.
        forbidden: callable(url) -> truthy, or the reason as text, for pages never to act on."""
        task = goals.strip() if isinstance(goals, str) else "\n".join(goals).strip()
        if not task:
            raise ValueError("Supply a task")
        plan = [task]
        self.allowed_hosts = self.hosts(url, allowed_hosts)
        self.forbidden = forbidden or (lambda _url: False)
        self.max_steps = max_steps
        self.session_id = session_id
        self.readings = {}  # full text and links of visited pages, by address, for the final result
        clean_start_url(url)
        self.check_url(url)
        self.browser = Browser(url)
        self.record_dir = Path(record_dir) if record_dir else None
        self.screenshots = screenshots or bool(record_dir)
        self.state = dict(
            browser=self.browser,
            goal="\n".join(plan),
            page=None,
            decision=None,
            history=[],
            status="ready",
            reason=None,
            plan=plan,
            plan_index=0,
            decisions=[],
            elapsed_ms=0,
            started_at=None,
            record=bool(self.record_dir),
        )
        try:
            self.observe()
        except Refused:
            self.browser.close()  # redirected out of bounds on load: blocked, nothing from the page is kept
            return
        except Exception:
            self.browser.close()
            raise
        page = self.state["page"]
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
            (self.record_dir / "000000.jpg").write_bytes(base64.b64decode(page["screenshot"]))

    def observe(self):
        """Observe, then check the page's URL before anything keeps or returns it."""
        page = self.browser.observe(screenshot=self.screenshots)
        try:
            self.check_url(page["url"])
        except Refused as error:
            self.state["page"] = {
                "url": page["url"], "title": "", "text": "", "actions": [], "screenshot": "", "fingerprint": "",
            }
            self.state.update(status="blocked", reason=str(error), decision=None)
            raise
        self.state["page"] = page
        return page

    def read(self):
        """Keep the open page's text and links for the result. Read-only, and only for pages this task may use."""
        try:
            reading = clean_reading(self.browser.evaluate(READ_PAGE))
            if reading:
                self.check_url(reading["url"])
        except (Refused, StalePage, RuntimeError):
            return
        if reading:
            self.readings.pop(reading["url"], None)
            self.readings[reading["url"]] = reading
            while len(self.readings) > MAX_PAGES:
                del self.readings[next(iter(self.readings))]

    def picture(self):
        """{"url", "title", "image"} of the page right now, or None. Checked before and after the picture, because
        the page may move in between. Changes no state, so another thread may call it during a step."""
        where = "({url: location.href, title: document.title})"
        try:
            self.check_url((self.browser.evaluate(where) or {}).get("url") or "")
            image = self.browser.picture()
            page = self.browser.evaluate(where) or {}
            self.check_url(page.get("url") or "")
        except (Refused, StalePage, RuntimeError, OSError, KeyError):
            return None
        return {"url": page["url"], "title": page.get("title") or "", "image": image}

    def report(self):
        """The task's answer as a JSON-ready dict, from the pages visited."""
        self.read()
        state = self.state
        return build(state["goal"], state["status"], state["reason"], [*self.readings.values()], self.session_id)

    @staticmethod
    def hosts(url, extra):
        start = (urlsplit(url).hostname or "").lower().removeprefix("www.")
        return [h for h in [start, *(h.strip().lower().lstrip(".") for h in extra or [])] if h]

    def check_url(self, url):
        parts = urlsplit(url)
        if parts.scheme == "chrome-error":  # Chrome's own page for a site that did not load.
            raise Refused("The page could not be opened. Check the address for typing mistakes and your connection.")
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise Refused("Only http and https pages are allowed.")
        refuse_forbidden(self.forbidden(url))
        if not host_allowed(parts.hostname.lower(), self.allowed_hosts):
            raise Refused(f"The page moved to {parts.hostname}, which this task is not allowed to use.")

    def guard(self):
        """Stop the run, without acting, when the current page is out of bounds."""
        try:
            self.check_url(self.state["page"]["url"])
        except Refused as error:
            self.state.update(status="blocked", reason=str(error), decision=None)
            raise

    def snapshot(self):
        return {
            **{k: v for k, v in self.state.items() if k != "browser"},
            "elements": action_space(self.state["page"]["actions"])[0],
        }

    def command(self, name, body=None):
        body = body or {}
        state = self.state
        if name == "tick":
            try:
                self.command("predict", {})
                return self.command("act", {"fingerprint": state["page"]["fingerprint"]})
            except Refused:
                return self.snapshot()
            except StalePage:
                state["decision"] = None
                state["status"] = "ready"
                try:
                    self.observe()
                except Refused:
                    pass
                state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
                return self.snapshot()
        elif name == "predict":
            if not state["browser"]:
                raise ValueError("Start a demo first")
            if state["status"] in {"done", "blocked"}:
                raise ValueError("This run has stopped. Start a fresh demo.")
            if state["started_at"] is None:
                state["started_at"] = time.perf_counter()
            if not state["browser"].fresh(state["page"]):
                self.observe()
            state["decision"] = None
            self.guard()
            if len(state["decisions"]) >= self.max_steps * 2:
                state.update(status="blocked", reason="Reached the model-call limit.")
                raise Refused(state["reason"])
            notice = state.pop("notice", None)
            try:
                state["decision"] = choose(
                    state["page"], state["goal"], state["history"], session_id=self.session_id, notice=notice
                )
            except Invalid:
                state.update(status="blocked", reason="No valid next step was found on this page.")
                raise Refused(state["reason"]) from None
            state["decisions"].append(
                {
                    **state["decision"],
                    "fingerprint": state["page"]["fingerprint"],
                    "elapsed_ms": round((time.perf_counter() - state["started_at"]) * 1000),
                }
            )
            state["status"] = "predicted"
        elif name == "act":
            decision, page = state["decision"], state["page"]
            if not decision or body.get("fingerprint") != page["fingerprint"]:
                raise ValueError("Observe and choose before acting")
            # Consume once, before any mutation or model call. A retry cannot double-click.
            state["decision"] = None
            selected = decision["choice"]
            self.guard()
            if selected in {"DONE", "BLOCKED"}:
                if selected == "DONE":
                    time.sleep(SETTLE_SECONDS)
                if not state["browser"].fresh(page):
                    state["status"] = "ready"
                    raise StalePage("Page changed since the decision. Choose again.")
                state["status"] = "done" if selected == "DONE" else "blocked"
                state["reason"] = decision.get("reason")
                state["plan_index"] = int(selected == "DONE")
                state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
                return self.snapshot()
            action = next(a for a in page["actions"] if a["id"] == selected)
            if len(state["history"]) >= self.max_steps:
                state.update(status="blocked", reason=f"Stopped at the {self.max_steps}-action limit.")
                raise Refused(state["reason"])
            text = decision["text"] if action["kind"] == "fill" else None
            if action["kind"] == "fill" and not text:
                raise ValueError("No text was supplied for the field; nothing typed.")
            if action["kind"] == "click":
                self.read()  # the click may leave this page
            # Browser.act checks freshness immediately before input.
            try:
                state["browser"].act(action, page, text=text)
            except StalePage:
                state["notice"] = f'{action["kind"]} "{action["label"][:90]}": the page changed or something covers it'
                raise
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            # Record execution before observing. A stale post-action observation must not erase the action.
            state["history"].append(
                {
                    "step": len(state["history"]) + 1,
                    "action": action["label"],
                    "kind": action["kind"],
                    "choice": selected,
                    "latency_ms": decision["latency_ms"],
                    "text": text,
                    "operation": decision["operation"],
                    "target": decision["target"],
                    "page_changed": None,
                    "url": page["url"],
                    "usage": decision["usage"],
                    "executed_ms": round((time.perf_counter() - state["started_at"]) * 1000),
                    "elapsed_ms": state["elapsed_ms"],
                }
            )
            try:
                self.observe()
            except Refused:
                state["history"][-1].update(url=state["page"]["url"], page_changed=True)
                raise
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            state["history"][-1].update(
                page_changed=state["page"]["fingerprint"] != page["fingerprint"],
                after=state["page"]["fingerprint"],
                url=state["page"]["url"],
                elapsed_ms=state["elapsed_ms"],
            )
            if state["record"]:
                (self.record_dir / f"{state['elapsed_ms']:06d}.jpg").write_bytes(
                    base64.b64decode(state["page"]["screenshot"])
                )
            repeated = state["history"][-3:]
            idle = state["history"][-MAX_IDLE_STEPS:]
            state["status"] = "ready"
            if len(repeated) == 3 and all(h["page_changed"] is False and h["kind"] != "wait" for h in repeated):
                state.update(status="blocked", reason="Three actions in a row changed nothing.")
            elif sum(h["kind"] != "wait" and h.get("after") == state["history"][-1].get("after")
                     and h["choice"] == selected for h in state["history"]) >= MAX_REPEATS and action["kind"] != "wait":
                state.update(status="blocked", reason="Going in circles: the same step led to the same page again.")
            elif len(idle) == MAX_IDLE_STEPS and all(h["kind"] in {"wait", "scroll"} for h in idle):
                state.update(status="blocked", reason="Only waiting and scrolling; no progress.")
        else:
            raise ValueError("Unknown command")
        return self.snapshot()

    def run(self):
        while self.state["status"] not in {"done", "blocked"}:
            yield self.command("tick")

    def close(self):
        self.browser.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
