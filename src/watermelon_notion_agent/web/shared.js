/* Shared helpers used by both the chat console (app.js) and the run board (board.js). */

const el = (id) => document.getElementById(id);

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

function emptyBlock(msg) {
  return `<div class="empty">${esc(msg)}</div>`;
}

function goalLabel(goal) {
  return (
    {
      create_task: "Create task",
      triage_report: "Triage report",
      stale_backlog_review: "Backlog review",
      generic: "Request",
    }[goal] || humanize(goal)
  );
}

function findStep(report, op) {
  return (report.steps || []).find((s) => s.capability === op);
}

/* ---------- KPI strip (reused by the chat inspector and the board header) ---------- */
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

/* ---------- agent reasoning (decisions + memory updates) ---------- */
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

function reasoningHtml(report) {
  if (!report) return emptyBlock("No run yet.");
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
  return blocks.join("") || emptyBlock("No decisions recorded.");
}

/* ---------- execution trace (recipe ops, cost, timing) ---------- */
function stepDuration(step) {
  if (!step.started_at || !step.ended_at) return null;
  const d = new Date(step.ended_at).getTime() - new Date(step.started_at).getTime();
  return Number.isNaN(d) ? null : Math.max(0, d);
}

function traceHtml(report) {
  if (!report || !(report.steps || []).length) {
    return emptyBlock("No execution steps yet.");
  }
  return report.steps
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
