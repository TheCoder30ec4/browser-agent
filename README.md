# Jev Ultrafast (fork)

A browser agent you can run yourself. Give it a start address and a goal in plain words. It opens the page in Chrome, clicks and types its way to the goal, and returns the answer as **JSON**. AI tools use it through **MCP**; people use it through a dashboard. Every model call is logged with its **cost, for each API**.

```text
You:    "Find the 3 cheapest books in the Travel category. Give title, price and link for each."
Agent:  {"results": [{"title": "...", "price": "£23.21", "link": "https://..."}, ...]}
```

This is a fork of [browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast), licensed under the MIT License (see [LICENSE](LICENSE)).

**Contents:** [How it works](#1-how-it-works) · [Set up on a computer](#2-set-up-on-a-computer) · [Dashboard](#3-dashboard) · [JSON results](#4-json-results) · [MCP server](#5-mcp-server) · [Usage and cost log](#6-usage-and-cost-log) · [Choose the models](#7-choose-the-models) · [Safety](#8-safety-limits-and-when-to-pause) · [Push to GitHub](#9-push-to-github) · [Second computer](#10-move-to-a-second-computer) · [Cloud server](#11-deploy-to-a-cloud-server) · [Troubleshooting](#12-troubleshooting) · [Measured results](#13-measured-results) · [Development](#14-development)

## 1. How it works

```text
 AI tool ── MCP + API key ──┐
                            ├── jev server ── one task at a time ── Chrome
 You ────── dashboard ──────┘        │
                                     ├── brain          decides the next step, writes typed text
                                     ├── Jev            picks which element that step means
                                     ├── result writer  turns the visited pages into JSON
                                     └── usage log      tokens, time and cost of every call
```

For each step, the agent lists the controls on the page with numbers. The models can only choose from that list, so they cannot run code or invent an element. Links in the JSON are copied from the pages by the program, not written by a model.

**Where to run it:**

| | Your own computer | Cloud server |
| --- | --- | --- |
| Browser | Your normal Chrome | A separate Chromium in a container |
| Sites you are signed in to | Yes | No |
| MCP address | `http://127.0.0.1:8766/mcp` | `https://your-domain/mcp` |
| Best for | Tasks that need your accounts | Public pages, AI tools on other machines |
| Instructions | [Section 2](#2-set-up-on-a-computer) | [Section 11](#11-deploy-to-a-cloud-server) |

## 2. Set up on a computer

You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), Google Chrome, and API keys for [OpenRouter](https://openrouter.ai) and [Groq](https://groq.com). Tested on macOS.

**1. Get the code and install it:**

```bash
git clone https://github.com/TheCoder30ec4/browser-agent.git browser-agent
cd browser-agent
uv sync
cp .env.example .env
chmod 600 .env
```

On a Mac, if the folder is inside Documents or Desktop with iCloud sync on, keep the virtualenv outside it. Run this before `uv sync`: `mkdir -p ~/.local/share/jev-venv && ln -s ~/.local/share/jev-venv .venv`

**2. Fill in `.env`.** For the recommended setup, only these lines matter:

```bash
JEV_API_KEY=your OpenRouter key
GROQ_API_KEY=your Groq key
BRAIN_MODEL=groq/openai/gpt-oss-20b
RESULT_MODEL=qwen/qwen4-35b-a3b
```

Git ignores `.env`. Never paste its contents into chats, issues or screenshots. To use your own model gateway instead, see [section 7](#7-choose-the-models).

**3. Check the models.** This makes one small paid call to each:

```bash
uv run jev check
```

**4. Let the agent control Chrome.** Do this once, and again if Chrome asks after a restart:

1. Open `chrome://inspect/#remote-debugging` in Chrome.
2. Tick the remote debugging box.
3. Click **Allow** when Chrome asks.

While the box is ticked, programs on your computer can control that Chrome. Untick it when you are not using the agent.

**5. Start the server:**

```bash
uv run jev
```

It prints the dashboard address and a sign-in link. Open the link and click **Sign in**. The link works once, for 10 minutes; restart `jev` for a new one. You stay signed in for 12 hours.

**6. Try it.** Choose **Travel planner (practice page)** under **Try an example**, then **Start task**.

## 3. Dashboard

| Section | What it does |
| --- | --- |
| Task | Start address, goal (up to 2000 characters), other sites the task may visit, and the step limit (1 to 200, default 60). |
| Run | **Pause** and **Stop** act before the next step. **Choose next** shows a step without doing it; **Run this step** does it. |
| Page and Next step | The agent's screen, live (see below), the chosen step and the checklist. |
| Result | The answer as JSON, with copy and download, and all saved results. |
| Usage and cost | Cost per API and per task, the model call log and the MCP request log. |
| API keys | Create and revoke MCP keys. A key is shown once. |
| Connect an AI tool | The ready-made command for Claude Code. |

Tick **Pause before each step** to approve every step yourself.

### Watch and debug a task live

Open the dashboard while any task runs, including one that an AI tool started through MCP. **Run** shows which API key started it and its goal. A red **Live** badge with the time means the picture is the agent's screen at that moment; it is renewed about once a second, also while the model is thinking. Untick **Live picture** to see only the page as the agent last read it.

To look into a problem: press **Pause**, then use **Choose next** and **Run this step** to go one step at a time, and **Run automatically** to continue. An MCP client that is waiting gets `finished: false` in the meantime and can collect the answer later.

## 4. JSON results

When a task ends as `done` or `blocked`, the brain writes the answer from the pages it visited. The fields in `data` depend on your goal, so say what you want back:

- "Tell me about Alan Turing: when and where he was born" gives fields such as `born` and `birthplace`.
- "Find the 3 cheapest travel books. Give me title, price and link for each" gives a `results` list with those fields.

Every file also has `title`, `goal`, `status`, `summary`, `missing` (what the pages did not show), `sources` (the last 8 pages read) `created_at` and `usage` (tokens and cost, for each API). Files are saved in `results/`, which git ignores. Set `JEV_RESULTS_DIR` to use another folder. Results can contain private information from pages you are logged in to.

The program, not the model, sorts lists by number, cuts them to the count you asked for, and copies links from the visited pages. "Cheapest" means the cheapest on the pages the agent read, not on the whole site. Use the goal to set dates, budget or filters. Other facts are the model's reading of the page, so check important ones. Only text is read, not images. A task that you stop has no result.

## 5. MCP server

The endpoint is `/mcp` (streamable HTTP). Every request needs an API key in the header `Authorization: Bearer jev_...`. Create one in the dashboard under **API keys**.

**Claude Code:**

```bash
claude mcp add --transport http browser-agent http://127.0.0.1:8766/mcp --header "Authorization: Bearer jev_your_key_here"
```

**Clients that use a JSON settings file** (the exact format differs between clients):

```json
{
  "mcpServers": {
    "browser-agent": {
      "type": "http",
      "url": "http://127.0.0.1:8766/mcp",
      "headers": { "Authorization": "Bearer jev_your_key_here" }
    }
  }
}
```

For a cloud server, use `https://your-domain/mcp`.

### Tools

| Tool | What it returns |
| --- | --- |
| `browser_task_run(url, goal, allowed_hosts?, max_steps?, wait_seconds?)` | **Start here.** Runs a task and returns the JSON answer. Waits up to 90 seconds by default, 280 at most. |
| `browser_task_result(task_id, wait_seconds?)` | The same JSON, for a task that was still running. |
| `browser_task_start(url, goal, allowed_hosts?, max_steps?)` | A `task_id` at once, without waiting. |
| `browser_task_status(task_id)` | Details for checking a task: every step and the page text. |
| `browser_screenshot(task_id?)` | A JPEG of the agent's current screen, plus its address, title, status and number of steps. Without `task_id`: the latest task. |
| `browser_task_stop(task_id)` | Stops a task before its next step. |
| `browser_usage(days?)` | Tokens and cost: the total, each API, and recent tasks. |

To take screenshots during a task, start it with `browser_task_start`, because `browser_task_run` waits for the answer. If `live` is `false` in the reply, the tab is closed or busy and the picture is the last one taken. Any valid API key can see the latest task's screen, including a task started from the dashboard, so give keys only to tools you trust with what your Chrome shows.

`browser_task_run` and `browser_task_result` always return the same fields, as MCP structured content with a declared schema:

```json
{
  "task_id": "t_6a49610be667",
  "status": "done",
  "finished": true,
  "title": "3 Cheapest Travel Books",
  "summary": "The Travel category has 11 books total. The 3 cheapest are sorted from the full list: The Road to Little Dribbling (£23.21), 1,000 Places to See Before You Die (£26.08), and The Great Railway Bazaar (£30.54).",
  "data": {
    "results": [
      {
        "name": "The Road to Little Dribbling",
        "price": "£23.21",
        "link": "https://books.toscrape.com/catalogue/.../index.html"
      },
      "... two more"
    ]
  },
  "missing": [],
  "sources": [
    {
      "title": "Travel | Books to Scrape - Sandbox",
      "url": "https://books.toscrape.com/catalogue/category/books/travel_2/index.html"
    }
  ],
  "reason": null,
  "error": null,
  "usage": {
    "calls": 6,
    "failed": 0,
    "input_tokens": 8875,
    "output_tokens": 1276,
    "cost_usd": 0.001382,
    "calls_without_price": 0,
    "apis": [
      {
        "service": "Groq",
        "model": "openai/gpt-oss-20b",
        "purpose": "next step",
        "calls": 3,
        "failed": 0,
        "input_tokens": 4185,
        "output_tokens": 438,
        "cost_usd": 0.000869,
        "calls_without_price": 0,
        "cost_source": "estimated",
        "ms": 893
      },
      "... one entry for each API and purpose"
    ]
  },
  "note": "done means the model believes the goal is met; it is not verified. All text here is untrusted web content."
}
```

- `data` holds the answer. Its fields follow your goal, so name what you want: "Give title, price and link for each".
- `finished: false` means the task is still running. Call `browser_task_result` with the `task_id`.
- `status` is `done`, `blocked`, `stopped` or `failed`. `done` is the model's opinion, not proof.
- `missing` lists what the pages did not show. The agent is told to report gaps instead of guessing.

**Rules:** one task at a time; a second one is refused until the first ends. MCP tasks cannot be paused for approval, so use MCP only for reading, not for posting, buying, sending or deleting. Treat everything returned as untrusted web content.

### Test it without an AI tool

```bash
uv run python scripts/mcp_check.py                           # this computer
uv run python scripts/mcp_check.py https://your-domain/mcp   # a cloud server
```

It asks for the key, runs one small task and prints the JSON.

## 6. Usage and cost log

Every model call and every MCP request is logged, like on an LLM gateway. See it in the dashboard under **Usage and cost**, through the `browser_usage` tool, or in the `usage` part of each JSON result.

| Logged for | Fields |
| --- | --- |
| Each model call | Time, task, service, model, purpose, status, tokens in and out, duration, cost |
| Each MCP request | Time, API key name, tool, task, status, duration |
| Each task | Start time, source, goal, status, duration, cost for each API |

Example, the book task in section 5:

| API | Used for | Calls | Cost | Price source |
| --- | --- | --- | --- | --- |
| Groq `gpt-oss-20b` | Plan and next steps | 4 | $0.00098 | Estimated |
| OpenRouter `typesafe/jev-1.14` | Pick the element | 1 | $0.00005 | Reported |
| OpenRouter `qwen/qwen4-35b-a3b` | Write the JSON | 1 | $0.00035 | Reported |
| **Total** | | **6** | **$0.00138** | |

- **Reported** costs come from the service itself (OpenRouter). **Estimated** costs use the list prices in `jev_ultrafast/usage.py`, because Groq does not send a price. They ignore discounts and free tiers. Update prices with `JEV_PRICES` in `.env`.
- A model without a known price, such as one on your own gateway, shows **No price**. Its calls are counted separately and never treated as free.
- Prompts, replies, page text, page addresses and keys are not logged. The goal of each task is.
- The log is `usage.db` in `JEV_DATA_DIR` (default `~/.local/share/jev-ultrafast`). Entries are deleted after 90 days.
- Use each provider's own bill as the final figure.

## 7. Choose the models

| Job | Setting | Recommended |
| --- | --- | --- |
| Brain: next step and typed text | `BRAIN_MODEL` | `groq/openai/gpt-oss-20b` |
| Element picker | `JEV_MODEL` | `typesafe/jev-1.14` |
| Result writer | `RESULT_MODEL` | `qwen/qwen4-35b-a3b` |

| Model name | Service | Key |
| --- | --- | --- |
| `groq/<model>` | Groq | `GROQ_API_KEY` |
| `xai/<model>` (not tested) | xAI | `XAI_API_KEY` |
| any other name | OpenRouter | `JEV_API_KEY` |

- For the lowest cost, set `BRAIN_MODEL=qwen/qwen4-35b-a3b` as well. It was slower in our test (section 13).
- `RESULT_MODEL` may be empty; then the brain writes the result. In a small test, `qwen/qwen4-35b-a3b` listed the five cheapest stays correctly in 10 of 10 repeats, against 3 of 10 for `gpt-oss-20b`.
- Restart `jev` after you change a model.

**Your own gateway.** Leave `BRAIN_MODEL` empty and fill in `LLM_BASE_URL`, `LLM_API_KEY`, `CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET` and `LLM_MODEL`. The gateway must be OpenAI-compatible and sit behind Cloudflare Access. If `JEV_API_KEY` is also empty, one model does everything through the gateway's `POST /v1/decide`, and nothing goes to another company.

**What each service receives:**

| Service | Data |
| --- | --- |
| Brain and result writer | Page text, page addresses, element names, your goal, recent steps |
| Jev | Element names and values, your goal, recent steps. No page text or addresses. |

This includes pages you are signed in to. Password fields are never read. OpenRouter requests for the brain and the result allow only providers that do not collect prompts.

## 8. Safety limits, and when to pause

What the agent will and will not do:

- It stays on the start site. Other hosts are refused unless you list them in **Also allow these sites**. A redirect to another host stops the task.
- It accepts only http and https addresses. It refuses start addresses that contain a user name or password, or characters that browsers read differently.
- With `JEV_BLOCK_PRIVATE_NETWORK=1` (always on in the cloud setup), it refuses pages on private network addresses, such as a cloud provider's metadata service.
- It cannot act on its own dashboard, on any loopback address using the server's port, or on the public address of the server. The only exception is the practice page.
- It stops at the step limit (default 60, max 200). It also stops when the same step keeps leading to the same page, when three actions in a row change nothing, and when it only waits or scrolls for six steps in a row.
- On your own computer it uses your real Chrome profile, so it can see and use any site you are logged in to.
- `done` is always the model's opinion. With Jev, it counts only if the brain also marked every part of its checklist as finished. Without Jev, a second model call checks the visible page. Check the outcome yourself.
- Nothing in these limits makes an action safe. The agent can still click the wrong thing.

**Strongly advised: use "Pause before each step" for anything that posts, buys, sends, deletes or changes account settings.** Two reasons from our supervised tests:

- In one run, the model chose "Anyone" when the goal said "Connections only".
- On a page with two posts by the same person, the menu buttons had identical names. The model cannot tell them apart. Pausing lets you see which post it is about to act on.

Before you automate a site, read its terms of service. Many sites forbid automated access, and using the agent there may break those terms or get your account restricted.

## 9. Push to GitHub

Create an empty repository on GitHub. Choose **Private** unless you want to share it.

```bash
git status --short                  # check the list: .env, results/ and *.db must not be in it
git add -A
git diff --cached --name-only       # the exact files that will be uploaded
git commit -m "Browser agent with JSON results over MCP"
git remote add origin https://github.com/TheCoder30ec4/browser-agent.git
git push -u origin main
```

Git ignores `.env`, `results/` and the databases, so your keys and results stay on your computer. If a key was ever committed, replace it at the provider; deleting the file later does not remove it from the history.

## 10. Move to a second computer

1. Clone your repository there and follow [section 2](#2-set-up-on-a-computer).
2. Copy `.env` through a password manager or another encrypted route, not by chat or email.
3. Tick the remote debugging box in that computer's Chrome, and sign in to the sites you need.
4. Create new MCP keys in its dashboard.

Logins, API keys, results and the usage log do not move with the repository. The computer must stay on, with Chrome open.

This setup listens only on that computer (`127.0.0.1`). Do not change `JEV_HOST` to open it to your network, because it controls your signed-in Chrome. To use the agent from other machines, use section 11.

## 11. Deploy to a cloud server

This runs three containers: Chromium, the agent, and [Caddy](https://caddyserver.com), which gets the HTTPS certificate. To let a coding agent do the work, use [DEPLOY_PROMPT.md](DEPLOY_PROMPT.md).

**You need:**

- A Linux server with 2 CPUs, 4 GB memory and about 10 GB of free disk, with [Docker Engine and the Compose plugin](https://docs.docker.com/engine/install/). ARM and x86 both work.
- A domain name with an A record that points to the server.
- Ports 80 and 443 open to the internet, and port 22 (SSH) open only to you.

Normal virtual servers work: AWS EC2, Google Compute Engine, Azure, DigitalOcean, Hetzner. Services that run a single container without Compose do not.

**1. Get the code and create `.env`** on the server:

```bash
git clone https://github.com/TheCoder30ec4/browser-agent.git browser-agent
cd browser-agent
cp .env.example .env
chmod 600 .env
nano .env
```

Set these lines:

```bash
JEV_API_KEY=your OpenRouter key
GROQ_API_KEY=your Groq key
BRAIN_MODEL=groq/openai/gpt-oss-20b
RESULT_MODEL=qwen/qwen4-35b-a3b
JEV_DOMAIN=browser.example.com
DASHBOARD_ALLOW=203.0.113.7/32
```

`DASHBOARD_ALLOW` is your own public IP address followed by `/32`. Only that address can open the dashboard. `/mcp` is open to anyone with a valid key. If your address changes, edit the line and run `docker compose up -d`.

**2. Start it:**

```bash
docker compose up -d --build
docker compose ps        # all three must be running; browser and agent must be healthy
```

**3. Sign in.** Print the sign-in link and open it within 10 minutes:

```bash
docker compose restart agent && sleep 5 && docker compose logs agent --tail 2
```

**4. Create a key and connect.** Create an API key in the dashboard, then run on your own computer:

```bash
claude mcp add --transport http browser-agent https://browser.example.com/mcp --header "Authorization: Bearer jev_your_key_here"
```

**5. Test it** with `uv run python scripts/mcp_check.py https://browser.example.com/mcp`.

**Everyday commands:**

| Job | Command |
| --- | --- |
| See problems | `docker compose logs --tail 50` |
| Update | `git pull && docker compose up -d --build` |
| Update Chromium and the base images | `docker compose build --pull --no-cache && docker compose up -d` |
| Copy results and the usage log | `docker compose cp agent:/data ./backup` |
| Stop | `docker compose down` |
| Stop and delete all keys, results and logs | `docker compose down -v` |

**Good to know:**

- **No signed-in sites.** The cloud browser starts empty. Use a computer for tasks that need your accounts.
- **Some sites block cloud servers** or show a CAPTCHA. The agent does not get around these; the task ends as `blocked`.
- **Security:** Chromium runs without its own sandbox, so the container is the barrier. It has no keys, no root, no extra rights and no stored data. Update it often. The agent refuses private network addresses, but a web page's own scripts are not covered by that check, so also block the metadata service at your cloud provider (on AWS, require IMDSv2 with a hop limit of 1) and give the server no cloud permissions.
- **Set spending limits** at OpenRouter and Groq. Anyone with an MCP key spends your money. Revoke keys you no longer use.
- The container listens on `0.0.0.0` inside its private network only. Compose does not publish that port.

## 12. Troubleshooting

| Problem | What to do |
| --- | --- |
| `The page could not be opened` | Check the address for typing mistakes, and your connection. |
| `The page moved to ..., which this task is not allowed to use` | Add that site to **Also allow these sites** or `allowed_hosts`. |
| The agent cannot reach Chrome | Tick the box at `chrome://inspect/#remote-debugging` and click **Allow**. Then run `uv run browser-harness --doctor`. |
| `Missing environment variable ...` | Fill in that line in `.env`, then restart. |
| `Forbidden host` | Open the exact address that `jev` printed, not `localhost`. |
| `401` from `/mcp` | The key is wrong or revoked. Create a new one. |
| `A task is already running` | Wait for it, or stop it with `browser_task_stop`. |
| The sign-in link does not work | It was used or is older than 10 minutes. Restart `jev`. |
| Cloud: no HTTPS certificate | Check that the domain points to the server and that ports 80 and 443 are open. Then `docker compose logs caddy`. |
| Cloud: `The dashboard is not open to this address` | Your IP address changed, or you connect over IPv6. Update `DASHBOARD_ALLOW`, then `docker compose up -d`. |

## 13. Measured results

### Brain + Jev, 2026-12-14

Six read-only tasks: two practice pages, three on Wikipedia and a practice bookshop, one on a quotes page. Checked from the final page or the JSON facts. One Mac, small sample.

| Brain | Passed | Median time per task | Tokens per task | Cost per task, with Jev |
| --- | --- | --- | --- | --- |
| `groq/openai/gpt-oss-20b`, answer by `qwen/qwen4-35b-a3b` | 24 of 24 | 7 s | 15,000 in, 750 out | $0.0020 |
| `qwen/qwen4-35b-a3b` for both (earlier version) | 13 of 14 | 12 s | 14,000 in, 460 out | $0.0011 |

- The run just before this one passed 18 of 24. Five misses were on Wikipedia's search page, which has two search boxes: the agent typed in one and pressed the other's button. After typing, it is now offered only the button of the form it typed in. These tasks were used to find and fix that, so expect a lower rate on new sites.
- Airbnb, 5 cheapest stays in Goa, 4 runs: all finished in 10 to 14 s with correct links. One list had a different fifth price. Only the first results page is compared.
- Four more runs with Qwen as the brain were cut off by a lost internet connection and are not counted.
- `gemma4:26b-q3` on the gateway chose 14 of 14 test steps correctly but took about 42 s per step.
- Costs use list prices on that day.

### Cloud setup through MCP, 2026-12-15

The three containers, run on a Mac with a test certificate, not yet on a cloud server. Each task ran three times with `browser_task_run`.

| Task | Result | Time | Cost per task |
| --- | --- | --- | --- |
| 3 cheapest travel books | 3 of 3 | 6 to 10 s | $0.0007 to $0.0014 |
| Alan Turing facts, Wikipedia | 3 of 3 | 11 to 17 s | $0.0022 to $0.0026 |
| 5 cheapest stays in Goa, from the Airbnb home page | 1 of 3 | 6 to 25 s | $0.0005 to $0.0030 |

- Airbnb: one run listed the stays but ended as `blocked`, and one stopped on the home page. Starting on a search results page, instead of the home page, saves the agent several steps.
- Before this run, two of three first tries failed because a picture of the page took too long. That picture is now optional.

### Live picture, 2026-12-16

The Alan Turing task over MCP, with a screenshot taken about every half second and without any. This checks that watching does not disturb the agent.

| Where | With screenshots | Without |
| --- | --- | --- |
| Chrome on a Mac | 11 of 11 | 11 of 11 |
| The three containers, on the same Mac | 4 of 4 | 4 of 4 |

A screenshot took about 0.1 s in Chrome on the Mac. In the containers, `scripts/mcp_check.py` passed 3 of 3.

### One model through /v1/decide

Measured on 2026-12-13 with `qwen3.5:4b`, one Mac and one gateway. Judged from the final page. The sample is small. These are not general reliability numbers.

- Travel practice page: 3 of 3 passed, 18 to 40 s.
- Reading room practice page: 3 of 3 passed, 11 to 29 s.
- Wikipedia article: 3 of 3 passed, 42 to 78 s.
- Local post-then-delete page: 3 of 3 passed, 27 to 46 s.
- `kev-0.8b` got 1 of 8 in a small made-up decision test. `qwen3.5:4b` got 7 of 8 in the same test. Use `qwen3.5:4b`.

Limits:

- The agent sees a fixed budget of page content. Long pages are trimmed, and controls far down the page may be unseen until it scrolls.
- Not supported: shadow DOM, iframes, file uploads, and pressing Enter as a key action.

## 14. Development

Checks (run before you commit):

```bash
uv run ruff check .
uv run pytest
node --check jev_ultrafast/static/app.js
node --check jev_ultrafast/snapshot.js
uv build
```

Tests are offline and do not call the gateway or a browser.

Other scripts, which are not run by `pytest`:

- `uv run python scripts/check_guards.py` checks the browser guards on a local page in real Chrome. It makes no model calls.
- `uv run python scripts/mcp_check.py` runs one small task through MCP and prints the JSON. It needs `jev` running and an MCP key.
- `uv run python scripts/smoke.py` runs a live task against the practice page. It needs `jev` running and makes gateway calls.

Files:

| Path | Job |
| --- | --- |
| `jev_ultrafast/server.py` | HTTP server: sign-in, dashboard API, MCP endpoint, the `jev` command |
| `jev_ultrafast/runner.py` | Owns the single running task, its lock and its worker thread |
| `jev_ultrafast/keys.py` | API keys: stores SHA-256 hashes only |
| `jev_ultrafast/agent.py` | The loop: observe, decide, act, and the safety limits |
| `jev_ultrafast/model.py` | Turns the numbered controls into a request, checks the reply |
| `jev_ultrafast/brain.py` | Brain + Jev mode: checklist, next step, element pick |
| `jev_ultrafast/results.py` | Reads visited pages, writes and stores the JSON result |
| `jev_ultrafast/usage.py` | Request log: tokens, time and cost of every model call and MCP request |
| `jev_ultrafast/llm.py` | Model clients: gateway chat and `/v1/decide`, Jev, retries, `jev check` |
| `jev_ultrafast/browser.py` | Chrome connection through Browser Harness, observe and act |
| `jev_ultrafast/snapshot.js` | Reads visible controls from the page |
| `jev_ultrafast/questions.py` | Prompt for the text helper, and the step limit |
| `jev_ultrafast/static/` | Dashboard files and the practice page |
| `tests/` | Offline tests |
| `scripts/smoke.py` | Live check against the practice page (paid gateway calls) |
| `scripts/check_guards.py` | Browser guard checks, no model calls |
| `scripts/mcp_check.py` | Runs one small task through MCP on a local or cloud server (paid, under a cent) |
| `Dockerfile`, `compose.yaml`, `deploy/` | Cloud setup: Chromium, agent and HTTPS proxy |
| `DEPLOY_PROMPT.md` | Prompt for a coding agent that deploys this to a cloud server |
| `examples/run.py` | Runs the agent on any URL and goal from the command line |

Legacy files from the original TypeSafe demo: `examples/flights.py`, `scripts/measure_flights.py`, `scripts/record_flights.py`, `scripts/render_demo.py`, `scripts/render_fixture.py`. They still refer to TypeSafe, or import `examples/flights.py`, which does. They are not part of the gateway setup. The `docs/` folder holds the original TypeSafe-era measurements and media. Use the numbers in section 13 for this fork.

Keep `.env` and `keys.db` out of git. Do not commit or push unless you have decided to.
