const stateUrl = "/api/state";
const runUrl = "/api/run";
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

const el = (id) => document.getElementById(id);
let lastState = null;
let capView = "all";

/* ---------- helpers ---------- */
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
  });
}

function fmtMs(ms) {
  ms = Number(ms) || 0;
  if (ms >= 1000) return (ms / 1000).toFixed(ms >= 10000 ? 0 : 1) + "s";
  return Math.round(ms) + "ms";
}

function timeAgo(iso) {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return Math.floor(s) + "s ago";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}

function humanize(s) {
  return String(s || "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function isOk(status) {
  return status === true || status === 1 || status === "success" || status === "synthesized";
}

function statusPill(status) {
  if (isOk(status)) return `<span class="pill good"><span class="dot good"></span>success</span>`;
  if (status === false || status === 0 || status === "failed")
    return `<span class="pill bad"><span class="dot bad"></span>failed</span>`;
  return `<span class="pill">${esc(status || "pending")}</span>`;
}

function emptyBlock(msg) {
  return `<div class="empty">${esc(msg)}</div>`;
}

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

/* ---------- KPIs ---------- */
function kpi(label, value, detail) {
  return `<div class="kpi"><span class="kpi-label">${esc(label)}</span><span class="kpi-value">${esc(value)}</span><span class="kpi-detail">${detail}</span></div>`;
}

function renderKpis(data) {
  const runs = data.recentRuns || [];
  const caps = data.capabilities || [];
  const synth = caps.filter((c) => c.synthesized).length;
  const okRuns = runs.filter((r) => isOk(r.success)).length;
  const rate = runs.length ? Math.round((okRuns / runs.length) * 100) : 0;
  const avgCalls = runs.length
    ? (runs.reduce((a, r) => a + (r.api_calls || 0), 0) / runs.length).toFixed(1)
    : "0";
  const avgDur = runs.length
    ? runs.reduce((a, r) => a + (r.duration_ms || 0), 0) / runs.length
    : 0;
  const allMetrics = Object.values(data.metrics || {}).flat();
  const totalSynthAttempts = allMetrics.reduce((a, m) => a + (m.synthesis_attempts || 0), 0);

  el("kpis").innerHTML = [
    kpi("Runs", runs.length, `<b>${okRuns}</b> ok, <b>${runs.length - okRuns}</b> failed`),
    kpi("Success rate", rate + "%", "across recent runs"),
    kpi("Capabilities", caps.length, `<b>${synth}</b> synthesized, <b>${caps.length - synth}</b> primitive`),
    kpi("Avg API calls", avgCalls, "per run"),
    kpi("Synthesis", totalSynthAttempts, "attempts logged"),
    kpi("Avg duration", fmtMs(avgDur), "per run"),
  ].join("");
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

/* ---------- run timeline ---------- */
function renderRuns(runs) {
  el("runCount").textContent = `${runs.length} recent`;
  if (!runs.length) {
    el("runs").innerHTML = emptyBlock("No runs yet. Run an instruction above.");
    return;
  }
  const latestId = runs[0]?.id;
  const rows = runs
    .map((run) => {
      const cls = run.id === latestId ? "is-latest" : "";
      return `
      <tr class="${cls}">
        <td class="mono">${esc((run.id || "").slice(0, 7))}</td>
        <td><span class="cell-goal">${esc(run.goal_type)}</span></td>
        <td>${statusPill(run.success)}</td>
        <td class="num mono">${esc(run.api_calls)}</td>
        <td class="num mono">${esc(run.planner_retries)}</td>
        <td class="num mono">${esc(run.validation_failures)}</td>
        <td class="num mono">${fmtMs(run.duration_ms)}</td>
        <td><span class="ago">${esc(timeAgo(run.started_at))}</span></td>
      </tr>`;
    })
    .join("");
  el("runs").innerHTML = `
    <table>
      <thead><tr>
        <th>Run</th><th>Goal</th><th>Status</th>
        <th class="num">Calls</th><th class="num">Synth</th><th class="num">Fail</th>
        <th class="num">Dur</th><th>When</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
}

/* ---------- agent reasoning ---------- */
function capPills(report) {
  const out = [];
  (report.synthesized_capabilities || []).forEach((c) =>
    out.push(`<span class="pill accent">synthesized ${esc(c)}</span>`),
  );
  (report.reused_capabilities || []).forEach((c) =>
    out.push(`<span class="pill info">reused ${esc(c)}</span>`),
  );
  return out.join(" ");
}

function reasonList(items, mods) {
  return `<ul class="reason-list ${mods || ""}">${items
    .map((i) => `<li>${esc(i)}</li>`)
    .join("")}</ul>`;
}

function renderReasoning(report) {
  if (!report) {
    el("reasoningMeta").textContent = "";
    el("reasoning").innerHTML = emptyBlock("No run yet.");
    return;
  }
  el("reasoningMeta").textContent = report.run_id ? report.run_id.slice(0, 7) : "";
  const decisions = report.decisions || [];
  const updates = report.memory_updates || [];
  const pills = capPills(report);
  const blocks = [];
  if (pills) blocks.push(`<div class="reason-group"><div class="chips">${pills}</div></div>`);
  if (decisions.length)
    blocks.push(
      `<div class="reason-group"><div class="reason-label">Decisions</div>${reasonList(decisions)}</div>`,
    );
  if (updates.length)
    blocks.push(
      `<div class="reason-group"><div class="reason-label">Memory updates</div>${reasonList(updates, "mem")}</div>`,
    );
  el("reasoning").innerHTML = blocks.join("") || emptyBlock("No decisions recorded.");
}

/* ---------- execution trace ---------- */
function stepDuration(step) {
  if (!step.started_at || !step.ended_at) return null;
  const d = new Date(step.ended_at).getTime() - new Date(step.started_at).getTime();
  return Number.isNaN(d) ? null : Math.max(0, d);
}

function renderTrace(report) {
  if (!report || !(report.steps || []).length) {
    el("traceMeta").textContent = "";
    el("trace").innerHTML = emptyBlock("No execution steps yet.");
    return;
  }
  el("traceMeta").textContent = `${report.goal_type} · ${report.api_calls} calls · ${fmtMs(report.duration_ms)}`;
  el("trace").innerHTML = report.steps
    .map((step) => {
      const ok = isOk(step.status);
      const dur = stepDuration(step);
      const cost = [
        `${step.api_calls || 0} call${step.api_calls === 1 ? "" : "s"}`,
        dur != null ? fmtMs(dur) : null,
      ]
        .filter(Boolean)
        .map((c) => `<span>${esc(c)}</span>`)
        .join("");
      const summary = step.output && step.output.summary;
      const hasInputs = step.inputs && Object.keys(step.inputs).length;
      const hasOutput = step.output && Object.keys(step.output).length;
      let body = "";
      if (step.error) {
        body += `<div class="tstep-out err">${esc(step.error)}</div>`;
        if (step.recovery_action)
          body += `<p class="tstep-desc">Recovery: ${esc(step.recovery_action)}</p>`;
      } else if (summary) {
        body += `<div class="tstep-out">${esc(summary)}</div>`;
      }
      if (hasInputs || hasOutput) {
        const payload = {};
        if (hasInputs) payload.inputs = step.inputs;
        if (hasOutput) payload.output = step.output;
        body += `<details><summary>inputs / output</summary><pre>${esc(JSON.stringify(payload, null, 2))}</pre></details>`;
      }
      return `
        <div class="tstep ${ok ? "ok" : "fail"}">
          <div class="tstep-head">
            <span class="tstep-idx">${esc(step.index)}</span>
            <span class="tstep-op">${esc(step.capability)}</span>
            ${ok ? "" : `<span class="pill bad">failed</span>`}
            <span class="tstep-cost">${cost}</span>
          </div>
          <p class="tstep-desc">${esc(step.name)}</p>
          ${body}
        </div>`;
    })
    .join("");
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
function render(data) {
  lastState = data;
  const report = data.latestReport?.json;
  renderConfig(data.configured || {});
  renderKpis(data);
  renderAssignmentEvidence(data.assignmentEvidence || []);
  renderLearning(data.metrics || {});
  renderRuns(data.recentRuns || []);
  renderReasoning(report);
  renderTrace(report);
  renderMemory(data.constraints || []);
  renderCapabilities();
  renderAttempts(data.capabilityAttempts || []);
  renderRaw(data.latestReport);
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

async function runInstruction() {
  const instruction = el("instruction").value.trim();
  if (!instruction) return;
  el("runBtn").disabled = true;
  setLoading(true);
  const status = el("statusLine");
  status.className = "status-line";
  status.textContent = "Running instruction...";
  try {
    const result = await postJson(runUrl, { instruction });
    status.className = `status-line ${result.ok ? "ok" : "err"}`;
    status.textContent = result.ok ? "Run complete." : `Run failed: ${result.error}`;
  } catch (err) {
    status.className = "status-line err";
    status.textContent = `Run failed: ${err.message}`;
  } finally {
    el("runBtn").disabled = false;
    await refresh();
  }
}

async function bootstrap() {
  el("bootstrapBtn").disabled = true;
  setLoading(true);
  const status = el("statusLine");
  status.className = "status-line";
  status.textContent = "Bootstrapping sandbox...";
  try {
    const result = await postJson(bootstrapUrl, { seedDemoData: true });
    status.className = `status-line ${result.ok ? "ok" : "err"}`;
    status.textContent = result.ok ? "Bootstrap complete." : `Bootstrap failed: ${result.error}`;
  } catch (err) {
    status.className = "status-line err";
    status.textContent = `Bootstrap failed: ${err.message}`;
  } finally {
    el("bootstrapBtn").disabled = false;
    await refresh();
  }
}

el("refreshBtn").addEventListener("click", refresh);
el("runBtn").addEventListener("click", runInstruction);
el("bootstrapBtn").addEventListener("click", bootstrap);
el("instruction").addEventListener("keydown", (event) => {
  if (event.key === "Enter") runInstruction();
});

renderDemoChips();
refresh();
