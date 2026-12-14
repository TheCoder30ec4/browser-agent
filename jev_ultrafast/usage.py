"""Request log, like a gateway's: every model call and MCP request, with tokens, time and cost per API.

Stores numbers and names only: no prompts, replies, page text, page addresses, keys or headers."""

import os
import sqlite3
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .keys import _Conn, now

KEEP_DAYS = 90
# USD per million tokens (input, output), list prices on 2026-12-14. For services that do not report a cost.
PRICES = {
    "groq/openai/gpt-oss-20b": (0.17, 0.36),
    "groq/openai/gpt-oss-120b": (0.33, 0.71),
    "groq/qwen/qwen3.8-27b": (0.80, 4.00),
}
SUMS = (
    "COUNT(*) AS calls, COALESCE(SUM(status != 'ok'), 0) AS failed, COALESCE(SUM(input_tokens), 0) AS input_tokens,"
    " COALESCE(SUM(output_tokens), 0) AS output_tokens, ROUND(TOTAL(cost_usd), 6) AS cost_usd,"
    " COALESCE(SUM(status = 'ok' AND cost_usd IS NULL), 0) AS calls_without_price"
)
current = ContextVar("jev_usage", default=None)  # (store, task id) of the task this thread works for


def prices():
    """The table above plus JEV_PRICES, such as groq/openai/gpt-oss-20b=0.17/0.36,groq/other=1/2."""
    table = dict(PRICES)
    for item in os.environ.get("JEV_PRICES", "").split(","):
        name, _, price = item.strip().rpartition("=")
        try:
            paid, earned = (float(p) for p in price.split("/"))
        except ValueError:
            continue
        if name and paid >= 0 and earned >= 0:
            table[name] = (paid, earned)
    return table


def count(usage, *names):
    for name in names:
        if type(usage.get(name)) is int:
            return usage[name]
    return None


def cost_of(service, model, usage):
    """(USD or None, where it came from). The service's own figure wins over the price table."""
    reported = usage.get("cost")
    if type(reported) in (int, float):
        return float(reported), "reported"
    price = prices().get(f"{service.lower()}/{model}")
    paid, earned = count(usage, "prompt_tokens", "input_tokens"), count(usage, "completion_tokens", "output_tokens")
    if price and paid is not None and earned is not None:
        return (paid * price[0] + earned * price[1]) / 1e6, "estimated"
    return None, "unknown"


@contextmanager
def track(store, task_id):
    """Model calls made inside this block are logged under the task."""
    token = current.set((store, task_id) if store else None)
    try:
        yield
    finally:
        current.reset(token)


def logged(service, model, purpose, call, usage_of):
    """Run one model call and log it. A logging problem never affects the call."""
    started, where = time.perf_counter(), current.get()
    try:
        result = call()
    except Exception:
        if where:
            where[0].call(where[1], service, model, purpose, "failed", time.perf_counter() - started, {})
        raise
    if where:
        usage = usage_of(result)
        where[0].call(
            where[1], service, model, purpose, "ok", time.perf_counter() - started,
            usage if isinstance(usage, dict) else {},
        )
    return result


class UsageStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        os.chmod(self.path, 0o600)
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, at TEXT NOT NULL, source TEXT,"
                " goal TEXT, status TEXT, seconds REAL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, at TEXT NOT NULL, task_id TEXT,"
                " service TEXT, model TEXT, purpose TEXT, status TEXT, ms INTEGER, input_tokens INTEGER,"
                " output_tokens INTEGER, cost_usd REAL, cost_source TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS calls_task ON calls (task_id)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY, at TEXT NOT NULL, key_id TEXT,"
                " tool TEXT, task_id TEXT, status TEXT, ms INTEGER)"
            )
            db.execute("UPDATE tasks SET status = 'interrupted' WHERE status = 'running'")  # jev was restarted
        self.prune()

    def db(self):
        return _Conn(self.path)

    def write(self, sql, values):
        try:
            with self.db() as db:
                db.execute(sql, values)
        except (sqlite3.Error, OSError) as error:
            print(f"jev: usage log not written: {type(error).__name__}", file=sys.stderr)

    def prune(self):
        for table in ("tasks", "calls", "requests"):
            self.write(f"DELETE FROM {table} WHERE at < ?", (since(KEEP_DAYS),))

    # --- writing --------------------------------------------------------------------------------------------
    def task(self, task_id, source, goal):
        self.prune()
        self.write("INSERT OR REPLACE INTO tasks VALUES (?, ?, ?, ?, 'running', NULL)", (task_id, now(), source, goal))

    def task_end(self, task_id, status, seconds):
        self.write("UPDATE tasks SET status = ?, seconds = ? WHERE task_id = ?", (status, round(seconds, 1), task_id))

    def call(self, task_id, service, model, purpose, status, seconds, usage):
        cost, source = cost_of(service, model, usage) if status == "ok" else (None, "unknown")
        self.write(
            "INSERT INTO calls (at, task_id, service, model, purpose, status, ms, input_tokens, output_tokens,"
            " cost_usd, cost_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                now(), task_id, service, model, purpose, status, round(seconds * 1000),
                count(usage, "prompt_tokens", "input_tokens"), count(usage, "completion_tokens", "output_tokens"),
                cost, source,
            ),
        )

    def request(self, key_id, tool, task_id, status, seconds):
        self.write(
            "INSERT INTO requests (at, key_id, tool, task_id, status, ms) VALUES (?, ?, ?, ?, ?, ?)",
            (now(), key_id, tool, str(task_id)[:40] if task_id else None, status, round(seconds * 1000)),
        )

    # --- reading --------------------------------------------------------------------------------------------
    def rows(self, sql, values=()):
        with self.db() as db:
            return [dict(r) for r in db.execute(sql, values).fetchall()]

    def for_task(self, task_id):
        """Cost of one task: the total, and each API on its own."""
        total = self.rows(f"SELECT {SUMS} FROM calls WHERE task_id = ?", (task_id,))[0]
        apis = self.rows(
            f"SELECT service, model, purpose, {SUMS}, MAX(cost_source) AS cost_source, SUM(ms) AS ms FROM calls"
            " WHERE task_id = ? GROUP BY service, model, purpose ORDER BY MIN(id)", (task_id,),
        )
        return {**total, "apis": apis}

    def report(self, days=30, limit=50):
        """Totals, each API, recent tasks with their cost per API, recent model calls and recent MCP requests."""
        if type(days) is not int or not 1 <= days <= KEEP_DAYS:
            raise ValueError(f"days must be a whole number from 1 to {KEEP_DAYS}.")
        start = (since(days),)
        total = self.rows(f"SELECT {SUMS} FROM calls WHERE at >= ?", start)[0]
        total["tasks"] = self.rows("SELECT COUNT(*) AS n FROM tasks WHERE at >= ?", start)[0]["n"]
        apis = self.rows(
            f"SELECT service, model, COUNT(DISTINCT task_id) AS tasks, {SUMS}, MAX(cost_source) AS cost_source,"
            " ROUND(AVG(ms)) AS average_ms FROM calls WHERE at >= ? GROUP BY service, model ORDER BY cost_usd DESC",
            start,
        )
        for api in apis:
            api["cost_per_task_usd"] = round(api["cost_usd"] / api["tasks"], 6) if api["tasks"] else None
        tasks = self.rows("SELECT * FROM tasks WHERE at >= ? ORDER BY at DESC, rowid DESC LIMIT ?", (*start, limit))
        return {
            "days": days, "total": total, "apis": apis,
            "tasks": [{**t, "usage": self.for_task(t["task_id"])} for t in tasks],
            "calls": self.rows("SELECT * FROM calls WHERE at >= ? ORDER BY id DESC LIMIT ?", (*start, 2 * limit)),
            "requests": self.rows("SELECT * FROM requests WHERE at >= ? ORDER BY id DESC LIMIT ?", (*start, limit)),
        }


def since(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
