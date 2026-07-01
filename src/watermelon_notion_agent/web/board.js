/* Kanban-style board of past agent runs, grouped by goal type, with a click-through
   detail drawer showing the full reasoning + execution trace for a run. */

const stateUrl = "/api/state?limit=200";

const COLUMNS = [
  { key: "create_task", title: "Create task" },
  { key: "triage_report", title: "Triage report" },
  { key: "stale_backlog_review", title: "Backlog review" },
  { key: "generic", title: "Chat / other" },
];

let lastState = null;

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

/* ---------- columns ---------- */
function cardHtml(run) {
  const ok = isOk(run.success);
  const title = run.instruction || goalLabel(run.goal_type);
  const shortId = run.id ? run.id.slice(0, 7) : "";
  return `
    <button class="board-card ${ok ? "ok" : "fail"}" data-run="${esc(run.id)}" type="button">
      <span class="board-card-title">${esc(title)}</span>
      <span class="board-card-stats">
        <span>${esc(run.api_calls || 0)} call${run.api_calls === 1 ? "" : "s"}</span>
        <span>${esc(fmtMs(run.duration_ms))}</span>
      </span>
      <span class="board-card-sub">
        <span class="mono">${esc(shortId)}</span>
        <span>${esc(timeAgo(run.started_at))}</span>
      </span>
    </button>`;
}

function renderBoard(data) {
  const runs = data.recentRuns || [];
  const byCol = {};
  COLUMNS.forEach((c) => (byCol[c.key] = []));
  runs.forEach((run) => {
    const key = Object.prototype.hasOwnProperty.call(byCol, run.goal_type)
      ? run.goal_type
      : "generic";
    byCol[key].push(run);
  });

  el("board").innerHTML = COLUMNS.map((col) => {
    const items = byCol[col.key] || [];
    const body = items.length ? items.map(cardHtml).join("") : emptyBlock("No runs yet.");
    return `
      <div class="board-col">
        <div class="board-col-head">
          <span class="board-col-title">${esc(col.title)}</span>
          <span class="board-col-count">${items.length}</span>
        </div>
        <div class="board-col-body">${body}</div>
      </div>`;
  }).join("");

  el("board")
    .querySelectorAll("[data-run]")
    .forEach((node) => node.addEventListener("click", () => openRun(node.dataset.run)));
}

function render(data) {
  lastState = data;
  renderKpis(data);
  renderBoard(data);
}

async function refresh() {
  setLoading(true);
  try {
    const response = await fetch(stateUrl);
    if (!response.ok) throw new Error(`state request failed (${response.status})`);
    render(await response.json());
    showError(null);
  } catch (err) {
    showError(`Could not load the board: ${err.message}`);
  } finally {
    setLoading(false);
  }
}

/* ---------- detail drawer ---------- */
function openDrawer() {
  el("drawer").classList.add("open");
  el("drawerScrim").hidden = false;
}

function closeDrawer() {
  el("drawer").classList.remove("open");
  el("drawerScrim").hidden = true;
}

async function openRun(runId) {
  setLoading(true);
  try {
    const res = await fetch(`/api/report?run_id=${encodeURIComponent(runId)}`);
    const data = await res.json();
    if (!data.ok) {
      showError(data.error || "Could not load that run.");
      return;
    }
    const report = data.report.json;
    const ok = Boolean(report.success);
    el("drawerTitle").textContent = report.instruction || goalLabel(report.goal_type);
    el("drawerMeta").innerHTML = `
      <div class="drawer-meta-row">
        <span class="pill ${ok ? "good" : "bad"}">${ok ? "success" : "failed"}</span>
        <span class="tag mono">${esc((report.run_id || "").slice(0, 7))}</span>
        <span>${esc(goalLabel(report.goal_type))}</span>
        <span>${esc(timeAgo(report.started_at))}</span>
      </div>`;
    el("drawerReasoning").innerHTML = reasoningHtml(report);
    el("drawerTraceMeta").textContent = (report.steps || []).length
      ? `${report.goal_type} · ${report.api_calls} calls · ${fmtMs(report.duration_ms)}`
      : "";
    el("drawerTrace").innerHTML = traceHtml(report);
    el("drawerRaw").textContent = data.report.markdown || JSON.stringify(report, null, 2);
    openDrawer();
    showError(null);
  } catch (err) {
    showError(`Could not load that run: ${err.message}`);
  } finally {
    setLoading(false);
  }
}

el("boardRefreshBtn").addEventListener("click", refresh);
el("drawerClose").addEventListener("click", closeDrawer);
el("drawerScrim").addEventListener("click", closeDrawer);

refresh();
