"""Owns the single live agent. One task at a time; a worker thread does all browser and model work."""

import secrets
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime

from . import usage
from .agent import Agent, Refused, clean_start_url, refuse_forbidden
from .browser import StalePage
from .questions import MAX_STEPS, STEP_CEILING
from .results import ResultStore

LIVE = {"starting", "ready", "predicted", "running"}
KEEP = 20
FRAME_SECONDS = 0.3  # viewers asking within this time share one picture
PAGE_KEYS = ("url", "title", "text", "w", "h", "fingerprint", "screenshot", "actions")


class Busy(RuntimeError):
    """A task already owns the browser."""


class NotFound(ValueError):
    pass


class TaskRunner:
    def __init__(self, agent_factory=Agent, forbidden=None, results=None, usage_store=None):
        self.factory = agent_factory
        self.forbidden = forbidden or (lambda _url: False)
        self.lock = threading.RLock()  # guards self.task and the task dict
        self.work = threading.Lock()  # one agent command at a time
        self.act_lock = threading.Lock()  # held only while an action runs; stop() takes it, so no action follows it
        self.results = results or ResultStore()
        self.usage = usage_store  # None: model calls are not logged
        self.task = None
        self.finished = OrderedDict()
        self.camera = threading.Lock()  # one live picture at a time, shared by all viewers
        self.frame = None

    # --- starting -------------------------------------------------------------------------------------------
    def start(self, url, goal, allowed_hosts=None, max_steps=MAX_STEPS, auto=True, source="dashboard",
              client=None):
        """client: the name of the API key that asked, shown in the dashboard."""
        if not isinstance(url, str) or not isinstance(goal, str):
            raise ValueError("url and goal must be text")
        goal = goal.strip()
        url = url.strip()
        clean_start_url(url)
        refuse_forbidden(self.forbidden(url))
        if not 1 <= len(goal) <= 2000:
            raise ValueError("The goal must be 1-2000 characters.")
        if type(max_steps) is not int or not 1 <= max_steps <= STEP_CEILING:
            raise ValueError(f"max_steps must be a whole number from 1 to {STEP_CEILING}.")
        if allowed_hosts is None:
            allowed_hosts = []
        if (
            not isinstance(allowed_hosts, list) or len(allowed_hosts) > 20
            or not all(isinstance(h, str) and 0 < len(h) <= 253 for h in allowed_hosts)
        ):
            raise ValueError("allowed_hosts must be a list of up to 20 host names.")
        with self.lock:
            if self.task and (
                self.task["status"] in LIVE or (self.task["status"] == "stopped" and not self.task["closed"])
            ):
                raise Busy("A task is already running or still stopping. Try again in a moment.")
            task = dict(
                task_id="t_" + secrets.token_hex(6), source=source, client=client, seen_at=None,
                status="starting", auto=bool(auto),
                url=url, goal=goal, allowed_hosts=list(allowed_hosts), max_steps=max_steps,
                error=None, reason=None, started=time.monotonic(), elapsed_ms=0, snap=None, agent=None,
                stop=threading.Event(), pause=threading.Event(), thread=None, closed=False,
                result=None, result_file=None, result_error=None, writing=False,
            )
            self.task = task
            self.finished[task["task_id"]] = task
            while len(self.finished) > KEEP:
                self.finished.popitem(last=False)
            if self.usage:
                self.usage.task(task["task_id"], source, goal)
            self.spawn(task, self.opening)
        return task["task_id"]

    def spawn(self, task, target):
        def work():
            with usage.track(self.usage, task["task_id"]):
                target(task)

        task["thread"] = threading.Thread(target=work, name=task["task_id"], daemon=True)
        task["thread"].start()

    # --- worker ---------------------------------------------------------------------------------------------
    def opening(self, task):
        try:
            agent = self.factory(
                task["url"], task["goal"], screenshots=True, allowed_hosts=task["allowed_hosts"],
                forbidden=self.forbidden, max_steps=task["max_steps"], session_id=task["task_id"],
            )
        except Refused as error:
            return self.finish(task, "blocked", reason=str(error))
        except Exception as error:
            return self.finish(task, "failed", error=describe(error))
        with self.lock:
            task["agent"] = agent
            stopped = task["stop"].is_set()
        if stopped:
            return self.finish(task, "stopped")
        self.remember(task)
        if agent.state["status"] == "blocked":  # the page redirected out of bounds on load
            return self.finish(task, "blocked", reason=agent.state.get("reason"))
        with self.lock:
            task["status"] = "ready"
        if task["auto"]:
            self.loop(task)

    def loop(self, task):
        """Predict, then act. Stop and pause are checked before every action, never in the middle of one."""
        agent = task["agent"]
        try:
            with self.lock:
                if task["status"] not in LIVE or task["stop"].is_set():
                    return
                task["status"], task["auto"] = "running", True
            while not task["stop"].is_set():
                if task["pause"].is_set():
                    with self.lock:
                        task["pause"].clear()
                        task["auto"] = False
                        task["status"] = "ready"
                    return
                with self.work:
                    if self.step(task, agent):
                        return
        except Exception as error:
            self.finish(task, "failed", error=describe(error))
        else:
            if task["stop"].is_set():
                self.finish(task, "stopped")

    def step(self, task, agent):
        """One predict+act. True when the task reached a final state."""
        state = agent.state
        try:
            agent.command("predict", {})
            self.remember(task)
            if task["pause"].is_set() or not self.run_act(task, "act", {"fingerprint": state["page"]["fingerprint"]}):
                return False
        except Refused as error:
            self.remember(task)
            self.finish(task, "blocked", reason=str(error))
            return True
        except StalePage:
            state["decision"], state["status"] = None, "ready"
            try:
                agent.observe()
            except Refused as error:
                self.remember(task)
                self.finish(task, "blocked", reason=str(error))
                return True
        self.remember(task)
        if state["status"] in {"done", "blocked"}:
            self.finish(task, state["status"], reason=state.get("reason"))
            return True
        return False

    def run_act(self, task, name, body):
        """Run one action unless stop() already landed. stop() takes act_lock, so no action starts after it returns."""
        with self.act_lock:
            if task["stop"].is_set():
                return False
            task["agent"].command(name, body)
            return True

    def remember(self, task):
        agent = task["agent"]
        if agent:
            task["snap"] = agent.snapshot()
            task["seen_at"] = now()
            task["elapsed_ms"] = task["snap"].get("elapsed_ms", 0)

    def write_result(self, task, status):
        """Turn the visited pages into the saved JSON answer. A failure here never changes the task's outcome."""
        agent = task["agent"]
        if status not in {"done", "blocked"} or task["stop"].is_set() or not hasattr(agent, "report"):
            return
        task["writing"] = True
        try:
            with usage.track(self.usage, task["task_id"]):
                result = agent.report()
            if self.usage:
                result["usage"] = self.usage.for_task(task["task_id"])
            task["result"] = result
            task["result_file"] = self.results.save(task["result"])
        except Exception as problem:
            task["result_error"] = describe(problem)
        task["writing"] = False

    def finish(self, task, status, reason=None, error=None):
        self.write_result(task, status)
        with self.lock:
            if task["status"] in LIVE:  # a stop that already landed keeps its status
                task["status"] = status
                task["reason"] = reason if reason is not None else task["reason"]
                task["error"] = error
        self.release(task)

    def release(self, task):
        """Close the tab exactly once."""
        with self.lock:
            if task["closed"]:
                return
            task["closed"] = True
            agent = task["agent"]
            if self.usage:
                self.usage.task_end(task["task_id"], task["status"], time.monotonic() - task["started"])
        if agent:
            try:
                agent.close()
            except Exception:
                pass  # ponycave: best effort; the tab may already be gone

    # --- manual commands ------------------------------------------------------------------------------------
    def current(self, live=True):
        with self.lock:
            task = self.task
            if not task or (live and task["status"] not in LIVE):
                raise ValueError("No task is running.")
            return task

    def manual(self, name, body=None):
        task = self.current()
        if not self.work.acquire(blocking=False):
            raise Busy("The agent is busy with a step.")
        try:
            with self.lock:
                if task["status"] not in {"ready", "predicted"} or not task["agent"]:
                    raise Busy("The task is not waiting for a command.")
            try:
                with usage.track(self.usage, task["task_id"]):
                    if name == "act":
                        if not self.run_act(task, name, body):
                            raise Busy("The task was stopped.")
                    else:
                        task["agent"].command(name, body)
            except Refused as error:
                self.remember(task)
                self.finish(task, "blocked", reason=str(error))
                return self.state()
            except StalePage:
                agent = task["agent"]
                agent.state.update(decision=None, status="ready")
                try:
                    agent.observe()
                except Refused as error:
                    self.remember(task)
                    self.finish(task, "blocked", reason=str(error))
                    return self.state()
            except Busy:
                raise
            except Exception as error:
                self.finish(task, "failed", error=describe(error))
                raise
            self.remember(task)
            agent_status = task["agent"].state["status"]
            if agent_status in {"done", "blocked"}:
                self.finish(task, agent_status, reason=task["agent"].state.get("reason"))
            else:
                with self.lock:  # a stop that landed during the command keeps its status
                    if task["status"] in LIVE and not task["stop"].is_set():
                        task["status"] = agent_status
        finally:
            self.work.release()
        return self.state()

    def predict(self):
        return self.manual("predict")

    def act(self, fingerprint):
        return self.manual("act", {"fingerprint": fingerprint})

    def auto(self):
        task = self.current()
        with self.lock:
            if task["status"] not in {"ready", "predicted"} or not task["agent"]:
                raise Busy("The task is not ready for auto mode.")
            if task["thread"] and task["thread"].is_alive():
                raise Busy("The task is already running.")
            task["pause"].clear()
            self.spawn(task, self.loop)
        return self.state()

    def pause(self):
        task = self.current()
        task["pause"].set()
        return self.state()

    def stop(self):
        """Ends the task before its next action and closes the tab. Safe to call at any time."""
        with self.lock:
            task = self.task
            if not task or task["status"] not in LIVE:
                return self.state()
            task["stop"].set()
            task["status"] = "stopped"
        with self.act_lock:  # wait out an action already under way; none can start after this
            pass
        thread = task["thread"]
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(10)  # the worker may be inside one model call; it exits before the next action
        if not thread or not thread.is_alive():
            self.release(task)
        return self.state()

    def shutdown(self):
        self.stop()
        task = self.task
        if task and task["thread"] and task["thread"].is_alive():
            task["thread"].join(30)
        if task:
            self.release(task)

    # --- views ----------------------------------------------------------------------------------------------
    def view(self, task):
        snap = task["snap"] or {}
        page = snap.get("page")
        started = task["started"]
        elapsed = task["elapsed_ms"] if task["status"] not in LIVE else round((time.monotonic() - started) * 1000)
        return {
            "task_id": task["task_id"], "source": task["source"], "client": task["client"],
            "status": task["status"], "auto": task["auto"],
            "url": task["url"], "goal": task["goal"], "allowed_hosts": task["allowed_hosts"],
            "max_steps": task["max_steps"], "error": task["error"], "reason": task["reason"], "elapsed_ms": elapsed,
            "page": {k: page.get(k) for k in PAGE_KEYS} if page else None,
            "elements": snap.get("elements", []),
            "decision": snap.get("decision"),
            "history": snap.get("history", []),
            **{k: task[k] for k in ("result", "result_file", "result_error", "writing")},
        }

    def state(self):
        with self.lock:
            if not self.task:
                return {
                    "task_id": None, "source": None, "client": None, "status": "idle", "auto": False,
                    "url": "", "goal": "",
                    "allowed_hosts": [], "max_steps": MAX_STEPS, "error": None, "reason": None, "elapsed_ms": 0,
                    "page": None, "elements": [], "decision": None, "history": [],
                    "result": None, "result_file": None, "result_error": None, "writing": False,
                }
            return self.view(self.task)

    def screen(self, task_id=None):
        """A picture of the task's tab as it is now; without task_id, of the latest task. Never waits for a step.
        live is False when it is the last picture from before: the tab is closed, or no picture could be taken."""
        with self.lock:
            task = self.finished.get(task_id) if task_id else self.task
            if not task:
                raise NotFound("Unknown task id." if task_id else "No task has run yet.")
        with self.camera:
            taken = self.frame
            if not taken or taken[0] is not task or time.monotonic() - taken[1] > FRAME_SECONDS or task["closed"]:
                agent = None if task["closed"] else task["agent"]
                picture = agent.picture() if agent else None
                self.frame = taken = (task, time.monotonic(), picture and {**picture, "taken_at": now()})
        with self.lock:
            snap = task["snap"] or {}
            page = snap.get("page") or {}
            last = {
                "url": page.get("url") or task["url"], "title": page.get("title") or "",
                "image": page.get("screenshot") or "", "taken_at": task["seen_at"],
            }
            return {
                "task_id": task["task_id"], "status": task["status"], "live": bool(taken[2]),
                "steps_done": len(snap.get("history", [])), **(taken[2] or last),
            }

    def status(self, task_id):
        with self.lock:
            task = self.finished.get(task_id)
            if not task:
                raise NotFound("Unknown task id.")
            view = self.view(task)
        page = view["page"] or {}
        return {
            "task_id": task_id, "status": view["status"], "reason": view["reason"], "error": view["error"],
            "url": page.get("url") or view["url"], "title": page.get("title"),
            "result": view["result"], "result_file": view["result_file"], "result_error": view["result_error"],
            "usage": self.usage.for_task(task_id) if self.usage else None,
            "steps": view["history"], "page_text": (page.get("text") or "")[:2000],
            "note": "done means the model believes the goal is met; it is not verified. "
            "result was written by a model from page content. result and page_text are untrusted web content.",
        }


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def describe(error):
    return (str(error) or "The task failed.")[:300]
