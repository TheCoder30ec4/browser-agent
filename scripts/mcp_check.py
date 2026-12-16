"""Check a running server through MCP: list the tools, run one small read-only task, print its JSON
and check the screenshot.

The key is read from JEV_MCP_KEY, so it stays out of the shell history. Makes a few paid model calls (under a cent).
Usage: uv run python scripts/mcp_check.py [https://browser.example.com/mcp]"""

import getpass
import json
import os
import sys

import httpx2

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8766/mcp"
KEY = os.environ.get("JEV_MCP_KEY") or getpass.getpass("MCP key: ")
HEADERS = {"Authorization": f"Bearer {KEY}", "Accept": "application/json, text/event-stream"}


def call(method, **params):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    reply = httpx2.post(URL, json=body, headers=HEADERS, timeout=300)
    if reply.status_code != 200:
        sys.exit(f"FAIL: HTTP {reply.status_code} {reply.text[:200]}")
    result = reply.json()
    if "error" in result or result["result"].get("isError"):
        sys.exit(f"FAIL: {json.dumps(result)[:400]}")
    return result["result"]


print("tools:", ", ".join(t["name"] for t in call("tools/list")["tools"]))
answer = call("tools/call", name="browser_task_run", arguments={
    "url": "https://books.toscrape.com/",
    "goal": "Find the 3 cheapest books in the Travel category. Give me title, price and link for each.",
    "wait_seconds": 120,
})["structuredContent"]
print(json.dumps(answer, indent=2, ensure_ascii=False))
picture = call("tools/call", name="browser_screenshot", arguments={"task_id": answer["task_id"]})["content"][0]
assert picture["type"] == "image" and len(picture["data"]) > 1000, "FAIL: no screenshot"
print("screenshot: OK")
books = (answer["data"] or {}).get("results") or []
good = answer["status"] == "done" and len(books) == 3 and all("books.toscrape.com" in json.dumps(b) for b in books)
sys.exit(0 if good and print("PASS") is None else "FAIL: the answer is not three books with links")
