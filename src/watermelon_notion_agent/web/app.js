const stateUrl = "/api/state";
const runStreamUrl = "/api/run/stream";
const bootstrapUrl = "/api/bootstrap";

const DEMOS = [
  { label: "Create task", text: "Create a high-priority bug task for login timeout affecting mobile users." },
  {
    label: "Triage report",
    text: "Find all open tasks without an owner, group them by priority and area, and create a weekly triage report.",
  },
  {
    label: "Bulk update",
    text: "For stale low-priority tasks older than 14 days, add an agent note explaining why they are stale and move them to Backlog Review.",
  },
];

let lastState = null;
let capView = "all";
let messages = [];
let streaming = false;
let selected = null; // { runId, report, markdown } when viewing a past run
let inspectorOpen = true;

/* ---------- top bar ---------- */
function renderConfig(configured) {
  const notionOk = configured.notion;
  const model = configured.llmModel
    ? `${esc(configured.llmProvider)} / ${esc(configured.llmModel)}`
    : esc(configured.llmProvider);
  el("configChips").innerHTML = [
    `<span class="chip"><span class="dot ${notionOk ? "live" : "bad"}"></span>Notion <b>${notionOk ? "connected" : "not set"}</b></span>`,
    `<span class="chip">Token <b>${configured.notionToken ? "set" : "missing"}</b></span>`,
    `<span class="chip">Parent <b>${configured.parentPage ? "set" : "missing"}</b></span>`,
    `<span class="chip">Synthesis <b>${model}</b></span>`,
    `<span class="chip">API <b class="mono">${esc(configured.notionVersion)}</b></span>`,
  ].join("");
}

function renderDemoChips() {
  el("demoChips").innerHTML = DEMOS.map(
    (d, i) => `<span class="chip click" data-demo="${i}">${esc(d.label)}</span>`,
  ).join("");
  el("demoChips")
    .querySelectorAll("[data-demo]")
    .forEach((node) => {
      node.addEventListener("click", () => {
        el("instruction").value = DEMOS[Number(node.dataset.demo)].text;
        el("instruction").focus();
      });
    });
}

/* ---------- assignment evidence ---------- */
function renderAssignmentEvidence(items) {
  const rows = items || [];
  const met = rows.filter((row) => row.met).length;
  el("evidenceMeta").textContent = rows.length ? `${met}/${rows.length} met` : "";
  if (!rows.length) {
    el("assignmentEvidence").innerHTML = emptyBlock("No evidence computed yet.");
    return;
  }
  el("assignmentEvidence").innerHTML = rows
    .map((row) => {
      const ok = Boolean(row.met);
      return `
        <div class="evidence-item ${ok ? "ok" : "wait"}">
          <div class="evidence-top">
            <span class="dot ${ok ? "good" : "bad"}"></span>
            <span class="evidence-title">${esc(row.criterion)}</span>
          </div>
          <p>${esc(row.evidence)}</p>
        </div>`;
    })
    .join("");
}

/* ---------- learning signal ---------- */
function barColumns(values) {
  const max = Math.max(1, ...values);
  return values
    .map((v, i) => {
      const h = Math.max(4, Math.round((v / max) * 100));
      const last = i === values.length - 1 ? " last" : "";
      return `<div class="bar${last}"><span class="bar-cap">${esc(v)}</span><span class="bar-fill" style="height:${h}%;animation-delay:${i * 55}ms"></span></div>`;
    })
    .join("");
}

function metricRow(label, unit, values) {
  const first = values[0];
  const last = values[values.length - 1];
  let delta;
  if (values.length >= 2 && last < first) delta = `<span class="delta good">-${first - last} ${unit}</span>`;
  else delta = `<span class="delta">${last} ${unit}</span>`;
  return `
    <div class="metric-row">
      <div class="metric-row-top"><span class="metric-name">${esc(label)}</span>${delta}</div>
      <div class="bars">${barColumns(values)}</div>
    </div>`;
}

function renderLearning(metrics) {
  const classes = Object.entries(metrics || {}).filter(([, rows]) => rows && rows.length);
  el("learningMeta").textContent = classes.length ? `${classes.length} task class(es)` : "";
  if (!classes.length) {
    el("learning").innerHTML = emptyBlock(
      "Run the same instruction twice to see API calls and synthesis cost drop on reuse.",
    );
    return;
  }
  el("learning").innerHTML = classes
    .map(([name, rows]) => {
      const apiVals = rows.map((r) => r.api_calls || 0);
      const synthVals = rows.map((r) => r.synthesis_attempts || 0);
      return `
        <div class="learn-card">
          <div class="learn-head">
            <span class="learn-name">${esc(humanize(name))}</span>
            <span class="learn-runs">${rows.length} run${rows.length > 1 ? "s" : ""}</span>
          </div>
          ${metricRow("API calls", "calls", apiVals)}
          ${metricRow("Synthesis", "synth", synthVals)}
        </div>`;
    })
    .join("");
}

/* ---------- agent reasoning ---------- */
function renderReasoning(report) {
  el("reasoningMeta").textContent = report && report.run_id ? report.run_id.slice(0, 7) : "";
  el("reasoning").innerHTML = reasoningHtml(report);
}

/* ---------- execution trace ---------- */
function renderTrace(report) {
  el("traceMeta").textContent =
    report && (report.steps || []).length
      ? `${report.goal_type} · ${report.api_calls} calls · ${fmtMs(report.duration_ms)}`
      : "";
  el("trace").innerHTML = traceHtml(report);
}

/* ---------- learned memory ---------- */
function schemaChips(value) {
  const keys = value && typeof value === "object" ? Object.keys(value) : [];
  if (!keys.length) return "";
  return `<div class="recipe">${keys.map((k) => `<span class="op">${esc(k)}</span>`).join("")}</div>`;
}

function renderMemory(constraints) {
  el("memoryCount").textContent = `${constraints.length} learned`;
  if (!constraints.length) {
    el("memory").innerHTML = emptyBlock("Nothing learned yet. The first run discovers the schema.");
    return;
  }
  el("memory").innerHTML = constraints
    .map((c) => {
      let detail = "";
      if (c.key === "engineering_task_schema") {
        detail = schemaChips(c.value);
      } else if (c.scope === "agent.strategy" && c.value && typeof c.value === "object") {
        const v = c.value;
        detail = `<div class="item-stats">
          <span>api calls <b>${esc(v.last_api_calls ?? "-")}</b></span>
          <span>duration <b>${fmtMs(v.last_duration_ms)}</b></span>
          <span>synth <b>${esc(v.last_synthesis_attempts ?? "-")}</b></span>
        </div>`;
      } else {
        detail = `<p class="item-desc">${esc(JSON.stringify(c.value).slice(0, 200))}</p>`;
      }
      return `
        <div class="item">
          <div class="item-head">
            <span class="item-name">${esc(c.scope)}.${esc(c.key)}</span>
            <span class="ago">${esc(timeAgo(c.updated_at))}</span>
          </div>
          ${detail}
        </div>`;
    })
    .join("");
}

/* ---------- capability registry ---------- */
function recipeFlow(ops) {
  if (!ops || ops.length < 2) return "";
  return `<div class="recipe">${ops
    .map((op) => `<span class="op">${esc(op)}</span>`)
    .join('<span class="op-arrow">&rsaquo;</span>')}</div>`;
}

function renderCapabilities() {
  const caps = (lastState?.capabilities || [])
    .filter((c) => {
      if (capView === "synth") return c.synthesized;
      if (capView === "prim") return !c.synthesized;
      return true;
    })
    .sort((a, b) => (b.synthesized ? 1 : 0) - (a.synthesized ? 1 : 0));
  const counts = {
    all: (lastState?.capabilities || []).length,
    synth: (lastState?.capabilities || []).filter((c) => c.synthesized).length,
    prim: (lastState?.capabilities || []).filter((c) => !c.synthesized).length,
  };
  el("capFilter").innerHTML = [
    ["all", "All", counts.all],
    ["synth", "Synthesized", counts.synth],
    ["prim", "Primitive", counts.prim],
  ]
    .map(
      ([k, label, n]) =>
        `<button data-cap="${k}" class="${capView === k ? "active" : ""}">${label} ${n}</button>`,
    )
    .join("");
  el("capFilter")
    .querySelectorAll("[data-cap]")
    .forEach((b) =>
      b.addEventListener("click", () => {
        capView = b.dataset.cap;
        renderCapabilities();
      }),
    );

  if (!caps.length) {
    el("capabilities").innerHTML = emptyBlock("No capabilities in this view.");
    return;
  }
  el("capabilities").innerHTML = caps
    .map((cap) => {
      const total = (cap.success_count || 0) + (cap.failure_count || 0);
      const rate = total ? Math.round((cap.success_count / total) * 100) + "%" : "-";
      const pill = cap.synthesized
        ? `<span class="pill accent">synthesized</span>`
        : `<span class="pill">primitive</span>`;
      const failPill =
        cap.status === "failed" ? ` <span class="pill bad">failed</span>` : "";
      return `
        <div class="item">
          <div class="item-head">
            <span class="item-name">${esc(cap.name)}</span>
            <span>${pill}${failPill}</span>
          </div>
          <p class="item-desc">${esc(cap.description)}</p>
          <div class="item-stats">
            <span>success rate <b>${rate}</b></span>
            <span>runs <b>${esc(cap.success_count)}</b>/<b>${esc(cap.failure_count)}</b></span>
            <span>avg <b>${fmtMs(cap.avg_latency_ms)}</b></span>
            <span>ops <b>${esc((cap.recipe || []).length)}</b></span>
            ${cap.last_used_at ? `<span>used <b>${esc(timeAgo(cap.last_used_at))}</b></span>` : ""}
          </div>
          ${cap.synthesized ? recipeFlow(cap.recipe) : ""}
        </div>`;
    })
    .join("");
}

/* ---------- synthesis attempts ---------- */
function renderAttempts(attempts) {
  el("attemptCount").textContent = `${attempts.length} logged`;
  if (!attempts.length) {
    el("attempts").innerHTML = emptyBlock("No synthesis attempts yet.");
    return;
  }
  el("attempts").innerHTML = attempts
    .map((a) => {
      const ok = a.status === "success";
      return `
        <div class="item">
          <div class="item-head">
            <span class="item-name">${esc(a.capability_name)}</span>
            <span class="pill ${ok ? "good" : "bad"}">try ${esc(a.attempt_number)} · ${ok ? "ok" : "failed"}</span>
          </div>
          <p class="item-desc">${esc(a.reason)}</p>
          ${a.recipe_ops && a.recipe_ops.length ? `<div class="item-stats"><span>ops <b>${esc(a.recipe_ops.length)}</b></span><span>${esc(timeAgo(a.created_at))}</span></div>` : `<div class="item-stats"><span>${esc(timeAgo(a.created_at))}</span></div>`}
        </div>`;
    })
    .join("");
}

/* ---------- raw report ---------- */
function renderRaw(latestReport) {
  const report = latestReport?.json;
  if (!report) {
    el("reportMeta").textContent = "";
    el("rawReport").textContent = "No report yet.";
    return;
  }
  el("reportMeta").textContent = `${report.goal_type} · ${report.run_id?.slice(0, 7) || ""}`;
  el("rawReport").textContent = latestReport.markdown || JSON.stringify(report, null, 2);
}

/* ---------- orchestration ---------- */
function renderInspector(data) {
  const report = selected ? selected.report : data.latestReport?.json || null;
  const rawSource = selected
    ? { json: selected.report, markdown: selected.markdown }
    : data.latestReport;
  renderKpis(data);
  renderReasoning(report);
  renderTrace(report);
  renderLearning(data.metrics || {});
  renderCapabilities();
  renderMemory(data.constraints || []);
  renderAttempts(data.capabilityAttempts || []);
  renderAssignmentEvidence(data.assignmentEvidence || []);
  renderRaw(rawSource);
}

function render(data) {
  lastState = data;
  renderConfig(data.configured || {});
  renderHistory(data.recentRuns || []);
  renderInspector(data);
  if (!streaming) renderChat();
}

function setLoading(on) {
  el("loadbar").hidden = !on;
}

function showError(msg) {
  const b = el("errorBanner");
  if (!msg) {
    b.hidden = true;
    return;
  }
  b.hidden = false;
  b.textContent = msg;
}

async function refresh() {
  setLoading(true);
  try {
    const response = await fetch(stateUrl);
    if (!response.ok) throw new Error(`state request failed (${response.status})`);
    render(await response.json());
    showError(null);
  } catch (err) {
    showError(`Could not load console state: ${err.message}`);
  } finally {
    setLoading(false);
  }
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  return response.json();
}

/* ===================================================================== */
/* Sidebar history                                                       */
/* ===================================================================== */
function renderHistory(runs) {
  const box = el("history");
  if (!box) return;
  if (!runs.length) {
    box.innerHTML = `<div class="empty">No runs yet — say hi 👋</div>`;
    return;
  }
  box.innerHTML = runs
    .map((run) => {
      const ok = isOk(run.success);
      const title = run.instruction || goalLabel(run.goal_type);
      const active = selected && selected.runId === run.id ? " active" : "";
      return `
        <button class="history-item${active}" data-run="${esc(run.id)}" type="button">
          <div class="history-item-top">
            <span class="dot ${ok ? "good" : "bad"}"></span>
            <span class="history-item-title">${esc(title)}</span>
          </div>
          <div class="history-item-sub">
            <span class="goal">${esc(goalLabel(run.goal_type))}</span>
            <span>${esc(timeAgo(run.started_at))}</span>
          </div>
        </button>`;
    })
    .join("");
  box.querySelectorAll("[data-run]").forEach((node) => {
    node.addEventListener("click", () => selectRun(node.dataset.run));
  });
}

function highlightHistory() {
  document.querySelectorAll(".history-item").forEach((node) => {
    node.classList.toggle("active", Boolean(selected) && node.dataset.run === selected.runId);
  });
}

/* ===================================================================== */
/* Chat thread                                                           */
/* ===================================================================== */
const FRIENDLY_OPS = {
  load_sandbox: "Opening your workspace",
  ensure_schema: "Checking your task fields",
  query_tasks: "Searching your tasks",
  normalize_tasks: "Reading the results",
  filter_age: "Finding the stale ones",
  group_tasks: "Grouping by priority and area",
  create_task: "Creating the task in Notion",
  write_report: "Writing the report page",
  update_tasks: "Updating the tasks",
  validate_created: "Double-checking it saved",
};

function friendlyOp(op) {
  return FRIENDLY_OPS[op] || String(op || "").replace(/_/g, " ");
}

function nextId() {
  return "m" + Math.random().toString(36).slice(2, 9);
}

function newAgentMessage() {
  const agent = {
    id: nextId(),
    role: "agent",
    notes: [],
    steps: [],
    result: null,
    learn: null,
    report: null,
    done: false,
  };
  messages.push(agent);
  return agent;
}

function applyEvent(agent, ev) {
  switch (ev.type) {
    case "start":
      agent.notes.push({ cls: "work", text: ev.text });
      break;
    case "plan":
      agent.notes.push({ cls: "plan", text: ev.text });
      break;
    case "reuse":
    case "synthesized":
      agent.notes.push({ cls: "learn", text: ev.text });
      break;
    case "synthesize":
      agent.notes.push({ cls: "work", text: ev.text });
      break;
    case "synthesis_failed":
    case "unsupported":
      agent.notes.push({ cls: "bad", text: ev.text });
      break;
    case "chat":
      agent.notes.push({ cls: "chat", text: ev.text });
      break;
    case "step_start":
      agent.steps.push({ op: ev.op, text: ev.text, status: "running", calls: 0 });
      break;
    case "step_end":
      for (let i = agent.steps.length - 1; i >= 0; i--) {
        if (agent.steps[i].op === ev.op && agent.steps[i].status === "running") {
          agent.steps[i].status = ev.status;
          agent.steps[i].text = ev.text;
          agent.steps[i].calls = ev.api_calls || 0;
          break;
        }
      }
      break;
    default:
      break;
  }
}

function buildResult(report) {
  const ok = Boolean(report.success);
  const goal = report.goal_type;
  let head = ok ? "✅ Done" : "⚠️ I couldn't finish that one";
  const lines = [];
  let url = null;

  if (goal === "generic") {
    // A successful chat reply is already shown as its own note bubble above, so no
    // redundant result card. The canned fallback (no LLM, or the chat call failed)
    // still gets one so it doesn't look like a silent no-op.
    const replied = findStep(report, "agent.explain_unsupported")?.output?.reply;
    if (replied) return null;
    head = "🤔 Not sure about that one";
    lines.push(
      findStep(report, "agent.explain_unsupported")?.output?.summary ||
        "I'm not sure how to do that one yet.",
    );
    return { ok, head, lines, url };
  }

  if (ok && goal === "create_task") {
    head = "✅ Created your task in Notion";
    url = findStep(report, "create_task")?.output?.url || null;
  } else if (ok && goal === "triage_report") {
    head = "✅ Built your triage report";
    const count = findStep(report, "normalize_tasks")?.output?.tasks?.length;
    if (typeof count === "number")
      lines.push(
        `Looked at ${count} open task${count === 1 ? "" : "s"} and grouped them by priority and area.`,
      );
    url = findStep(report, "write_report")?.output?.url || null;
  } else if (ok && goal === "stale_backlog_review") {
    const n = findStep(report, "update_tasks")?.output?.updated?.length ?? 0;
    if (n > 0) {
      head = `✅ Updated ${n} stale task${n === 1 ? "" : "s"}`;
      lines.push("Added an agent note and moved them to Backlog Review.");
    } else {
      head = "✅ Checked your backlog";
      lines.push(
        "Nothing was old enough to be stale, so I left everything as-is — no invented changes.",
      );
    }
  } else if (!ok) {
    const failed = (report.steps || []).find((s) => s.status === "failed");
    if (failed?.error) lines.push(String(failed.error).slice(0, 240));
    if ((report.rollback_actions || []).length)
      lines.push("I rolled back the changes I'd already made, so nothing was left half-done.");
  }

  if (!url) {
    for (const s of report.steps || []) {
      if (s.output && s.output.url) url = s.output.url;
    }
  }
  return { ok, head, lines, url };
}

function buildLearnLine(report) {
  const goal = report.goal_type;
  const rows = (lastState && lastState.metrics && lastState.metrics[goal]) || [];
  if ((report.synthesized_capabilities || []).length) {
    return "✨ This one was new to me — I taught myself how to do it and saved the skill, so next time it's instant.";
  }
  if ((report.reused_capabilities || []).length) {
    let tail = "";
    if (rows.length >= 2) {
      const first = rows[0];
      const last = rows[rows.length - 1];
      const fc = first.api_calls || 0;
      const lc = last.api_calls || 0;
      const fd = first.duration_ms || 0;
      const ld = last.duration_ms || 0;
      const parts = [];
      if (lc < fc) parts.push(`${fc} → ${lc} Notion calls`);
      if (fd && ld && ld < fd) {
        const x = fd / Math.max(1, ld);
        if (x >= 1.4) parts.push(`${x >= 10 ? Math.round(x) : x.toFixed(1)}× faster`);
      }
      if (parts.length) tail = ` — ${parts.join(", ")}`;
    }
    return `⚡ I reused a skill I built earlier instead of rebuilding it${tail}.`;
  }
  return null;
}

function noteIcon(cls) {
  if (cls === "learn") return "💡";
  if (cls === "bad") return "⚠️";
  if (cls === "plan") return "🎯";
  if (cls === "work") return "⏳";
  if (cls === "chat") return "🍉";
  return "•";
}

function noteHtml(note) {
  return `<div class="note ${note.cls}"><span class="ni">${noteIcon(note.cls)}</span><span>${esc(note.text)}</span></div>`;
}

function stepHtml(step) {
  let icon;
  if (step.status === "running") icon = `<span class="spin"></span>`;
  else if (step.status === "failed") icon = "✕";
  else icon = "✓";
  const cls = step.status === "failed" ? "failed" : step.status === "running" ? "" : "success";
  const calls =
    step.status !== "running" && step.calls
      ? `<span class="scalls">${step.calls} call${step.calls === 1 ? "" : "s"}</span>`
      : "";
  return `<li class="${cls}"><span class="si">${icon}</span><span>${esc(step.text)}</span>${calls}</li>`;
}

function howHtml(report) {
  const steps = report.steps || [];
  if (!steps.length) return "";
  const rows = steps
    .map((s) => {
      const cls = s.status === "failed" ? " failed" : "";
      const dur =
        s.started_at && s.ended_at ? fmtMs(new Date(s.ended_at) - new Date(s.started_at)) : "";
      const meta = [`${s.api_calls || 0} call${s.api_calls === 1 ? "" : "s"}`, dur]
        .filter(Boolean)
        .join(" · ");
      return `<div class="how-step${cls}"><span class="op">${esc(s.capability)}</span><span class="meta">${esc(meta)}</span></div>`;
    })
    .join("");
  const synth = report.synthesis_attempts ? ` · ${report.synthesis_attempts} synth` : "";
  const meta = `${esc(report.goal_type)} · ${report.api_calls} call${report.api_calls === 1 ? "" : "s"} · ${fmtMs(report.duration_ms)}${synth}`;
  return `
    <details class="how">
      <summary>How I did this (${steps.length} step${steps.length === 1 ? "" : "s"})</summary>
      <div class="how-body">
        <div class="how-meta">${meta}</div>
        ${rows}
      </div>
    </details>`;
}

function renderMessage(m) {
  if (m.role === "system") return `<div class="chat-system">${esc(m.text)}</div>`;
  if (m.role === "user") {
    return `<div class="msg user"><div class="avatar">🧑</div><div class="bubble">${esc(m.text)}</div></div>`;
  }
  const notes = m.notes.map(noteHtml).join("");
  const steps = m.steps.length ? `<ul class="steps">${m.steps.map(stepHtml).join("")}</ul>` : "";
  let result = "";
  if (m.result) {
    const r = m.result;
    const link = r.url
      ? `<a class="notion-link" href="${esc(r.url)}" target="_blank" rel="noopener">Open in Notion ↗</a>`
      : "";
    const lines = (r.lines || []).map((l) => `<p>${esc(l)}</p>`).join("");
    result = `<div class="result ${r.ok ? "" : "fail"}"><div class="result-head">${esc(r.head)}</div>${lines}${link}</div>`;
  }
  const learn = m.learn
    ? `<div class="note learn"><span class="ni">💡</span><span>${esc(m.learn)}</span></div>`
    : "";
  const how = m.done && m.report ? howHtml(m.report) : "";
  return `
    <div class="msg agent">
      <div class="avatar">🍉</div>
      <div class="bubble">${notes}${steps}${result}${learn}${how}</div>
    </div>`;
}

function onboardingHtml() {
  const configured = lastState && lastState.configured && lastState.configured.notion;
  const sandbox = lastState && lastState.sandbox && lastState.sandbox.sandbox_page_id;
  if (!configured) {
    return `
      <div class="chat-empty">
        <span class="emoji">🍉</span>
        <p>Hi! I'm your Notion agent.</p>
        <p class="warn-text">Notion isn't connected yet — add your token and parent page, then restart the server.</p>
        <p class="hint-text">Once connected, just tell me what to do in plain English.</p>
      </div>`;
  }
  if (!sandbox) {
    return `
      <div class="chat-empty">
        <span class="emoji">🍉</span>
        <p>Hi! I'm your Notion agent.</p>
        <p>First I need a little workspace to play in — a sandbox page and a tasks database in your Notion.</p>
        <button id="setupBtn" class="btn primary" type="button">Set up my workspace</button>
      </div>`;
  }
  return `
    <div class="chat-empty">
      <span class="emoji">🍉</span>
      <p>Hi! Tell me what to do and I'll take care of it in Notion.</p>
      <p class="hint-text">Try a quick example below, or just type your own request.</p>
    </div>`;
}

function renderChat() {
  const thread = el("chatThread");
  if (!thread) return;
  if (!messages.length) {
    thread.innerHTML = onboardingHtml();
    bindChatActions();
    return;
  }
  thread.innerHTML = messages.map(renderMessage).join("");
  bindChatActions();
  scrollChat();
}

function scrollChat() {
  const thread = el("chatThread");
  if (thread) thread.scrollTop = thread.scrollHeight;
}

function bindChatActions() {
  const setupBtn = el("setupBtn");
  if (setupBtn) setupBtn.addEventListener("click", bootstrap);
}

/* ===================================================================== */
/* Streaming run                                                         */
/* ===================================================================== */
async function sendInstruction(text) {
  const instruction = (text != null ? text : el("instruction").value).trim();
  if (!instruction || streaming) return;
  if (selected) {
    selected = null;
    messages = [];
    highlightHistory();
  }
  el("instruction").value = "";
  messages.push({ id: nextId(), role: "user", text: instruction });
  const agent = newAgentMessage();
  streaming = true;
  el("runBtn").disabled = true;
  el("instruction").disabled = true;
  el("threadTitle").textContent =
    instruction.length > 48 ? instruction.slice(0, 48) + "…" : instruction;
  el("threadSub").textContent = "working…";
  setLoading(true);
  renderChat();

  try {
    const response = await fetch(runStreamUrl, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ instruction }),
    });
    if (!response.ok || !response.body) throw new Error(`stream failed (${response.status})`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finished = false;
    while (!finished) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop();
      for (const frame of frames) {
        const line = frame.split("\n").find((l) => l.startsWith("data:"));
        if (!line) continue;
        let msg;
        try {
          msg = JSON.parse(line.slice(5).trim());
        } catch (e) {
          continue;
        }
        if (msg.kind === "event") {
          applyEvent(agent, msg.data);
          renderChat();
        } else if (msg.kind === "done") {
          agent.report = msg.data;
          agent.result = buildResult(msg.data);
          agent.done = true;
          finished = true;
          renderChat();
        } else if (msg.kind === "error") {
          agent.done = true;
          agent.result = {
            ok: false,
            head: "⚠️ Something went wrong",
            lines: [String(msg.data)],
            url: null,
          };
          finished = true;
          renderChat();
        }
      }
    }
    agent.done = true;
  } catch (err) {
    agent.done = true;
    agent.result = {
      ok: false,
      head: "⚠️ Couldn't reach the agent",
      lines: [err.message],
      url: null,
    };
  } finally {
    streaming = false;
    el("runBtn").disabled = false;
    el("instruction").disabled = false;
    setLoading(false);
    el("threadSub").textContent = "";
    await refresh();
    if (agent.report) {
      agent.learn = buildLearnLine(agent.report);
      renderChat();
    }
    el("instruction").focus();
  }
}

/* ===================================================================== */
/* History selection + reconstructed transcript                          */
/* ===================================================================== */
function reconstructTranscript(report) {
  const out = [{ id: nextId(), role: "user", text: report.instruction || "(no instruction)" }];
  const agent = {
    id: nextId(),
    role: "agent",
    notes: [],
    steps: (report.steps || []).map((s) => ({
      op: s.capability,
      text: friendlyOp(s.capability),
      status: s.status === "failed" ? "failed" : "success",
      calls: s.api_calls || 0,
    })),
    result: buildResult(report),
    learn: buildLearnLine(report),
    report,
    done: true,
  };
  if ((report.synthesized_capabilities || []).length)
    agent.notes.push({ cls: "learn", text: "Built a new skill from scratch for this one." });
  else if ((report.reused_capabilities || []).length)
    agent.notes.push({ cls: "learn", text: "Reused a skill I taught myself earlier." });
  const replied = findStep(report, "agent.explain_unsupported")?.output?.reply;
  if (replied) agent.notes.push({ cls: "chat", text: replied });
  out.push(agent);
  return out;
}

async function selectRun(runId) {
  if (streaming) return;
  setLoading(true);
  try {
    const res = await fetch(`/api/report?run_id=${encodeURIComponent(runId)}`);
    const data = await res.json();
    if (!data.ok) {
      showError(data.error || "Could not load that run.");
      return;
    }
    selected = { runId, report: data.report.json, markdown: data.report.markdown };
    messages = reconstructTranscript(selected.report);
    const title = selected.report.instruction || goalLabel(selected.report.goal_type);
    el("threadTitle").textContent = title.length > 48 ? title.slice(0, 48) + "…" : title;
    el("threadSub").textContent = selected.report.run_id ? selected.report.run_id.slice(0, 7) : "";
    renderChat();
    renderInspector(lastState || {});
    highlightHistory();
    openInspector();
    showError(null);
  } catch (err) {
    showError(`Could not load that run: ${err.message}`);
  } finally {
    setLoading(false);
  }
}

function newChat() {
  if (streaming) return;
  selected = null;
  messages = [];
  el("threadTitle").textContent = "New chat";
  el("threadSub").textContent = "";
  renderChat();
  highlightHistory();
  el("instruction").focus();
}

/* ===================================================================== */
/* Bootstrap + inspector toggle                                          */
/* ===================================================================== */
async function bootstrap() {
  if (streaming) return;
  el("bootstrapBtn").disabled = true;
  const setupBtn = el("setupBtn");
  if (setupBtn) setupBtn.disabled = true;
  setLoading(true);
  selected = null;
  messages.push({ id: nextId(), role: "system", text: "Setting up your Notion workspace…" });
  renderChat();
  try {
    const result = await postJson(bootstrapUrl, { seedDemoData: true });
    if (result.ok) {
      const status = result.result && result.result.status;
      messages.push({
        id: nextId(),
        role: "system",
        text:
          status === "already_bootstrapped"
            ? "Workspace was already set up — good to go."
            : "Workspace ready ✅ — created a sandbox page and a tasks database. Ask me anything.",
      });
    } else {
      messages.push({ id: nextId(), role: "system", text: `Setup failed: ${result.error}` });
    }
  } catch (err) {
    messages.push({ id: nextId(), role: "system", text: `Setup failed: ${err.message}` });
  } finally {
    el("bootstrapBtn").disabled = false;
    setLoading(false);
    await refresh();
  }
}

function applyInspector() {
  const app = el("app");
  app.classList.toggle("no-inspector", !inspectorOpen);
  app.classList.toggle("show-inspector", inspectorOpen);
}

function toggleInspector() {
  inspectorOpen = !inspectorOpen;
  applyInspector();
}

function openInspector() {
  inspectorOpen = true;
  applyInspector();
}

function closeInspector() {
  inspectorOpen = false;
  applyInspector();
}

/* ===================================================================== */
/* Wiring                                                                */
/* ===================================================================== */
el("refreshBtn").addEventListener("click", refresh);
el("runBtn").addEventListener("click", () => sendInstruction());
el("bootstrapBtn").addEventListener("click", bootstrap);
el("newChatBtn").addEventListener("click", newChat);
el("inspectorToggle").addEventListener("click", toggleInspector);
el("inspectorClose").addEventListener("click", closeInspector);
el("instruction").addEventListener("keydown", (event) => {
  if (event.key === "Enter") sendInstruction();
});

renderDemoChips();
renderChat();
refresh();
