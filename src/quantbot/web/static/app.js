const app = {
  bootstrap: null,
  source: "synthetic",
  preset: "crypto",
  activeTab: "backtest",
  equityCurve: [],
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

const elements = {
  status: $("#statusLine"),
  run: $("#runBtn"),
  refresh: $("#refreshBtn"),
  paperPlan: $("#paperPlanBtn"),
  saveLedger: $("#saveLedgerInput"),
  config: $("#configSelect"),
  strategy: $("#strategySelect"),
  symbols: $("#symbolsInput"),
  csvPath: $("#csvPathInput"),
  paramGrid: $("#paramGrid"),
  metrics: $("#metricsGrid"),
  trades: $("#tradesBody"),
  paper: $("#paperBody"),
  reports: $("#reportsBody"),
  canvas: $("#equityCanvas"),
  toast: $("#toast"),
};

const riskMap = {
  max_position_weight: "#riskMaxPosition",
  max_gross_exposure: "#riskMaxGross",
  min_cash_weight: "#riskMinCash",
  max_daily_loss_pct: "#riskDailyLoss",
  max_drawdown_pct: "#riskDrawdown",
  stop_loss_pct: "#riskStopLoss",
  take_profit_pct: "#riskTakeProfit",
  high_volatility_scale: "#riskVolScale",
};

async function init() {
  wireEvents();
  await loadBootstrap();
}

function wireEvents() {
  elements.refresh.addEventListener("click", loadBootstrap);
  elements.run.addEventListener("click", runBacktest);
  elements.paperPlan.addEventListener("click", runPaperPlan);
  elements.strategy.addEventListener("change", renderParams);
  elements.config.addEventListener("change", syncConfigMode);

  $("#marketPreset").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-preset]");
    if (!button) return;
    setActive("#marketPreset button", button);
    app.preset = button.dataset.preset;
    const symbols = app.bootstrap?.presets?.[app.preset] || [];
    elements.symbols.value = symbols.join(", ");
  });

  $("#sourceSelect").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-source]");
    if (!button) return;
    setActive("#sourceSelect button", button);
    app.source = button.dataset.source;
    $(".csv-field").classList.toggle("hidden", app.source !== "csv");
  });

  $("#resultTabs").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-tab]");
    if (!button) return;
    setActive("#resultTabs button", button);
    app.activeTab = button.dataset.tab;
    $$(".tab-panel").forEach((panel) => panel.classList.remove("active"));
    $(`#tab-${app.activeTab}`).classList.add("active");
  });
}

async function loadBootstrap() {
  setStatus("대시보드 동기화 중");
  const data = await request("/api/bootstrap");
  app.bootstrap = data;
  renderStrategies();
  renderRiskDefaults();
  renderConfigs();
  renderReports(data.reports || []);
  drawEquity([]);
  setStatus("대기 중");
}

function renderStrategies() {
  elements.strategy.innerHTML = "";
  for (const strategy of app.bootstrap.strategies) {
    const option = document.createElement("option");
    option.value = strategy.name;
    option.textContent = strategy.name;
    elements.strategy.append(option);
  }
  elements.strategy.value = "momentum_rotation";
  renderParams();
}

function renderParams() {
  const strategy = selectedStrategy();
  elements.paramGrid.innerHTML = "";
  for (const param of strategy?.params || []) {
    const label = document.createElement("label");
    label.textContent = param.name;
    const input = document.createElement("input");
    input.className = "param-input";
    input.dataset.name = param.name;
    input.type = param.type === "boolean" ? "checkbox" : "number";
    input.step = "any";
    if (input.type === "checkbox") {
      input.checked = Boolean(param.value);
    } else {
      input.value = param.value;
    }
    label.append(input);
    elements.paramGrid.append(label);
  }
}

function renderRiskDefaults() {
  const defaults = app.bootstrap.riskDefaults;
  for (const [key, selector] of Object.entries(riskMap)) {
    $(selector).value = defaults[key];
  }
  $("#riskAllowShort").checked = defaults.allow_short;
}

function renderConfigs() {
  const current = elements.config.value;
  elements.config.innerHTML = '<option value="">직접 설정</option>';
  for (const path of app.bootstrap.configs || []) {
    const option = document.createElement("option");
    option.value = path;
    option.textContent = path;
    elements.config.append(option);
  }
  elements.config.value = current;
}

function renderReports(reports) {
  elements.reports.innerHTML = "";
  if (!reports.length) {
    elements.reports.innerHTML = `<tr><td colspan="5">리포트 없음</td></tr>`;
    return;
  }
  for (const report of reports) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${escapeHtml(report.path)}</td>
      <td>${escapeHtml(report.strategy || "")}</td>
      <td>${formatMoney(report.final_equity)}</td>
      <td class="${classFor(report.total_return)}">${formatPct(report.total_return)}</td>
      <td class="negative">${formatPct(report.max_drawdown)}</td>
    `;
    elements.reports.append(row);
  }
}

async function runBacktest() {
  await withBusy(elements.run, "실행 중", async () => {
    setStatus("백테스트 실행 중");
    const data = await request("/api/backtest", {
      method: "POST",
      body: JSON.stringify(buildPayload()),
    });
    renderBacktest(data.result);
    renderReports(data.availableReports || []);
    showToast("백테스트 완료");
    setStatus(`${data.result.strategy} 완료`);
  });
}

async function runPaperPlan() {
  await withBusy(elements.paperPlan, "계산 중", async () => {
    setStatus("페이퍼 주문 계산 중");
    const payload = buildPayload();
    payload.saveLedger = elements.saveLedger.checked;
    const data = await request("/api/paper-plan", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderPaperOrders(data.orders || [], data);
    switchTab("paper");
    showToast(data.saved ? `장부 저장: ${data.ledger}` : "페이퍼 주문 계산 완료");
    setStatus("페이퍼 대기 중");
  });
}

function buildPayload() {
  const configPath = elements.config.value;
  if (configPath) {
    return { configPath };
  }
  const risk = {};
  for (const [key, selector] of Object.entries(riskMap)) {
    risk[key] = Number($(selector).value);
  }
  risk.allow_short = $("#riskAllowShort").checked;

  return {
    source: app.source,
    symbols: elements.symbols.value,
    strategy: elements.strategy.value,
    strategyParams: readParams(),
    initialCapital: Number($("#capitalInput").value),
    feeBps: Number($("#feeInput").value),
    slippageBps: Number($("#slippageInput").value),
    rows: Number($("#rowsInput").value),
    csvPath: elements.csvPath.value,
    risk,
  };
}

function readParams() {
  const params = {};
  for (const input of $$(".param-input")) {
    params[input.dataset.name] = input.type === "checkbox" ? input.checked : Number(input.value);
  }
  return params;
}

function renderBacktest(result) {
  const metrics = result.metrics || {};
  const rows = [
    ["최종 자산", formatMoney(result.finalEquity)],
    ["총 수익률", formatPct(metrics.total_return), metrics.total_return],
    ["Sharpe", formatNumber(metrics.sharpe)],
    ["최대 낙폭", formatPct(metrics.max_drawdown), -metrics.max_drawdown],
    ["거래 수", formatInteger(result.tradeCount)],
    ["수수료", formatMoney(metrics.fees_paid)],
    ["회전율", formatMoney(metrics.turnover)],
    ["리스크", result.riskReason || "정상"],
  ];
  elements.metrics.innerHTML = "";
  for (const [label, value, score] of rows) {
    const metric = document.createElement("div");
    metric.className = "metric";
    metric.innerHTML = `<span>${label}</span><strong class="${score === undefined ? "" : classFor(score)}">${value}</strong>`;
    elements.metrics.append(metric);
  }
  drawEquity(result.equityCurve || []);
  app.equityCurve = result.equityCurve || [];
  renderTrades(result.trades || []);
  switchTab("backtest");
}

function renderTrades(trades) {
  elements.trades.innerHTML = "";
  if (!trades.length) {
    elements.trades.innerHTML = `<tr><td colspan="6">거래 없음</td></tr>`;
    return;
  }
  for (const trade of trades.slice().reverse()) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${formatTime(trade.timestamp)}</td>
      <td>${escapeHtml(trade.symbol)}</td>
      <td>${trade.side.toUpperCase()}</td>
      <td>${formatNumber(trade.quantity, 6)}</td>
      <td>${formatMoney(trade.price)}</td>
      <td>${formatMoney(trade.fee)}</td>
    `;
    elements.trades.append(row);
  }
}

function renderPaperOrders(orders, data) {
  elements.paper.innerHTML = "";
  if (!orders.length) {
    elements.paper.innerHTML = `<tr><td colspan="5">주문 없음</td></tr>`;
    return;
  }
  for (const order of orders) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${escapeHtml(order.symbol)}</td>
      <td>${order.side.toUpperCase()}</td>
      <td>${formatNumber(order.quantity, 6)}</td>
      <td>${formatMoney(order.price)}</td>
      <td>${formatMoney(order.notional)}</td>
    `;
    elements.paper.append(row);
  }
  if (data.riskReason) {
    showToast(data.riskReason);
  }
}

function drawEquity(points) {
  const canvas = elements.canvas;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  canvas.width = Math.max(320, Math.floor(rect.width * dpr));
  canvas.height = Math.floor(260 * dpr);
  ctx.scale(dpr, dpr);
  const width = canvas.width / dpr;
  const height = canvas.height / dpr;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#fbfcfe";
  ctx.fillRect(0, 0, width, height);
  ctx.strokeStyle = "#e2e8f0";
  ctx.lineWidth = 1;
  for (let i = 1; i < 5; i += 1) {
    const y = (height / 5) * i;
    ctx.beginPath();
    ctx.moveTo(12, y);
    ctx.lineTo(width - 12, y);
    ctx.stroke();
  }
  if (!points.length) {
    ctx.fillStyle = "#687385";
    ctx.fillText("결과 대기 중", 18, 28);
    return;
  }
  const values = points.map((point) => point.equity);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = max - min || 1;
  const left = 14;
  const right = width - 14;
  const top = 14;
  const bottom = height - 24;
  ctx.strokeStyle = "#2563eb";
  ctx.lineWidth = 2;
  ctx.beginPath();
  values.forEach((value, index) => {
    const x = left + ((right - left) * index) / Math.max(1, values.length - 1);
    const y = bottom - ((bottom - top) * (value - min)) / range;
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
  ctx.fillStyle = "#374151";
  ctx.fillText(formatMoney(max), 18, 24);
  ctx.fillText(formatMoney(min), 18, height - 10);
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.message || data.error || "요청 실패");
  }
  return data;
}

async function withBusy(button, text, work) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = text;
  try {
    await work();
  } catch (error) {
    showToast(error.message, true);
    setStatus("오류");
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function selectedStrategy() {
  return app.bootstrap?.strategies?.find((item) => item.name === elements.strategy.value);
}

function setActive(selector, activeButton) {
  $$(selector).forEach((button) => button.classList.remove("active"));
  activeButton.classList.add("active");
}

function switchTab(name) {
  const button = $(`#resultTabs button[data-tab="${name}"]`);
  if (button) button.click();
}

function syncConfigMode() {
  const locked = Boolean(elements.config.value);
  $$(".controls-panel input, .controls-panel select, .controls-panel button").forEach((item) => {
    if (item.id !== "configSelect") item.disabled = locked;
  });
}

function setStatus(text) {
  elements.status.textContent = text;
}

function showToast(message, isError = false) {
  elements.toast.textContent = message;
  elements.toast.classList.toggle("error", isError);
  elements.toast.classList.remove("hidden");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => elements.toast.classList.add("hidden"), 3200);
}

function formatMoney(value) {
  return Number(value || 0).toLocaleString("ko-KR", {
    maximumFractionDigits: 2,
    minimumFractionDigits: 2,
  });
}

function formatPct(value) {
  return `${(Number(value || 0) * 100).toFixed(2)}%`;
}

function formatNumber(value, digits = 3) {
  return Number(value || 0).toLocaleString("ko-KR", { maximumFractionDigits: digits });
}

function formatInteger(value) {
  return Number(value || 0).toLocaleString("ko-KR", { maximumFractionDigits: 0 });
}

function formatTime(value) {
  return String(value || "").replace("T", " ").slice(0, 19);
}

function classFor(value) {
  return Number(value || 0) >= 0 ? "positive" : "negative";
}

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = String(value ?? "");
  return div.innerHTML;
}

window.addEventListener("resize", () => drawEquity(app.equityCurve));
init().catch((error) => showToast(error.message, true));
