const $ = (id) => document.getElementById(id);
const SESSION_ENDED =
  "Your session ended. Open the sign-in link printed by jev.";
const ACTIVE = ["starting", "ready", "predicted", "running"];
const STATUS_TEXT = {
  idle: "No task running. Fill in the form and start a task.",
  starting: "Opening the page.",
  ready: "Page is ready. Choose the next step, or run automatically.",
  predicted: "Next step is chosen. Run this step to carry it out.",
  running: "Running. The agent is taking steps.",
  done: "The model says it is done. Check the page to confirm.",
  blocked: "Blocked. The task stopped before it could finish.",
  stopped: "Stopped.",
  failed: "The task failed.",
};
const HINTS = {
  blocked: "Check the start address and the allowed sites, then start again.",
  failed: "Check the error above, then start the task again.",
};
const EXAMPLES = {
  travel: {
    url: () => `${location.origin}/fixture.html?scenario=travel`,
    goal: "Use the destination search and filters to find Design stays in Lisbon with Free cancellation, then open Casa Flora.",
  },
  research: {
    url: () => `${location.origin}/fixture.html?scenario=research`,
    goal: 'Open the Reading room article titled "A browser is a choice, not a conversation".',
  },
  wikipedia: {
    url: () => "https://en.wikipedia.org/wiki/Main_Page",
    goal: "Tell me about Alan Turing: when and where he was born, when he died, and what he is known for.",
  },
};

let state = null;
let pending = 0;
let sessionEnded = false;
let pollTimer = null;
let newKey = null;
let confirmingId = null;
let chain = Promise.resolve();

class SessionError extends Error {}

// Every request goes through one queue, so requests never overlap.
function request(method, path, body) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const run = async () => {
    let response;
    try {
      response = await fetch(path, options);
    } catch {
      throw new Error("Cannot reach the server. Check that jev is still running.");
    }
    if (response.status === 401) throw new SessionError(SESSION_ENDED);
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (!response.ok) {
      throw new Error(data?.error || `Request failed (HTTP ${response.status}).`);
    }
    return data;
  };
  const result = chain.then(run);
  chain = result.catch(() => {});
  return result;
}

function showError(id, message) {
  const el = $(id);
  el.textContent = message;
  el.hidden = !message;
}

function handleFailure(error, errorId = "error") {
  if (error instanceof SessionError) {
    sessionEnded = true;
    clearTimeout(pollTimer);
    showError("error", SESSION_ENDED);
    controls();
    return;
  }
  showError(errorId, error.message);
}

function applyState(next) {
  state = next;
  render();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (sessionEnded) return;
  const active = ACTIVE.includes(state?.status);
  pollTimer = setTimeout(poll, active ? 1000 : 2000);
}

async function poll() {
  pollTimer = null;
  try {
    applyState(await request("GET", "/api/state"));
  } catch (error) {
    handleFailure(error);
  }
  schedulePoll();
  if (!watching) watch();
}

// Live picture: its own requests, so a slow one never holds up the buttons.
let frame = null;
let watching = false;

const isLive = () =>
  !sessionEnded && !document.hidden && $("live").checked && ACTIVE.includes(state?.status);
// The live picture of the task on screen, if there is one.
const liveFrame = () => (isLive() && frame?.live && frame.task_id === state.task_id ? frame : null);

async function watch() {
  watching = true;
  while (isLive()) {
    try {
      const response = await fetch("/api/screen", { credentials: "same-origin" });
      frame = response.ok ? await response.json() : null;
    } catch {
      frame = null; // the state poll reports a lost server
    }
    renderPage();
    await new Promise((done) => setTimeout(done, 500));
  }
  watching = false;
  frame = null;
  renderPage();
}

$("live").addEventListener("change", () => {
  if (!watching) watch();
});
document.addEventListener("visibilitychange", () => {
  if (!watching) watch();
});

// Button actions: run one request, then render the state it returns.
async function act(method, path, body, errorId = "error") {
  if (sessionEnded) return;
  pending += 1;
  controls();
  showError(errorId, "");
  try {
    applyState(await request(method, path, body));
  } catch (error) {
    handleFailure(error, errorId);
  } finally {
    pending -= 1;
    controls();
    schedulePoll();
  }
}

function controls() {
  const status = state?.status ?? "idle";
  const active = ACTIVE.includes(status);
  const live = !sessionEnded && pending === 0;
  $("start").disabled = !live || active;
  $("predict").disabled = !live || status !== "ready";
  $("act").disabled = !live || status !== "predicted" || !state?.page?.fingerprint;
  $("auto").disabled = !live || !["ready", "predicted"].includes(status);
  $("pause").disabled = !live || status !== "running";
  $("stop").disabled = !live || !active;
  $("create-key").disabled = !live;
  $("logout").disabled = pending > 0;
}

function text(tag, content, className) {
  const el = document.createElement(tag);
  el.textContent = content;
  if (className) el.className = className;
  return el;
}

// Drop a leading Python exception class, such as "ValueError: ".
function cleanError(message) {
  return String(message).replace(/^[A-Za-z_][\w.]*(Error|Exception|Refused|Warning): /, "");
}

// Say what the step did, in plain words.
function describeStep(h) {
  const name = h.action || "";
  switch (h.operation) {
    case "CLICK":
      return `Clicked ${name}`;
    case "TYPE_TEXT":
      return `Typed "${h.text}" in ${name}`;
    case "SELECT":
      return h.text ? `Chose "${h.text}" in ${name}` : `Chose ${name}`;
    case "SCROLL_DOWN":
      return "Scrolled down";
    case "SCROLL_UP":
      return "Scrolled up";
    case "WAIT":
      return "Waited";
    case "DONE":
      return "Marked the goal as done";
    case "BLOCKED":
      return "Stopped: blocked";
    default:
      return name || h.operation || "Step";
  }
}

function renderStatus() {
  const status = state?.status ?? "idle";
  $("status").textContent = STATUS_TEXT[status] || `Status: ${status}.`;
  const from = state?.source === "mcp" ? `MCP${state.client ? `, key "${state.client}"` : ""}` : "this dashboard";
  $("run-task").textContent = state?.task_id ? `Started from ${from}. Goal: ${state.goal}` : "";
  $("run-task").hidden = !state?.task_id;
  const lines = [];
  if (state?.error) lines.push(`Error: ${cleanError(state.error)}`);
  if (state?.reason) lines.push(`Reason: ${cleanError(state.reason)}`);
  if (HINTS[status]) lines.push(HINTS[status]);
  $("detail").replaceChildren(...lines.map((line) => text("span", line, "line")));
  $("detail").hidden = lines.length === 0;
  $("omitted-note").hidden = !(state?.decision?.omitted > 0);
}

function renderDecision() {
  const d = state?.decision;
  const box = $("decision");
  if (!d) {
    box.textContent = "No step chosen yet.";
    return;
  }
  const rows = [];
  if (d.choice === "DONE" || d.operation === "DONE") {
    rows.push(text("p", "The model says it is done. Check the page to confirm.", "strong"));
  } else {
    const target = d.target ? ` on ${d.target}` : "";
    rows.push(text("p", `${d.operation}${target}`, "strong"));
  }
  if (d.text) rows.push(text("p", `Text: ${d.text}`));
  for (const item of d.request?.step?.checklist || []) {
    rows.push(text("p", `${item.done ? "Done" : "To do"}: ${item.part}`, "muted"));
  }
  const sure = d.request?.jev?.confidence;
  if (typeof sure === "number") rows.push(text("p", `Jev's confidence in this element: ${Math.round(sure * 100)}%`, "muted"));
  if (d.reason) rows.push(text("p", `Reason: ${d.reason}`));
  if (d.latency_ms != null) rows.push(text("p", `Decision time: ${d.latency_ms} ms`, "muted"));
  box.replaceChildren(...rows);
}

function renderPage() {
  const page = state?.page;
  const live = page && liveFrame();
  $("url-bar").textContent = live?.url || page?.url || "No page open";
  $("page-title").textContent = live?.title || page?.title || "";
  $("live-badge").hidden = !live;
  $("live-badge").textContent = live ? `Live ${new Date(live.taken_at).toLocaleTimeString()}` : "";
  $("empty").hidden = !!page;
  const img = $("screenshot");
  const viewport = $("viewport");
  const targets = $("targets");
  if (!page) {
    img.hidden = true;
    img.removeAttribute("src");
    targets.replaceChildren();
    return;
  }
  const picture = live?.image || page.screenshot;
  img.hidden = !picture;
  if (picture) img.src = `data:image/jpeg;base64,${picture}`;
  viewport.style.aspectRatio = `${page.w} / ${page.h}`;

  // One box per element: group actions by node, number in order of first appearance.
  const chosenNumber = state.decision?.target?.split(":")[0];
  const groups = new Map();
  for (const a of page.actions || []) {
    if (!a.node || !a.rect) continue;
    const rects = groups.get(a.node) || [];
    rects.push(a.rect);
    groups.set(a.node, rects);
  }
  const boxes = [...groups.values()].map((rects, i) => {
    const x = Math.min(...rects.map((r) => r.x));
    const y = Math.min(...rects.map((r) => r.y));
    const right = Math.max(...rects.map((r) => r.x + r.w));
    const bottom = Math.max(...rects.map((r) => r.y + r.h));
    const number = String(i + 1);
    const box = document.createElement("div");
    box.className = "target";
    if (number === chosenNumber) box.classList.add("selected");
    box.style.left = `${(100 * x) / page.w}%`;
    box.style.top = `${(100 * y) / page.h}%`;
    box.style.width = `${(100 * (right - x)) / page.w}%`;
    box.style.height = `${(100 * (bottom - y)) / page.h}%`;
    const tag = text("span", number, "tag");
    if (y < 18) tag.classList.add("inside");
    box.append(tag);
    box.setAttribute("aria-hidden", "true");
    return box;
  });
  targets.replaceChildren(...boxes);
  // The boxes belong to the page the agent last read, so they go when the live page has moved on.
  targets.hidden = !$("overlays").checked || Boolean(live && live.url !== page.url);
}

function valueText(e) {
  if (e.checked !== undefined && e.checked !== null) {
    return e.checked === true || e.checked === "true" ? "checked" : "not checked";
  }
  return e.value ? `value: ${e.value}` : null;
}

function renderElements() {
  const elements = state?.elements || [];
  const target = state?.decision?.target?.split(":")[0];
  $("element-count").textContent = elements.length ? `(${elements.length})` : "";
  const items = elements.map((e) => {
    const li = document.createElement("li");
    if (target && e.index === target) li.className = "selected";
    li.append(text("span", `[${e.index}]`, "index"));
    const body = document.createElement("span");
    body.append(text("span", e.label || "(no label)"));
    const detail = [e.role, e.operations?.join(" / "), valueText(e)]
      .filter(Boolean)
      .join(" · ");
    body.append(text("small", detail));
    li.append(body);
    return li;
  });
  if (!items.length) {
    items.push(text("li", state?.page ? "No elements on this page." : "Elements appear when a page is open.", "muted"));
  }
  $("elements").replaceChildren(...items);
}

function renderHistory() {
  const history = state?.history || [];
  const count = history.length;
  $("step-count").textContent = count ? `${count} ${count === 1 ? "step" : "steps"}` : "";
  if (!history.length) {
    $("history").replaceChildren(text("li", "Each step appears here after it runs.", "muted"));
    return;
  }
  $("history").replaceChildren(
    ...history.map((h) => {
      const li = document.createElement("li");
      li.append(text("strong", describeStep(h)));
      const seconds = ((h.latency_ms ?? 0) / 1000).toFixed(1);
      const effect = h.page_changed ? "Page changed" : "No change seen";
      li.append(text("small", `Step ${h.step} · ${seconds} s · ${effect}`));
      return li;
    }),
  );
}

function renderModel() {
  $("model").textContent = state?.model || "not loaded";
  renderCommand();
}

function renderCommand() {
  const url = state?.mcp_url;
  const note = $("connect-note");
  const command = $("command");
  if (!url) {
    command.textContent = "";
    note.textContent = "The MCP address is not available yet. Reload the page.";
    note.hidden = false;
    return;
  }
  note.hidden = true;
  const key = newKey ? newKey : "YOUR_KEY";
  command.textContent = `claude mcp add --transport http browser-agent ${url} --header "Authorization: Bearer ${key}"`;
}

function render() {
  if (!state) return;
  renderStatus();
  renderDecision();
  renderPage();
  renderElements();
  renderHistory();
  renderResult();
  renderModel();
  controls();
}

// The task's answer. Page data goes in as text; only http(s) addresses become links.
let shown = null;
let shownTask = null;

function linked(json) {
  return json.split(/(https?:\/\/[^\s"<>\\]+)/).map((part, i) => {
    if (i % 2 === 0) return document.createTextNode(part);
    const a = text("a", part);
    a.href = part;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  });
}

function showResult(result, note) {
  shown = result;
  $("result").hidden = false;
  $("result-title").textContent = result.title || "Result";
  $("result-summary").textContent = result.summary || "";
  $("result-json").replaceChildren(...linked(JSON.stringify(result, null, 2)));
  $("result-note").textContent = note;
  $("result-copied").textContent = "";
}

function renderResult() {
  if (state.writing) {
    $("result-note").textContent = "Writing the result.";
    return;
  }
  if (!state.task_id || state.task_id === shownTask || ACTIVE.includes(state.status)) return;
  shownTask = state.task_id;
  if (state.result) {
    const saved = state.result_file ? `Saved as ${state.result_file}.` : "Not saved.";
    showResult(state.result, `${saved} A model wrote this from the pages it visited. Check important facts.`);
  } else {
    shown = null;
    $("result").hidden = true;
    $("result-note").textContent = "This task has no result.";
  }
  showError("result-error", state.result_error ? `Result problem: ${cleanError(state.result_error)}` : "");
  loadResults();
  loadUsage();
}

async function loadResults() {
  try {
    const saved = (await request("GET", "/api/results")).results || [];
    $("saved-empty").hidden = saved.length !== 0;
    $("saved").replaceChildren(
      ...saved.map((item) => {
        const li = document.createElement("li");
        const open = text("button", item.title || item.file);
        open.type = "button";
        open.addEventListener("click", () => openResult(item.file));
        const ended = item.status === "done" ? "" : " · stopped early";
        li.append(open, text("small", `${formatTime(item.created_at)}${ended}`));
        return li;
      }),
    );
  } catch (error) {
    handleFailure(error, "result-error");
  }
}

async function openResult(file) {
  try {
    showError("result-error", "");
    showResult(await request("GET", `/api/results/${encodeURIComponent(file)}`), `Saved as ${file}.`);
    $("results-heading").scrollIntoView({ block: "start" });
  } catch (error) {
    handleFailure(error, "result-error");
  }
}

$("copy-result").addEventListener("click", () => {
  if (shown) copyText(JSON.stringify(shown, null, 2), "result-copied");
});
$("download-result").addEventListener("click", () => {
  if (!shown) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(shown, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `${(shown.title || "result").toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 60) || "result"}.json`;
  a.click();
  URL.revokeObjectURL(url);
});

// Task form
const URL_ERROR = "Enter a full address that starts with http:// or https://.";
const GOAL_ERROR = "Enter a goal of 1 to 2000 characters. Say what finished looks like.";
const STEPS_ERROR = "Step limit must be a whole number from 1 to 200.";

function fieldError(id, message) {
  $(id).setAttribute("aria-invalid", message ? "true" : "false");
  return message;
}

function readTaskForm() {
  const problems = [];
  let url = $("url").value.trim();
  try {
    const parsed = new URL(url);
    if (!["http:", "https:"].includes(parsed.protocol)) problems.push([URL_ERROR, "url"]);
  } catch {
    problems.push([URL_ERROR, "url"]);
  }
  const goal = $("goal").value.trim();
  if (goal.length < 1 || goal.length > 2000) problems.push([GOAL_ERROR, "goal"]);
  const steps = Number($("steps").value);
  if (!Number.isInteger(steps) || steps < 1 || steps > 200) problems.push([STEPS_ERROR, "steps"]);
  const hosts = $("hosts")
    .value.split(",")
    .map((h) => h.trim())
    .filter(Boolean);

  for (const id of ["url", "goal", "steps"]) {
    fieldError(id, problems.find(([, field]) => field === id)?.[0] ?? "");
  }
  if (problems.length) {
    const [message, field] = problems[0];
    showError("task-error", message);
    $(field).focus();
    return null;
  }
  showError("task-error", "");
  const body = { url, goal, max_steps: steps, auto: !$("pause-each").checked };
  if (hosts.length) body.allowed_hosts = hosts;
  return body;
}

$("task-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const body = readTaskForm();
  if (body) act("POST", "/api/task/start", body, "task-error");
});

$("example").addEventListener("change", () => {
  const example = EXAMPLES[$("example").value];
  if (!example) return;
  $("url").value = example.url();
  $("goal").value = example.goal;
  for (const id of ["url", "goal"]) fieldError(id, "");
  showError("task-error", "");
});

$("predict").addEventListener("click", () => act("POST", "/api/task/predict", {}));
$("act").addEventListener("click", () =>
  act("POST", "/api/task/act", { fingerprint: state.page.fingerprint }),
);
$("auto").addEventListener("click", () => act("POST", "/api/task/auto", {}));
$("pause").addEventListener("click", () => act("POST", "/api/task/pause", {}));
$("stop").addEventListener("click", () => act("POST", "/api/task/stop", {}));
$("overlays").addEventListener("change", renderPage);

// API keys
function formatTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

function keyCell(label, content) {
  const td = text("td", content);
  td.dataset.label = label;
  return td;
}

function renderKeys(keys) {
  const rows = keys.map((key) => {
    const tr = document.createElement("tr");
    tr.append(
      keyCell("Name", key.name),
      keyCell("Prefix", key.prefix),
      keyCell("Created", formatTime(key.created_at)),
      keyCell("Last used", key.last_used_at ? formatTime(key.last_used_at) : "Never"),
      keyCell("Status", key.revoked_at ? "Revoked" : "Active"),
    );
    const actionCell = document.createElement("td");
    actionCell.dataset.label = "Action";
    if (!key.revoked_at) {
      if (confirmingId === key.id) {
        actionCell.append(
          text("span", `Revoke "${key.name}"? Tools using it will stop working.`, "confirm-text"),
        );
        const yes = text("button", "Yes, revoke");
        yes.type = "button";
        yes.addEventListener("click", () => revokeKey(key.id));
        const no = text("button", "Cancel");
        no.type = "button";
        no.addEventListener("click", () => {
          confirmingId = null;
          renderKeys(keys);
          $("key-rows").querySelector(`[data-revoke="${key.id}"]`)?.focus();
        });
        actionCell.append(yes, no);
        requestAnimationFrame(() => yes.focus());
      } else {
        const revoke = text("button", "Revoke");
        revoke.type = "button";
        revoke.dataset.revoke = key.id;
        revoke.setAttribute("aria-label", `Revoke key ${key.name}`);
        revoke.addEventListener("click", () => {
          confirmingId = key.id;
          renderKeys(keys);
        });
        actionCell.append(revoke);
      }
    }
    tr.append(actionCell);
    return tr;
  });
  $("key-rows").replaceChildren(...rows);
  $("keys").hidden = keys.length === 0;
  $("keys-empty").hidden = keys.length !== 0;
}

async function loadKeys() {
  try {
    const data = await request("GET", "/api/keys");
    renderKeys(data.keys || []);
  } catch (error) {
    handleFailure(error, "key-error");
  }
}

// Usage and cost
const usd = (value) => (value === null || value === undefined ? "Unknown" : `$${value.toFixed(value < 0.1 ? 5 : 2)}`);
const whole = (value) => (value === null || value === undefined ? "Unknown" : value.toLocaleString());
const seconds = (ms) => `${((ms || 0) / 1000).toFixed(1)} s`;
// A sum that leaves out calls without a price must say so.
const sum = (row) => {
  if (row.calls_without_price === 0) return usd(row.cost_usd);
  return row.cost_usd ? `${usd(row.cost_usd)} + unpriced calls` : "No price";
};

function usageRows(id, rows, columns) {
  $(id).replaceChildren(
    ...rows.map((row) => {
      const tr = document.createElement("tr");
      tr.append(...columns.map(([label, value]) => keyCell(label, value(row))));
      return tr;
    }),
  );
}

function perApi(apis) {
  const totals = new Map();
  for (const a of apis) {
    const t = totals.get(a.model) || { model: a.model, cost_usd: 0, calls_without_price: 0 };
    t.cost_usd += a.cost_usd;
    t.calls_without_price += a.calls_without_price;
    totals.set(a.model, t);
  }
  return [...totals.values()].map((t) => `${t.model}: ${sum(t)}`).join("\n") || "No calls";
}

async function loadUsage() {
  try {
    const data = await request("GET", `/api/usage?days=${$("usage-days").value}`);
    const t = data.total;
    showError("usage-error", "");
    $("usage-total").textContent = t.calls
      ? `${whole(t.tasks)} tasks, ${whole(t.calls)} model calls, ${whole(t.input_tokens)} tokens in, ${whole(t.output_tokens)} out. Total: ${sum(t)}.`
      : "No model calls in this period.";
    $("usage-tables").hidden = !t.calls && !data.tasks.length;
    usageRows("usage-apis", data.apis, [
      ["API", (a) => `${a.service}: ${a.model}`],
      ["Calls", (a) => whole(a.calls) + (a.failed ? ` (${whole(a.failed)} failed)` : "")],
      ["Tokens in", (a) => whole(a.input_tokens)],
      ["Tokens out", (a) => whole(a.output_tokens)],
      ["Average time", (a) => seconds(a.average_ms)],
      ["Per task", (a) => (a.calls_without_price ? "No price" : usd(a.cost_per_task_usd))],
      ["Total", (a) => sum(a) + (a.cost_source === "estimated" ? " (estimated)" : "")],
    ]);
    usageRows("usage-tasks", data.tasks, [
      ["Started", (k) => formatTime(k.at)],
      ["Task", (k) => (k.goal.length > 90 ? `${k.goal.slice(0, 90)}…` : k.goal)],
      ["From", (k) => (k.source === "mcp" ? "MCP" : "Dashboard")],
      ["Status", (k) => k.status],
      ["Each API", (k) => perApi(k.usage.apis)],
      ["Total", (k) => sum(k.usage)],
    ]);
    usageRows("usage-calls", data.calls, [
      ["Time", (c) => formatTime(c.at)],
      ["API", (c) => `${c.service}: ${c.model}`],
      ["For", (c) => c.purpose],
      ["Status", (c) => c.status],
      ["Tokens", (c) => `${whole(c.input_tokens)} in, ${whole(c.output_tokens)} out`],
      ["Took", (c) => seconds(c.ms)],
      ["Cost", (c) => usd(c.cost_usd)],
    ]);
    usageRows("usage-requests", data.requests, [
      ["Time", (r) => formatTime(r.at)],
      ["Key", (r) => r.key_name || r.key_id || ""],
      ["Tool", (r) => r.tool],
      ["Task", (r) => r.task_id || "None"],
      ["Status", (r) => r.status],
      ["Took", (r) => seconds(r.ms)],
    ]);
  } catch (error) {
    handleFailure(error, "usage-error");
  }
}

$("usage-days").addEventListener("change", loadUsage);

async function revokeKey(id) {
  pending += 1;
  controls();
  try {
    await request("POST", "/api/keys/revoke", { id });
    confirmingId = null;
    showError("key-error", "");
    $("key-note").textContent = "Key revoked.";
    await loadKeys();
  } catch (error) {
    handleFailure(error, "key-error");
  } finally {
    pending -= 1;
    controls();
  }
}

function showNewKey(key) {
  newKey = key;
  $("new-key-value").textContent = key;
  $("new-key").hidden = false;
  $("copy-key").focus();
  renderCommand();
}

function clearNewKey() {
  newKey = null;
  $("new-key-value").textContent = "";
  $("new-key").hidden = true;
  renderCommand();
}

async function copyText(value, noteId) {
  try {
    await navigator.clipboard.writeText(value);
    $(noteId).textContent = "Copied.";
  } catch {
    $(noteId).textContent = "Copy failed. Select the text and copy it by hand.";
  }
}

$("key-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("key-name").value.trim();
  if (name.length < 1 || name.length > 60) {
    fieldError("key-name", "Enter a name of 1 to 60 characters.");
    showError("key-error", "Enter a name of 1 to 60 characters.");
    $("key-name").focus();
    return;
  }
  fieldError("key-name", "");
  showError("key-error", "");
  pending += 1;
  controls();
  try {
    const created = await request("POST", "/api/keys", { name });
    $("key-name").value = "";
    $("key-note").textContent = `Key "${created.name}" created.`;
    showNewKey(created.key);
    await loadKeys();
  } catch (error) {
    handleFailure(error, "key-error");
  } finally {
    pending -= 1;
    controls();
  }
});

$("copy-key").addEventListener("click", () => {
  if (newKey) copyText(newKey, "key-note");
});
$("dismiss-key").addEventListener("click", () => {
  clearNewKey();
  $("key-note").textContent = "";
});
$("copy-command").addEventListener("click", () => {
  const command = $("command").textContent;
  if (command) copyText(command, "command-note");
});

// Sign out
$("logout").addEventListener("click", async () => {
  try {
    await request("POST", "/api/logout", {});
  } catch {
    // Reload anyway: the cookie is either gone or the session already ended.
  }
  location.reload();
});

// Start
poll();
loadKeys();
loadResults();
loadUsage();
