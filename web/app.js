"use strict";

const get = id => document.getElementById(id);
const text = (id, value) => { get(id).textContent = value; };
const tokens = value => value == null ? "未知" : value.toLocaleString("zh-CN");
const time = value => value == null ? "未知" : new Date(value).toLocaleString("zh-CN", {hour12: false});
const statusLabels = {
  pending: "等待", running: "运行中", completed: "已完成", incomplete: "不完整",
  no_final_text: "无正文", truncated: "已截断", failed: "失败", cancelled: "已取消", unknown: "未知",
};
const verdictLabels = {
  not_reviewed: "未验证", in_progress: "验证中", passed: "通过", failed: "未通过", inconclusive: "结论未定",
};
const usageState = {partial: "部分用量", final: "最终用量", unknown: "用量阶段未知"};
const inputBasis = {includes_cache: "含缓存读取", excludes_cache: "不含缓存读取", unknown: "缓存口径未知"};
const sourceLabels = {
  missing: "尚未读到状态文件", cached: "当前状态文件不可读，显示上次有效快照", unreadable: "当前状态文件不可读",
};
let snapshot;
let fetching = false;
let refreshTimer;
let reportRequest;

function node(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function formatDuration(seconds) {
  if (seconds == null) return "未知";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  return hours ? hours + " 小时 " + minutes + " 分" : minutes + " 分 " + (seconds % 60) + " 秒";
}

function progress(id, value, max) {
  const element = get(id);
  element.hidden = max == null || max === 0 || value == null;
  if (!element.hidden) {
    element.max = max;
    element.value = Math.min(value, max);
  }
}

function makeCard(agent) {
  const card = node("article", "", "card");
  const head = node("div", "", "card-header");
  head.append(node("h3", agent.name), node("span", statusLabels[agent.status], "badge " + agent.status));
  card.append(head, node("p", [agent.id, agent.role, agent.model, agent.effort].filter(Boolean).join(" · "), "muted"));
  if (agent.raw_status && agent.raw_status !== "unknown") {
    card.append(node("p", "原始状态 · " + agent.raw_status, "muted"));
  }
  if (agent.stage) card.append(node("p", "阶段 · " + agent.stage));
  card.append(node("p", "耗时 · " + formatDuration(agent.elapsed_seconds)));
  if (agent.updated_at) card.append(node("p", "状态更新 · " + time(agent.updated_at), "muted"));
  if (agent.freshness === "stale" || agent.freshness === "unknown") {
    const hint = agent.freshness === "stale" ? "心跳陈旧，运行状况待确认" : "心跳可用性待确认";
    card.append(node("p", hint, "heartbeat"));
  }
  if (agent.heartbeat_at) {
    const source = agent.heartbeat_source === "agent" ? "进程心跳" : "运行级心跳";
    card.append(node("p", source + " · " + time(agent.heartbeat_at), "muted"));
  }
  if (agent.source_issue) card.append(node("p", sourceLabels[agent.source_issue], "muted"));
  const usage = agent.usage;
  card.append(
    node("p", "报告的输入 · " + tokens(usage.reported_input_tokens) + "（" + inputBasis[usage.input_basis] + "）", "muted"),
    node("p", "缓存读取 · " + tokens(usage.cache_read_tokens), "muted"),
    node("p", "输出 · " + tokens(usage.output_tokens) + "（" + usageState[usage.state] + "）", "muted"),
  );
  if (agent.summary) card.append(node("p", agent.summary, "multiline"));
  const button = node("button", "查看报告");
  button.type = "button";
  button.dataset.reportId = agent.id;
  button.disabled = !agent.report_available;
  button.addEventListener("click", () => openReport(agent));
  card.append(button);
  return card;
}

function renderAgents() {
  if (!snapshot) return;
  const activeId = document.activeElement?.dataset.reportId;
  const visible = snapshot.agents.filter(agent => !get("filter").checked || agent.status === "running");
  const list = get("agents");
  list.replaceChildren(...visible.map(makeCard));
  if (!visible.length) {
    const message = get("filter").checked ? "当前没有标记为运行中的进程。" : "配置中没有进程。";
    list.append(node("p", message, "muted"));
  }
  if (activeId) {
    const active = [...list.querySelectorAll("button")].find(button => button.dataset.reportId === activeId);
    active?.focus({preventScroll: true});
  }
}

function render(data) {
  snapshot = data;
  document.title = data.title;
  text("title", data.title);
  text("phase", data.run.phase || "未提供阶段");
  text("summary", data.run.summary || "");
  text("progress-caption", "进入终态 " + data.counts.terminal + " / " + data.counts.total);
  progress("progress", data.counts.terminal, data.counts.total);
  for (const field of ["running", "reports", "issues"]) text(field, data.counts[field]);
  text("verification", "结果验证 · " + verdictLabels[data.run.verification.status]);
  text("verification-summary", data.run.verification.summary || "");
  renderAgents();

  const events = data.run.events.map(event => {
    const item = node("li", "");
    const label = node("time", time(event.at), "muted");
    if (event.at) label.dateTime = event.at;
    item.append(label, node("span", event.text));
    return item;
  });
  get("events").replaceChildren(...(events.length ? events : [node("li", "暂无进展记录", "muted")]));
  const usage = data.usage;
  text("output", tokens(usage.output_tokens_known_subtotal));
  text("usage-coverage", "已知小计 · " + usage.output_agents_with_values + " / " + data.counts.total
    + " 个进程有计数，其中 " + usage.output_agents_final + " 个有最终计数");
  text("budget", usage.output_budget_tokens == null ? "" : "计划输出预算 · " + tokens(usage.output_budget_tokens));
  progress("budget-progress", usage.output_tokens_known_subtotal, usage.output_budget_tokens);
  text("updated", "面板刷新 " + time(data.now) + " · 运行状态更新 " + time(data.run.updated_at));
  text("connection", "每 " + (data.poll_interval_ms / 1000) + " 秒刷新");
  get("notice").hidden = !data.run.source_issue;
  text("notice", data.run.source_issue ? "运行概况 · " + sourceLabels[data.run.source_issue] : "");
}

async function getJson(url, signal) {
  const response = await fetch(url, {cache: "no-store", signal});
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

async function refresh() {
  if (fetching) return;
  clearTimeout(refreshTimer);
  fetching = true;
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), 10000);
  try {
    render(await getJson("/api/status", timeout.signal));
  } catch {
    text("connection", "连接中断");
    get("notice").hidden = false;
    text("notice", snapshot ? "暂时无法连接状态服务，正在显示上次快照。" : "暂时无法连接状态服务。");
  } finally {
    clearTimeout(timer);
    fetching = false;
    refreshTimer = setTimeout(refresh, snapshot?.poll_interval_ms || 3000);
  }
}

async function openReport(agent) {
  if (reportRequest) reportRequest.abort();
  const request = new AbortController();
  reportRequest = request;
  const dialog = get("report");
  text("report-title", agent.name + " · 报告");
  text("report-body", "读取中…");
  get("report-notice").hidden = true;
  if (!dialog.open) dialog.showModal();
  const timer = setTimeout(() => request.abort(), 10000);
  try {
    const report = await getJson("/api/report?id=" + encodeURIComponent(agent.id), request.signal);
    if (reportRequest !== request || !dialog.open) return;
    text("report-body", report.text);
    text("report-notice", "预览最多显示 1 MiB，请在本机文件中查看全文。");
    get("report-notice").hidden = !report.preview_truncated;
  } catch {
    if (reportRequest === request && dialog.open) text("report-body", "报告暂时不可读。");
  } finally {
    clearTimeout(timer);
  }
}

get("refresh").addEventListener("click", refresh);
get("filter").addEventListener("change", renderAgents);
get("close-report").addEventListener("click", () => get("report").close());
get("report").addEventListener("close", () => {
  reportRequest?.abort();
  reportRequest = null;
});
refresh();
