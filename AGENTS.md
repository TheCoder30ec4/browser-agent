# Jev Ultrafast (local fork)

Read README.md before editing. This is a fork of browser-use/jev-ultrafast (MIT). Two decision modes: with `JEV_API_KEY` set, a chat model (the brain: `LLM_MODEL` on the gateway, or hosted through `BRAIN_MODEL`) decides each step and writes the text, and Jev on OpenRouter picks the element (`brain.py`); without it, the gateway's `POST /v1/decide` does both. One loopback server (`jev`) serves the dashboard API and the authenticated `/mcp` endpoint.

Loop: page -> numbered controls -> operation + target -> execution. The gateway picks the operation and target; the code checks them against what was observed before acting.

- The input is one natural-language goal. Do not add site-specific plans or hardcoded field values. Keep the goal plain; extra rules in it lowered accuracy.
- Targets must map to observed elements and offered operations. Never let the model emit selectors, coordinates or executable code.
- Fill text comes from the text helper (`stream_chat`). Check its output before typing.
- Send Jev only element names and states, the goal and recent steps. Never send it page text, page addresses or gateway credentials. Each hosted service gets only its own key.
- Results (`results.py`) use only visited, allowed pages. The model names links by ID; code fills in observed addresses. Saved results stay out of git.
- Take pictures only through `capture` in `browser.py`. Its lock keeps pictures apart from each other and from input: overlapping pictures make later clicks land on the wrong element. Never return a picture of a page the task may not use.
- Never retry a browser mutation. Log an action before observing its result. A stale retry may reuse a generated value only if its entire helper input is unchanged.
- Keep the safety limits in `agent.py` and `runner.py` (start host, allowed hosts, http/https only, own dashboard blocked, step limit, one task at a time). Do not loosen them without reporting it.
- Every model call goes through `usage.logged`, so cost per API stays complete. The log holds numbers and names only: never prompts, replies, page text, addresses or keys. Never show an unknown price as zero.
- Cloud files (`compose.yaml`, `Dockerfile`, `deploy/`): publish only ports 80 and 443, keep secrets out of the browser container, and keep `JEV_BLOCK_PRIVATE_NETWORK=1`.
- Keep credentials server-side. Store API keys as SHA-256 hashes only. Never print or log keys, gateway headers or the `.env` contents. The one-time sign-in link is the only secret the server prints.
- Tests are offline: fake the gateway and the browser, use temporary data directories, and never call paid APIs. `scripts/smoke.py` and `jev check` are live and not run by pytest.
- A DONE choice is the model's opinion. Verify actual outcomes independently in examples and scripts.
- Keep README claims consistent with the code and the measured numbers. Do not reuse the TypeSafe-era numbers in `docs/`.
- Do not commit or push unless the user requests it.

Checks: `uv run ruff check .`, `uv run pytest`, `node --check jev_ultrafast/static/app.js`, `node --check jev_ultrafast/snapshot.js`, `uv build`.
