const app = {
  bootstrap: null,
  source: "auto",
  preset: "toss_stocks",
  activeTab: "auto",
  equityCurve: [],
  compareRows: [],
  trend: null,
  trendSymbol: "",
  autoStatus: null,
  beginnerMode: true,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));
const localLogoSymbols = new Set([
  "BTC",
  "ETH",
  "SOL",
  "BNB",
  "XRP",
  "ADA",
  "DOGE",
  "AVAX",
  "LINK",
  "SPY",
  "QQQ",
  "TLT",
  "GLD",
  "IWM",
  "XLK",
  "XLF",
  "XLE",
]);

const moneyFormatter = new Intl.NumberFormat("ko-KR", {
  maximumFractionDigits: 2,
  minimumFractionDigits: 2,
});
const integerFormatter = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
const decimalFormatters = new Map();
const kstFormatter = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
let chartResizeFrame = 0;
let statusLoadTimer = 0;
let autoRefreshTimer = 0;
let liveClockTimer = 0;

const elements = {
  status: $("#statusLine"),
  run: $("#runBtn"),
  compare: $("#compareBtn"),
  autoStart: $("#autoStartBtn"),
  autoStop: $("#autoStopBtn"),
  refresh: $("#refreshBtn"),
  beginnerMode: $("#beginnerModeInput"),
  starter: $("#starterBtn"),
  starterCompare: $("#starterCompareBtn"),
  starterProfile: $("#starterProfileSelect"),
  paperPlan: $("#paperPlanBtn"),
  autoTick: $("#autoTickBtn"),
  autoReset: $("#autoResetBtn"),
  autoInterval: $("#autoIntervalInput"),
  autoTopK: $("#autoTopKInput"),
  autoStatus: $("#autoStatusCard"),
  portfolioBrief: $("#portfolioBrief"),
  holdingsPanel: $("#holdingsPanel"),
  recentTradesPanel: $("#recentTradesPanel"),
  autoAssetCards: $("#autoAssetCards"),
  autoCandidates: $("#autoCandidatesBody"),
  autoTrades: $("#autoTradesBody"),
  opsStrip: $("#opsStrip"),
  saveLedger: $("#saveLedgerInput"),
  config: $("#configSelect"),
  strategy: $("#strategySelect"),
  symbols: $("#symbolsInput"),
  csvPath: $("#csvPathInput"),
  sourceHelp: $("#sourceHelp"),
  paramGrid: $("#paramGrid"),
  metrics: $("#metricsGrid"),
  overview: $("#resultOverview"),
  infographics: $("#resultInfographics"),
  trades: $("#tradesBody"),
  paper: $("#paperBody"),
  reports: $("#reportsBody"),
  compareBody: $("#compareBody"),
  compareSummary: $("#compareSummary"),
  compareList: $("#compareStrategyList"),
  compareBasis: $("#compareBasisText"),
  compareCount: $("#compareCountText"),
  compareAll: $("#compareAllBtn"),
  compareDefault: $("#compareDefaultBtn"),
  strategyHelp: $("#strategyHelp"),
  resultGuide: $("#resultGuide"),
  canvas: $("#equityCanvas"),
  compareCanvas: $("#compareCanvas"),
  trendCanvas: $("#trendCanvas"),
  tradeUniverse: $("#tradeUniverseSelect"),
  tradeSymbol: $("#tradeSymbolSelect"),
  autoUniverse: $("#autoUniverseInput"),
  symbolChecks: $("#manualSymbolChecks"),
  trendSymbolSelect: $("#trendSymbolSelect"),
  trendRefresh: $("#trendRefreshBtn"),
  trendTitle: $("#trendSymbolTitle"),
  trendMeta: $("#trendMeta"),
  trendStats: $("#trendStats"),
  toast: $("#toast"),
  goalApply: $("#goalApplyBtn"),
  goalRun: $("#goalRunBtn"),
  goalCapital: $("#goalCapitalInput"),
  goalRisk: $("#goalRiskSelect"),
  goalText: $("#goalTextInput"),
  goalSummary: $("#goalSummary"),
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

const metricLabels = {
  total_return: "번 돈 비율",
  annualized_return: "1년으로 보면",
  sharpe: "수익 대비 안정감",
  sortino: "손실 방어력",
  calmar: "손실 대비 수익",
  max_drawdown: "가장 많이 빠진 때",
  trade_count: "주문 횟수",
  fees_paid: "거래 비용",
  turnover: "사고판 총액",
};

async function init() {
  wireEvents();
  await loadBootstrap();
}

function wireEvents() {
  elements.refresh.addEventListener("click", loadBootstrap);
  elements.beginnerMode.addEventListener("change", toggleBeginnerMode);
  elements.starter.addEventListener("click", applySelectedStarterProfile);
  elements.goalApply.addEventListener("click", applyGoalPlan);
  elements.goalRun.addEventListener("click", runGoalAutoTrading);
  elements.starterCompare.addEventListener("click", async () => {
    applySelectedStarterProfile();
    await runCompare();
  });
  elements.run.addEventListener("click", runBacktest);
  elements.compare.addEventListener("click", runCompare);
  elements.compareAll.addEventListener("click", selectAllCompareStrategies);
  elements.compareDefault.addEventListener("click", selectDefaultCompareStrategies);
  elements.compareList.addEventListener("change", updateCompareSelectionNote);
  elements.autoStart.addEventListener("click", startAutoTrading);
  elements.autoStop.addEventListener("click", stopAutoTrading);
  elements.autoTick.addEventListener("click", tickAutoTrading);
  elements.autoReset.addEventListener("click", resetAutoTrading);
  elements.tradeUniverse.addEventListener("change", () => {
    setPreset(elements.tradeUniverse.value, { updateSymbols: true });
  });
  elements.autoUniverse?.addEventListener("change", () => {
    renderTrendSymbolOptions();
    queueAutoStatusLoad();
  });
  elements.symbolChecks?.addEventListener("change", () => {
    syncManualSymbolSelection();
    renderTrendSymbolOptions();
    queueAutoStatusLoad();
  });
  elements.holdingsPanel.addEventListener("click", (event) => {
    const row = event.target.closest("[data-symbol]");
    if (!row) return;
    setTradingSymbol(row.dataset.symbol);
    if (app.autoStatus) {
      renderHoldingsPanel(app.autoStatus.symbolPerformance || []);
      renderSelectedSymbolProfit(app.autoStatus);
    }
  });
  elements.trendRefresh.addEventListener("click", async () => {
    await loadAutoStatus(true);
    showToast("선택 종목 손익을 갱신했습니다");
  });
  elements.tradeSymbol.addEventListener("change", () => {
    setTradingSymbol(elements.tradeSymbol.value);
    loadAutoStatus(false);
  });
  elements.trendSymbolSelect.addEventListener("change", () => {
    setTradingSymbol(elements.trendSymbolSelect.value);
    loadAutoStatus(false);
  });
  elements.autoAssetCards.addEventListener("click", (event) => {
    const button = event.target.closest(".asset-card[data-symbol]");
    if (!button) return;
    setTradingSymbol(button.dataset.symbol);
    loadAutoStatus(false);
  });
  elements.paperPlan.addEventListener("click", runPaperPlan);
  elements.strategy.addEventListener("change", renderParams);
  elements.config.addEventListener("change", syncConfigMode);
  elements.symbols.addEventListener("input", () => {
    updateCompareSelectionNote();
    renderTrendSymbolOptions();
    queueAutoStatusLoad();
  });
  elements.goalCapital.addEventListener("input", queueAutoStatusLoad);

  $("#marketPreset").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-preset]");
    if (!button) return;
    setPreset(button.dataset.preset, { updateSymbols: true });
  });

  $("#sourceSelect").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-source]");
    if (!button) return;
    if (button.disabled) {
      showToast("이 가격 자료 기능은 아직 설치되지 않아 연습용 자료를 사용합니다.", true);
      setSource("synthetic", { silent: true });
      return;
    }
    setSource(button.dataset.source);
  });

  $("#resultTabs").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-tab]");
    if (!button) return;
    setActive("#resultTabs button", button);
    app.activeTab = button.dataset.tab;
    $$(".tab-panel").forEach((panel) => panel.classList.remove("active"));
    $(`#tab-${app.activeTab}`).classList.add("active");
    if (app.activeTab === "backtest" || app.activeTab === "compare") scheduleChartRedraw();
    if (app.activeTab === "auto") {
      loadAutoStatus(false);
    }
  });
}

async function loadBootstrap() {
  setStatus("대시보드 동기화 중");
  const data = await request("/api/bootstrap");
  app.bootstrap = data;
  normalizeStockOnlyControls();
  renderStrategies();
  renderStarterProfiles();
  renderCompareChoices();
  renderSourceAvailability();
  setSource(app.source, { silent: true, syncPreset: false });
  setPreset("toss_stocks", { updateSymbols: true });
  renderRiskDefaults();
  renderOperations();
  renderConfigs();
  renderReports(data.reports || []);
  toggleBeginnerMode();
  renderEmptyState();
  renderTrendSymbolOptions();
  await loadAutoStatus(false);
  setStatus("준비 완료");
}

async function applyGoalPlan() {
  await withBusy(elements.goalApply, "정리 중", async () => {
    const data = await requestGoalPlan();
    applyPlan(data.plan);
    showToast("목표에 맞춘 자동 설정을 적용했습니다");
    setStatus("목표 기반 설정 완료");
  });
}

async function runGoalAutoTrading() {
  await withBusy(elements.goalRun, "실행 중", async () => {
    setStatus("목표 해석 및 자동매매 준비 중");
    const data = await requestGoalPlan();
    applyPlan(data.plan);
    const status = await request("/api/auto/start", {
      method: "POST",
      body: JSON.stringify(planToAutoPayload(data.plan)),
    });
    renderAutoStatus(status);
    switchTab("auto");
    showToast("목표에 맞춰 모의 자동매매를 시작했습니다");
    setStatus("목표 자동매매 실행 중");
  });
}

function requestGoalPlan() {
  return request("/api/goal-plan", {
    method: "POST",
    body: JSON.stringify({
      capital: Number(elements.goalCapital.value || 0),
      riskLevel: elements.goalRisk.value,
      goal: elements.goalText.value,
      market: "auto",
      source: app.source,
    }),
  });
}

function planToAutoPayload(plan) {
  const symbols = effectiveTradingSymbols(plan.symbols || []);
  return {
    source: plan.source,
    symbols,
    initialCapital: plan.initialCapital,
    rows: plan.rows,
    topK: clamp(Number(elements.autoTopK?.value || plan.topK || 4), 1, Math.max(1, symbols.length)),
    intervalSeconds: plan.intervalSeconds,
    feeBps: plan.feeBps,
    slippageBps: plan.slippageBps,
    useNews: plan.source !== "synthetic" && plan.source !== "csv",
    risk: plan.risk,
  };
}

function applyPlan(plan) {
  if (!plan) return;
  setSource(plan.source || "synthetic", { silent: true, syncPreset: false });
  elements.symbols.value = (plan.symbols || []).join(", ");
  syncPresetButtonToSymbols(selectedSymbols());
  elements.strategy.value = plan.strategy || elements.strategy.value;
  $("#capitalInput").value = plan.initialCapital ?? Number(elements.goalCapital.value || 500);
  $("#rowsInput").value = plan.rows ?? 360;
  $("#feeInput").value = plan.feeBps ?? 8;
  $("#slippageInput").value = plan.slippageBps ?? 4;
  if (elements.autoTopK) elements.autoTopK.value = plan.topK ?? 4;
  if (elements.autoInterval) elements.autoInterval.value = plan.intervalSeconds ?? 5;
  for (const [key, selector] of Object.entries(riskMap)) {
    if (plan.risk?.[key] !== undefined) $(selector).value = plan.risk[key];
  }
  $("#riskAllowShort").checked = Boolean(plan.risk?.allow_short);
  checkCompareStrategies(plan.compareStrategies || app.bootstrap?.defaultCompareStrategies || []);
  renderManualSymbolChecks(plan.symbols || []);
  renderParams();
  updateCompareSelectionNote();
  renderTrendSymbolOptions(plan.symbols || []);
  setTradingSymbol(selectedTradingSymbol((plan.symbols || [])[0]));
  queueAutoStatusLoad();
  if (elements.goalSummary) {
    const guardrail = (plan.guardrails || [])[0] || "모의 자동연습으로 먼저 검증합니다.";
    elements.goalSummary.textContent = `${plan.label}: ${plan.summary} ${guardrail}`;
  }
}

function normalizeStockOnlyControls() {
  const ensureOption = (select, value, label) => {
    if (!select || select.querySelector(`option[value="${value}"]`)) return;
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.prepend(option);
  };
  ensureOption(elements.tradeUniverse, "toss_stocks", "토스 주식 자동선정");
  elements.tradeUniverse?.querySelector('option[value="crypto"]')?.remove();
  $$('#marketPreset button[data-preset="crypto"], #marketPreset button[data-preset="all_crypto"], #sourceSelect button[data-source="ccxt"]').forEach((item) => {
    item.remove();
  });
  if (elements.tradeUniverse) {
    elements.tradeUniverse.value = "toss_stocks";
  }
}

function renderStrategies() {
  elements.strategy.innerHTML = "";
  const fragment = document.createDocumentFragment();
  for (const strategy of app.bootstrap.strategies) {
    const option = document.createElement("option");
    option.value = strategy.name;
    option.textContent = strategy.label || strategy.name;
    option.title = strategy.plainSummary || strategy.description || strategy.name;
    fragment.append(option);
  }
  elements.strategy.append(fragment);
  elements.strategy.value = "adaptive_momentum";
  renderParams();
}

function renderStarterProfiles() {
  elements.starterProfile.innerHTML = "";
  const fragment = document.createDocumentFragment();
  for (const profile of app.bootstrap.starterProfiles || []) {
    const option = document.createElement("option");
    option.value = profile.id;
    option.textContent = profile.label;
    fragment.append(option);
  }
  elements.starterProfile.append(fragment);
}

function renderCompareChoices() {
  const defaults = new Set(app.bootstrap.defaultCompareStrategies || []);
  elements.compareList.innerHTML = "";
  const fragment = document.createDocumentFragment();
  for (const strategy of app.bootstrap.strategies) {
    const label = document.createElement("label");
    label.className = "strategy-check";
    label.innerHTML = `
      <input type="checkbox" value="${escapeHtml(strategy.name)}" ${defaults.has(strategy.name) ? "checked" : ""}>
      <span>${escapeHtml(strategy.label || strategy.name)}<small>${escapeHtml(strategy.plainSummary || "정해진 규칙으로 사고파는 방법")}</small></span>
    `;
    fragment.append(label);
  }
  elements.compareList.append(fragment);
  updateCompareSelectionNote();
}

function renderOperations() {
  if (!elements.opsStrip) return;
  const rows = app.bootstrap?.operations || [];
  elements.opsStrip.innerHTML = rows
    .map(
      (item) =>
        `<div class="ops-chip ${escapeHtml(item.status)}"><strong>${escapeHtml(item.name)}</strong><span>${escapeHtml(item.plain)}</span></div>`
    )
    .join("");
}

function renderSourceAvailability() {
  const statusMap = app.bootstrap?.dataSourceStatus || {};
  $$("#sourceSelect button[data-source]").forEach((button) => {
    const source = button.dataset.source;
    const status = statusMap[source];
    const unavailable = status && status.available === false;
    button.disabled = unavailable;
    button.classList.toggle("unavailable", unavailable);
    button.title = unavailable ? `${status.label} 기능은 아직 설치되지 않았습니다. 연습용 자료를 사용하세요.` : status?.note || "";
  });
  if (statusMap[app.source]?.available === false) {
    setSource("synthetic", { silent: true });
  }
  updateSourceHelp();
}

function updateSourceHelp() {
  if (!elements.sourceHelp) return;
  const status = app.bootstrap?.dataSourceStatus?.[app.source];
  elements.sourceHelp.textContent = status?.note || "연습용 가격 자료로 안전하게 시작합니다.";
}

function renderParams() {
  const strategy = selectedStrategy();
  elements.strategyHelp.textContent = strategy?.plainSummary || strategy?.description || "";
  elements.paramGrid.innerHTML = "";
  const fragment = document.createDocumentFragment();
  for (const param of strategy?.params || []) {
    const label = document.createElement("label");
    label.textContent = friendlyParam(param.name);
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
    fragment.append(label);
  }
  elements.paramGrid.append(fragment);
}

function toggleBeginnerMode() {
  app.beginnerMode = elements.beginnerMode.checked;
  document.body.classList.toggle("beginner-mode", app.beginnerMode);
}

function applySelectedStarterProfile() {
  const profiles = app.bootstrap?.starterProfiles || [];
  const profile = profiles.find((item) => item.id === elements.starterProfile.value) || profiles[0];
  if (!profile) return;
  setSource(profile.source || "synthetic");
  const isEquity = (profile.symbols || []).some((symbol) => !symbol.includes("/"));
  setPreset(profile.id === "toss_stock_auto" ? "toss_stocks" : isEquity ? "equity" : "toss_stocks");
  elements.symbols.value = (profile.symbols || []).join(", ");
  elements.strategy.value = profile.strategy || "adaptive_momentum";
  $("#capitalInput").value = profile.initialCapital ?? 1000;
  $("#rowsInput").value = profile.rows ?? 500;
  $("#feeInput").value = profile.feeBps ?? 10;
  $("#slippageInput").value = profile.slippageBps ?? 5;
  renderParams();
  checkCompareStrategies(profile.compareStrategies || app.bootstrap.defaultCompareStrategies || []);
  renderManualSymbolChecks(profile.symbols || []);
  renderTrendSymbolOptions(profile.symbols || []);
  queueAutoStatusLoad();
  showToast("추천값을 적용했습니다");
  setStatus("추천값 적용 완료");
}

function setSource(source, options = {}) {
  const status = app.bootstrap?.dataSourceStatus?.[source];
  const safeSource = status && status.available === false ? "synthetic" : source;
  app.source = safeSource;
  const button = $(`#sourceSelect button[data-source="${safeSource}"]`);
  if (button) setActive("#sourceSelect button", button);
  $(".csv-field").classList.toggle("hidden", app.source !== "csv");
  if (options.syncPreset !== false) {
    syncPresetForSource(safeSource, { silent: options.silent });
  }
  updateSourceHelp();
  if (safeSource !== source && !options.silent) {
    showToast("선택한 가격 자료 기능이 아직 설치되지 않아 연습용 자료로 바꿨습니다.", true);
  }
  updateCompareSelectionNote();
  queueAutoStatusLoad();
}

function setPreset(preset, options = {}) {
  app.preset = preset;
  const button = $(`#marketPreset button[data-preset="${preset}"]`);
  if (button) setActive("#marketPreset button", button);
  if (elements.tradeUniverse && elements.tradeUniverse.querySelector(`option[value="${preset}"]`)) {
    elements.tradeUniverse.value = preset;
  }
  if (options.updateSymbols) {
    const symbols = app.bootstrap?.presets?.[preset] || [];
    elements.symbols.value = symbols.join(", ");
    app.trendSymbol = symbols[0] || "";
    renderManualSymbolChecks(symbols);
    updateCompareSelectionNote();
    renderTrendSymbolOptions(symbols);
    queueAutoStatusLoad();
  }
}

function syncPresetButtonToSymbols(symbols = selectedSymbols()) {
  const normalized = symbols.map((symbol) => symbol.toUpperCase());
  const match = Object.entries(app.bootstrap?.presets || {}).find(([, presetSymbols]) => {
    const preset = presetSymbols.map((symbol) => symbol.toUpperCase());
    return preset.length === normalized.length && preset.every((symbol, index) => symbol === normalized[index]);
  });
  if (match) {
    setPreset(match[0]);
    return;
  }
  app.preset = "custom";
  $$("#marketPreset button").forEach((button) => button.classList.remove("active"));
}

function syncPresetForSource(source, options = {}) {
  const preset = source === "auto" ? "toss_stocks" : source === "yahoo" ? "all_yahoo" : source === "ccxt" ? "toss_stocks" : "";
  if (!preset) return;
  const symbols = selectedSymbols();
  const hasCrypto = symbols.some((symbol) => symbol.includes("/"));
  const hasEquity = symbols.some((symbol) => !symbol.includes("/"));
  const wantsEquity = preset !== "crypto" && preset !== "all_crypto";
  const shouldReplace =
    !symbols.length ||
    (wantsEquity && (hasCrypto || !hasEquity)) ||
    (!wantsEquity && (hasEquity || !hasCrypto));
  if (shouldReplace) {
    setPreset(preset, { updateSymbols: true });
    if (!options.silent) {
      showToast(wantsEquity ? "주식/ETF 전체 대표 종목으로 바꿨습니다" : "코인 전체 대표 거래쌍으로 바꿨습니다");
    }
  } else {
    syncPresetButtonToSymbols(symbols);
  }
}

function checkCompareStrategies(names) {
  const selected = new Set(names);
  $$("#compareStrategyList input").forEach((input) => {
    input.checked = selected.has(input.value);
  });
  updateCompareSelectionNote();
}

function selectAllCompareStrategies() {
  checkCompareStrategies((app.bootstrap?.strategies || []).map((strategy) => strategy.name));
  showToast("모든 매매 방법을 비교 대상으로 선택했습니다");
}

function selectDefaultCompareStrategies() {
  checkCompareStrategies(app.bootstrap?.defaultCompareStrategies || []);
  showToast("추천 매매 방법만 선택했습니다");
}

function updateCompareSelectionNote() {
  const checked = $$("#compareStrategyList input:checked").length;
  const total = $$("#compareStrategyList input").length;
  const fallback = app.bootstrap?.defaultCompareStrategies?.length || 0;
  const selected = selectedSymbols();
  const methodText = checked ? `${checked}/${total}개 선택` : `추천 ${fallback}개 사용`;
  if (elements.compareCount) {
    elements.compareCount.textContent = methodText;
  }
  if (!elements.compareBasis) return;
  const targetText = selected.length ? `종목 ${selected.length}개를` : "입력한 종목을";
  elements.compareBasis.textContent = `${targetText} 같은 기간과 시작 돈으로 함께 굴려 비교합니다.`;
  elements.compareBasis.title = `${methodText} · ${selectedSymbolSummary(Number.POSITIVE_INFINITY)} 전체를 한 바구니처럼 비교합니다.`;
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
  elements.config.innerHTML = '<option value="">직접 고르기</option>';
  const fragment = document.createDocumentFragment();
  for (const path of app.bootstrap.configs || []) {
    const option = document.createElement("option");
    option.value = path;
    option.textContent = path;
    fragment.append(option);
  }
  elements.config.append(fragment);
  elements.config.value = current;
}

function renderReports(reports) {
  elements.reports.innerHTML = "";
  if (!reports.length) {
    elements.reports.innerHTML = `<tr><td colspan="6">저장된 기록 없음</td></tr>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const report of reports) {
    const isReadiness = report.strategy === "auto_readiness";
    const isValidationGate = ["forward_validation_gate", "validation_campaign"].includes(report.strategy);
    const primaryMetric = report.progress_label
      || (isReadiness ? `${formatInteger(report.validation_score)}/100` : formatMoney(report.final_equity));
    const secondaryMetric = report.order_progress_label
      || (isValidationGate ? formatInteger(report.total_return) : formatSignedPct(report.total_return));
    const detail = report.status_detail || report.validation_verdict || "";
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${escapeHtml(report.path)}</td>
      <td>${escapeHtml(displayStrategyName(report.strategy || ""))}</td>
      <td title="${escapeHtml(detail)}">${escapeHtml(primaryMetric)}</td>
      <td class="${isValidationGate ? "" : classFor(report.total_return)}" title="${escapeHtml(detail)}">${escapeHtml(secondaryMetric)}</td>
      <td class="negative">${formatLossPct(report.max_drawdown)}</td>
      <td>${reportValidationBadge(report)}</td>
    `;
    fragment.append(row);
  }
  elements.reports.append(fragment);
}

function reportValidationBadge(report) {
  const score = report.validation_score ?? report.validationScore;
  const ready = report.ready_for_live ?? report.readyForLive;
  if (score === undefined || score === null) {
    return `<span class="badge">검증 없음</span>`;
  }
  const label = ready ? "검토 가능" : "보류";
  const tone = ready ? "validation-pass" : "validation-hold";
  return `<span class="badge ${tone}" title="${escapeHtml(report.validation_verdict || "")}">${label} ${formatInteger(score)}</span>`;
}

function renderEmptyState() {
  renderResultOverview();
  renderResultInfographics();
  elements.resultGuide.innerHTML = `
    <div class="guide-card">
      <strong>처음이라면 여러 방법 비교부터</strong>
      <span>왼쪽에서 매매 방법을 고르고 과거 데이터 시험을 누르거나, 돈 지키기 설정에서 여러 방법을 비교해보세요.</span>
    </div>
  `;
  elements.metrics.innerHTML = `
    <div class="metric ghost-metric"><span>대기</span><strong>매매 방법을 시험하세요</strong></div>
    <div class="metric ghost-metric"><span>비교</span><strong>선택한 방법 비교</strong></div>
  `;
  elements.trades.innerHTML = `<tr><td colspan="6">아직 사고판 기록 없음</td></tr>`;
  elements.paper.innerHTML = `<tr><td colspan="5">모의 주문 없음</td></tr>`;
  elements.compareBody.innerHTML = `<tr><td colspan="8">비교 결과 없음</td></tr>`;
  elements.autoCandidates.innerHTML = `<tr><td colspan="8">자동 연습 분석 대기 중</td></tr>`;
  elements.autoTrades.innerHTML = `<tr><td colspan="6">모의 주문 없음</td></tr>`;
  elements.portfolioBrief.innerHTML = "";
  elements.holdingsPanel.innerHTML = "";
  elements.recentTradesPanel.innerHTML = "";
  elements.autoAssetCards.innerHTML = "";
  elements.compareSummary.innerHTML = "";
  drawEquity([]);
  drawCompare([]);
  drawPositionChart(null);
}

async function runBacktest() {
  await withBusy(elements.run, "실행 중", async () => {
    setStatus("과거 자료로 시험 중");
    const data = await request("/api/backtest", {
      method: "POST",
      body: JSON.stringify(buildPayload()),
    });
    renderBacktest(data.result);
    renderReports(data.availableReports || []);
    showToast("과거 데이터 시험 완료");
    setStatus(`${displayStrategyName(data.result.strategy)} 완료`);
  });
}

async function runCompare() {
  await withBusy(elements.compare, "비교 중", async () => {
    const strategies = selectedCompareStrategies();
    setStatus(`${strategies.length}개 매매 방법 비교 중`);
    const payload = buildPayload();
    payload.compareStrategies = strategies;
    const data = await request("/api/compare", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderCompare(data);
    switchTab("compare");
    if ((data.rows || []).length) {
      const leader = data.leader?.label || data.leader?.strategy || "추천 후보";
      showToast(`${leader} 방법이 가장 균형 잡힌 후보입니다`);
    } else {
      showToast(data.notice || "비교 결과를 만들지 못했습니다. 종목과 가격 자료를 확인해주세요.", true);
    }
    setStatus("방법 비교 완료");
  });
}

async function runPaperPlan() {
  await withBusy(elements.paperPlan, "계산 중", async () => {
    setStatus("모의 주문 계산 중");
    const payload = buildPayload();
    payload.saveLedger = elements.saveLedger.checked;
    const data = await request("/api/paper-plan", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderPaperOrders(data.orders || [], data);
    switchTab("paper");
    if ((data.orders || []).length) {
      showToast(data.saved ? `연습 기록 저장: ${data.ledger}` : "모의 주문 계산 완료");
    } else {
      showToast(data.message || "지금 조건에서는 새 모의 주문이 없습니다");
    }
    setStatus("모의 주문 대기 중");
  });
}

async function loadAutoStatus(showErrors = true) {
  try {
    const data = await request("/api/auto/status");
    renderAutoStatus(data);
  } catch (error) {
    if (showErrors) showToast(error.message, true);
  }
}

async function startAutoTrading() {
  await withBusy(elements.autoStart, "시작 중", async () => {
    const data = await request("/api/auto/start", {
      method: "POST",
      body: JSON.stringify(buildAutoPayload()),
    });
    renderAutoStatus(data);
    switchTab("auto");
    showToast("실제 돈 없이 자동 연습을 시작했습니다");
    setStatus("자동 연습 실행 중");
  });
}

async function stopAutoTrading() {
  await withBusy(elements.autoStop, "정지 중", async () => {
    const data = await request("/api/auto/stop", {
      method: "POST",
      body: JSON.stringify({ emergency: true }),
    });
    renderAutoStatus(data);
    switchTab("auto");
    showToast("자동 연습을 긴급 정지했습니다");
    setStatus("자동 연습 정지");
  });
}

async function tickAutoTrading() {
  await withBusy(elements.autoTick, "분석 중", async () => {
    const data = await request("/api/auto/tick", {
      method: "POST",
      body: JSON.stringify(buildAutoPayload()),
    });
    renderAutoStatus(data);
    switchTab("auto");
    showToast("지금 기준 확인을 완료했습니다");
  });
}

async function resetAutoTrading() {
  await withBusy(elements.autoReset, "초기화 중", async () => {
    const data = await request("/api/auto/reset", {
      method: "POST",
      body: JSON.stringify(buildAutoPayload()),
    });
    renderAutoStatus(data);
    switchTab("auto");
    showToast("자동 연습 기록을 비웠습니다");
  });
}

function buildAutoPayload() {
  const payload = buildPayload();
  const symbols = effectiveTradingSymbols(payload.symbols);
  payload.symbols = symbols;
  payload.topK = clamp(Number(elements.autoTopK.value || 4), 1, Math.max(1, symbols.length));
  payload.intervalSeconds = Number(elements.autoInterval.value || 5);
  payload.useNews = payload.source !== "synthetic" && payload.source !== "csv";
  return payload;
}

function renderAutoStatus(data) {
  app.autoStatus = data;
  if (data.config?.symbols?.[0] && (data.running || !app.trendSymbol)) {
    app.trendSymbol = data.config.symbols[0];
  }
  renderTrendSymbolOptions(
    (data.symbolPerformance || []).map((item) => item.symbol),
    [
      ...(data.config?.symbols || []),
      ...(data.candidates || []).map((item) => item.symbol),
    ]
  );
  renderAutoStatusCard(data);
  renderPortfolioBrief(data);
  renderHoldingsPanel(data.symbolPerformance || []);
  renderRecentTradesPanel(data.trades || []);
  renderSelectedSymbolProfit(data);
  renderAutoAssets(data);
  renderAutoCandidates(data.candidates || [], data);
  renderAutoTrades(data.trades || []);
}

function renderAutoStatusCard(data) {
  const state = data.emergencyStop ? "긴급 정지" : data.running ? "자동 연습 중" : "대기 중";
  const lastRun = data.lastRunAt ? ` · 최근 확인 ${formatTime(data.lastRunAt)}` : "";
  const nextRun = data.nextRunAt ? ` · 다음 확인 ${formatTime(data.nextRunAt)}` : "";
  const symbols = data.config?.symbols?.length ? data.config.symbols.join(", ") : "입력한 종목";
  const lastNote = data.lastNote ? `<small>${escapeHtml(data.lastNote)}</small>` : "";
  const healthText = data.health?.ok
    ? "시스템 점검 정상"
    : `점검 필요: ${escapeHtml((data.health?.checks || []).find((check) => !check.ok)?.message || "확인 필요")}`;
  const readiness = data.readiness || {};
  const readinessReady = Boolean(readiness.readyForLive);
  const readinessBlocker = (readiness.checks || []).find((check) => check.severity === "blocker" && !check.passed);
  const readinessText = readinessReady
    ? `실거래 게이트 통과 · ${formatInteger(readiness.score)}/100`
    : `실거래 보류 · ${formatInteger(readiness.score || 0)}/100 · ${escapeHtml(readinessBlocker?.label || "조건 확인 중")}`;
  elements.autoStatus.classList.toggle("danger-state", Boolean(data.emergencyStop));
  elements.autoStatus.classList.toggle("stopped", !data.running && !data.emergencyStop);
  elements.autoStatus.classList.toggle("readiness-ready", readinessReady);
  elements.autoStatus.innerHTML = `
    <span>자동 연습 상태</span>
    <strong>${state}</strong>
    <small class="live-line"><i></i>실시간 갱신 중 · ${data.config?.intervalSeconds || 5}초 주기</small>
    <small>총 손익 ${formatSignedMoney(data.totalProfit)} · ${data.cycleCount || 0}회 확인${lastRun}${nextRun}</small>
    <small>살펴보는 종목 ${escapeHtml(symbols)}</small>
    <small class="readiness-line ${readinessReady ? "ready" : "hold"}">${readinessText}</small>
    <small>${healthText}</small>
    ${lastNote}
  `;
  if (data.config) {
    elements.autoInterval.value = data.config.intervalSeconds || elements.autoInterval.value;
    const configTopK = Number(data.config.topK || 0);
    elements.autoTopK.value = configTopK > 1 ? configTopK : elements.autoTopK.value || 3;
  }
}

function renderPortfolioBrief(data) {
  const initialCapital = Number(data.initialCapital || data.config?.initialCapital || 0);
  const equity = Number(data.equity || 0);
  const rows = data.symbolPerformance || [];
  const totalProfit = Number(data.totalProfit ?? (initialCapital ? equity - initialCapital : 0));
  const totalProfitPct = Number(data.totalProfitPct ?? (initialCapital ? totalProfit / initialCapital : 0));
  const ranked = rows.slice().sort((a, b) => Number(b.totalProfit || 0) - Number(a.totalProfit || 0));
  const best = ranked[0];
  const worst = rows.slice().sort((a, b) => Number(a.totalProfit || 0) - Number(b.totalProfit || 0))[0];
  const signal = data.signalSummary || {};
  const signalScore = Number(signal.score || 0);
  const technicalScore = Number(signal.technicalScore || 0);
  const newsScore = Number(signal.newsScore ?? 50);
  const newsTone = signal.newsTone || "중립";
  const headline = signal.headline ? compactText(signal.headline, 58) : "최근 뉴스 신호는 중립입니다.";
  const regime = data.marketRegime || {};
  const regimeLabel = regime.label || "unknown";
  const exposure = Number(regime.exposureScale ?? regime.exposure_scale ?? 0);
  const regimeTone = regime.riskOn || regime.risk_on ? "positive" : "negative";
  const readiness = data.readiness || {};
  const readinessReady = Boolean(readiness.readyForLive);
  const readinessTone = readinessReady ? "positive" : "negative";
  const readinessLabel = readinessReady ? "검토 가능" : "보류";
  const readinessVerdict = compactText(readiness.verdict || "실거래 준비도 점검 중", 64);
  const symbolProfit = best
    ? `${best.symbol} ${formatSignedMoney(best.totalProfit)}`
    : "종목 수익 대기";
  const symbolDetail = best && worst && best.symbol !== worst.symbol
    ? `최저 ${worst.symbol} ${formatSignedMoney(worst.totalProfit)}`
    : best
      ? `평가 ${formatMoney(best.value)}`
      : "자동 연습 후 표시";
  elements.portfolioBrief.innerHTML = `
    <div class="portfolio-tile hero ${classFor(totalProfit)}">
      <span>총 수익</span>
      <strong>${formatSignedMoney(totalProfit)}</strong>
      <small>${formatSignedPct(totalProfitPct)} · 평가 ${formatMoney(equity)}</small>
    </div>
    <div class="portfolio-tile ${best ? classFor(best.totalProfit) : ""}">
      <span>종목별 수익</span>
      <strong>${escapeHtml(symbolProfit)}</strong>
      <small>${escapeHtml(symbolDetail)}</small>
    </div>
    <div class="portfolio-tile ${classFor(signalScore - 50)}">
      <span>기술·통계 신호</span>
      <strong>${escapeHtml(signal.label || "신호 대기")}</strong>
      <small>종합 ${formatNumber(signalScore, 1)} · 기술 ${formatNumber(technicalScore, 1)}</small>
    </div>
    <div class="portfolio-tile ${classFor(newsScore - 50)}">
      <span>뉴스 반영</span>
      <strong>${escapeHtml(newsTone)} ${formatNumber(newsScore, 0)}</strong>
      <small>${escapeHtml(headline)}</small>
    </div>
    <div class="portfolio-tile ${regimeTone}">
      <span>장세 게이트</span>
      <strong>${escapeHtml(regimeLabel)}</strong>
      <small>노출 ${formatPct(exposure)} · ${escapeHtml(regime.reason || "시장 상태 확인 중")}</small>
    </div>
    <div class="portfolio-tile ${readinessTone}">
      <span>실거래 준비도</span>
      <strong>${readinessLabel} ${formatInteger(readiness.score || 0)}</strong>
      <small>${escapeHtml(readinessVerdict)}</small>
    </div>
  `;
}

function renderHoldingsPanel(performanceRows) {
  const rows = performanceRows
    .slice()
    .sort((a, b) => Math.abs(Number(b.totalProfit || 0)) - Math.abs(Number(a.totalProfit || 0)));
  const selected = selectedTradingSymbol(rows[0]?.symbol);
  if (!rows.length) {
    elements.holdingsPanel.innerHTML = `
      <div class="holding-empty">
        <strong>종목별 손익 없음</strong>
        <span>목표 실행 후 매수/매도 기록이 생기면 종목별 수량, 마지막 매수/매도, 수익이 표시됩니다.</span>
      </div>
    `;
    return;
  }
  elements.holdingsPanel.innerHTML = `
    <div class="compact-section-head">
      <strong>종목별 손익</strong>
      <span>${rows.length}개 종목</span>
    </div>
    <div class="holding-grid">
      ${rows
        .map((row) => `
          <button class="holding-card ${row.symbol === selected ? "selected" : ""}" data-symbol="${escapeHtml(row.symbol)}" type="button" title="이 종목 차트 보기">
            <span class="holding-symbol">${logoImage(row.image, row.symbol)}<span><strong>${escapeHtml(row.symbol)}</strong><span>평가 ${formatMoney(row.value)}</span></span></span>
            <span class="holding-values">
              <strong class="${classFor(row.totalProfit)}">${formatSignedMoney(row.totalProfit)}</strong>
              <span>${formatSignedPct(row.totalProfitPct)}</span>
              <span>실현 ${formatSignedMoney(row.realizedProfit)} · 미실현 ${formatSignedMoney(row.unrealizedProfit)}</span>
            </span>
          </button>
        `)
        .join("")}
    </div>
  `;
}

function renderRecentTradesPanel(trades) {
  const rows = trades.slice().reverse().slice(0, 10);
  if (!rows.length) {
    elements.recentTradesPanel.innerHTML = `
      <div class="recent-trades-empty">
        <strong>최근 거래 없음</strong>
        <span>아직 자동으로 산/판 기록이 없습니다.</span>
      </div>
    `;
    return;
  }
  elements.recentTradesPanel.innerHTML = `
    <div class="compact-section-head">
      <strong>거래 내역</strong>
      <span>최근 ${rows.length}건</span>
    </div>
    <div class="simple-table-wrap">
      <table class="simple-table">
        <thead>
          <tr>
            <th>시간</th>
            <th>종목</th>
            <th>구분</th>
            <th>매매 종류</th>
            <th>수량</th>
            <th>가격</th>
            <th>금액</th>
          </tr>
        </thead>
        <tbody>
          ${rows
            .map((trade) => `
              <tr>
                <td>${formatTime(trade.timestamp)}</td>
                <td><span class="symbol-cell">${logoImage(trade.image, trade.symbol)}${escapeHtml(trade.symbol)}</span></td>
                <td>${friendlySide(trade.side)}</td>
                <td><span class="trade-kind">${friendlyTradeType(trade.tradeType || trade.reason, trade.side)}</span></td>
                <td>${formatNumber(trade.quantity, 6)}</td>
                <td>${formatMoney(trade.price)}</td>
                <td>${formatMoney(trade.notional)}</td>
              </tr>
            `)
            .join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderAutoAssets(data) {
  const selected = (data.candidates || []).filter((item) => item.targetWeight > 0).slice(0, 6);
  const rows = selected.length ? selected : (data.candidates || []).slice(0, 6);
  elements.autoAssetCards.innerHTML = "";
  if (!rows.length) {
    elements.autoAssetCards.innerHTML = `<div class="guide-card"><strong>아직 고른 종목 없음</strong><span>지금 확인을 누르면 후보 종목 이미지와 관심 점수가 표시됩니다.</span></div>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const item of rows) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "asset-card";
    card.dataset.symbol = item.symbol;
    card.innerHTML = `
      ${logoImage(item.image, item.symbol, item.symbol)}
      <div>
        <strong>${escapeHtml(item.symbol)}</strong>
        <span>점수 ${formatNumber(item.score, 1)} · 알파 ${formatNumber(item.alphaScore ?? 50, 1)} · 일관성 ${formatNumber(item.consistencyScore ?? 50, 1)}</span>
      </div>
    `;
    fragment.append(card);
  }
  elements.autoAssetCards.append(fragment);
}

function renderAutoCandidates(candidates, data = {}) {
  elements.autoCandidates.innerHTML = "";
  if (!candidates.length) {
    elements.autoCandidates.innerHTML = `<tr><td colspan="8">${escapeHtml(data.lastNote || "자동 연습 분석 대기 중")}</td></tr>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  candidates.forEach((item, index) => {
    const row = document.createElement("tr");
    row.className = item.targetWeight > 0 ? "leader-row" : "";
    row.innerHTML = `
      <td>${index + 1}</td>
      <td><span class="symbol-cell">${logoImage(item.image, item.symbol)}${escapeHtml(item.symbol)}</span></td>
      <td><div class="score-pill">${formatNumber(item.score, 1)}</div></td>
      <td>${formatPct(item.targetWeight)}</td>
      <td>${formatMoney(item.price)}</td>
      <td class="${classFor(item.momentum30d)}">${formatSignedPct(item.momentum30d)}</td>
      <td>${formatPct(item.volatility)}</td>
      <td>${escapeHtml(item.reason)}</td>
    `;
    fragment.append(row);
  });
  elements.autoCandidates.append(fragment);
}

function renderAutoTrades(trades) {
  elements.autoTrades.innerHTML = "";
  if (!trades.length) {
    elements.autoTrades.innerHTML = `<tr><td colspan="7">모의 주문 없음</td></tr>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const trade of trades.slice().reverse()) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${formatTime(trade.timestamp)}</td>
      <td><span class="symbol-cell">${logoImage(trade.image, trade.symbol)}${escapeHtml(trade.symbol)}</span></td>
      <td>${friendlySide(trade.side)}</td>
      <td><span class="trade-kind">${friendlyTradeType(trade.tradeType || trade.reason, trade.side)}</span></td>
      <td>${formatNumber(trade.quantity, 6)}</td>
      <td>${formatMoney(trade.price)}</td>
      <td>${formatMoney(trade.notional)}</td>
    `;
    fragment.append(row);
  }
  elements.autoTrades.append(fragment);
}

function renderSelectedSymbolProfit(data) {
  const symbol = selectedTradingSymbol(data.config?.symbols?.[0]);
  const rows = data.symbolPerformance || [];
  const row = rows.find((item) => item.symbol?.toUpperCase() === symbol.toUpperCase());
  const normalizedSymbol = symbol.toUpperCase();
  const symbolIsConfigured = (data.config?.symbols || []).some((item) => String(item).toUpperCase() === normalizedSymbol);
  const points = (data.cycles || [])
    .map((cycle) => {
      const snapshot = (cycle.symbols || []).find((item) => item.symbol?.toUpperCase() === normalizedSymbol);
      if (!snapshot && !symbolIsConfigured) return null;
      return {
        timestamp: cycle.timestamp,
        price: Number(snapshot?.price || row?.price || 0),
        avgPrice: Number(snapshot?.avgPrice || row?.avgPrice || 0),
        quantity: Number(snapshot?.quantity || row?.quantity || 0),
        value: Number(snapshot?.value || row?.value || 0),
        realizedProfit: Number(snapshot?.realizedProfit || row?.realizedProfit || 0),
        unrealizedProfit: Number(snapshot?.unrealizedProfit || row?.unrealizedProfit || 0),
        totalProfit: Number(snapshot?.totalProfit || row?.totalProfit || 0),
        totalProfitPct: Number(snapshot?.totalProfitPct || row?.totalProfitPct || 0),
      };
    })
    .filter(Boolean);

  if (!points.length && row) {
    points.push({
      timestamp: data.lastRunAt || new Date().toISOString(),
      price: Number(row.price || 0),
      avgPrice: Number(row.avgPrice || 0),
      quantity: Number(row.quantity || 0),
      value: Number(row.value || 0),
      realizedProfit: Number(row.realizedProfit || 0),
      unrealizedProfit: Number(row.unrealizedProfit || 0),
      totalProfit: Number(row.totalProfit || 0),
      totalProfitPct: Number(row.totalProfitPct || 0),
    });
  }

  elements.trendTitle.textContent = symbol || "종목 대기";
  if (!symbol) {
    elements.trendMeta.textContent = "매매할 종목을 먼저 선택하세요.";
    elements.trendStats.innerHTML = "";
    app.trend = null;
    drawPositionChart(null);
    return;
  }

  const quantity = Number(row?.quantity || 0);
  const value = Number(row?.value || 0);
  const price = Number(row?.price || points[points.length - 1]?.price || 0);
  const lastAvgPoint = [...points].reverse().find((point) => Number(point.avgPrice || 0) > 0);
  const avgPrice = Number(row?.avgPrice || lastAvgPoint?.avgPrice || 0);
  const realized = Number(row?.realizedProfit || 0);
  const unrealized = Number(row?.unrealizedProfit || points[points.length - 1]?.unrealizedProfit || 0);
  const total = Number(row?.totalProfit || points[points.length - 1]?.totalProfit || 0);
  const totalPct = Number(row?.totalProfitPct || 0);
  const pointText = points.length ? `${points.length}개 기록` : "기록 대기";
  app.trend = { symbol, points, row, currentPrice: price, avgPrice, totalProfit: total, totalProfitPct: totalPct };
  elements.trendMeta.textContent = row
    ? `현재가 ${formatMoney(price)} · ${pointText}`
    : `아직 포지션 없음 · 손익 ${formatSignedMoney(total)}`;
  elements.trendStats.innerHTML = `
    <div class="trend-stat"><span>보유 수량</span><strong>${formatNumber(quantity, 6)}</strong></div>
    <div class="trend-stat"><span>현재가</span><strong>${formatMoney(price)}</strong></div>
    <div class="trend-stat"><span>평균 단가</span><strong>${avgPrice ? formatMoney(avgPrice) : "-"}</strong></div>
    <div class="trend-stat"><span>평가 금액</span><strong>${formatMoney(value)}</strong></div>
    <div class="trend-stat"><span>총 손익</span><strong class="${classFor(total)}">${formatSignedMoney(total)} · ${formatSignedPct(totalPct)}</strong></div>
    <div class="trend-stat"><span>실현 손익</span><strong class="${classFor(realized)}">${formatSignedMoney(realized)}</strong></div>
  `;
  if (row && unrealized !== 0) {
    elements.trendStats.insertAdjacentHTML(
      "beforeend",
      `<div class="trend-notice">미실현 손익 ${formatSignedMoney(unrealized)}가 현재 총 손익에 포함되어 있습니다.</div>`
    );
  }
  drawPositionChart(app.trend);
}

function renderTrendSymbolOptions(prioritySymbols = [], fallbackSymbols = []) {
  const symbols = uniqueSymbols([
    ...prioritySymbols,
    ...fallbackSymbols,
    ...selectedSymbols(),
    ...(app.bootstrap?.presets?.toss_stocks || app.bootstrap?.presets?.all_yahoo || []).slice(0, 6),
  ]);
  const current = symbols.includes(app.trendSymbol) ? app.trendSymbol : symbols[0] || "";
  renderSymbolSelect(elements.tradeSymbol, symbols, current);
  renderSymbolSelect(elements.trendSymbolSelect, symbols, current);
  setTradingSymbol(current);
  if (!current) {
    elements.trendTitle.textContent = "종목 대기";
    elements.trendMeta.textContent = "추적할 종목이 없습니다.";
  }
}

function renderSymbolSelect(select, symbols, current) {
  if (!select) return;
  select.innerHTML = symbols
    .map((symbol) => `<option value="${escapeHtml(symbol)}">${escapeHtml(symbol)}</option>`)
    .join("");
  select.value = current;
}

function renderManualSymbolChecks(symbols = []) {
  if (!elements.symbolChecks) return;
  const stockList = stockOnlySymbols(symbols.length ? symbols : app.bootstrap?.presets?.[app.preset] || []);
  const shown = stockList.slice(0, 48);
  if (!shown.length) {
    elements.symbolChecks.innerHTML = `<span class="symbol-check-empty">선택 가능한 주식 후보가 없습니다.</span>`;
    return;
  }
  elements.symbolChecks.innerHTML = shown
    .map(
      (symbol) => `
        <label class="symbol-check">
          <input type="checkbox" value="${escapeHtml(symbol)}">
          <span>${escapeHtml(symbol)}</span>
        </label>
      `
    )
    .join("");
}

function checkedManualSymbols() {
  return stockOnlySymbols($$("#manualSymbolChecks input:checked").map((input) => input.value));
}

function effectiveTradingSymbols(fallbackSymbols = []) {
  const manual = checkedManualSymbols();
  const fallback = Array.isArray(fallbackSymbols) ? fallbackSymbols : String(fallbackSymbols || "").split(",");
  const base = manual.length ? manual : stockOnlySymbols(fallback.length ? fallback : selectedSymbols());
  return base.length ? base : stockOnlySymbols(app.bootstrap?.presets?.toss_stocks || []);
}

function syncManualSymbolSelection() {
  const checked = checkedManualSymbols();
  if (checked.length) {
    elements.symbols.value = checked.join(", ");
  } else if (elements.autoUniverse?.checked) {
    const symbols = stockOnlySymbols(app.bootstrap?.presets?.[app.preset] || selectedSymbols());
    elements.symbols.value = symbols.join(", ");
  }
  updateCompareSelectionNote();
}

function selectedTradingSymbol(fallback = "") {
  return String(
    elements.tradeSymbol?.value ||
      elements.trendSymbolSelect?.value ||
      app.trendSymbol ||
      fallback ||
      selectedSymbols()[0] ||
      ""
  ).trim();
}

function setTradingSymbol(symbol) {
  const value = String(symbol || "").trim();
  app.trendSymbol = value;
  if (elements.tradeSymbol) elements.tradeSymbol.value = value;
  if (elements.trendSymbolSelect) elements.trendSymbolSelect.value = value;
}

function uniqueSymbols(symbols) {
  const result = [];
  const seen = new Set();
  for (const symbol of symbols) {
    const value = String(symbol || "").trim();
    const key = value.toUpperCase();
    if (!value || seen.has(key)) continue;
    seen.add(key);
    result.push(value);
  }
  return result;
}

function stockOnlySymbols(symbols) {
  const list = Array.isArray(symbols) ? symbols : String(symbols || "").split(",");
  return uniqueSymbols(
    list
      .map((symbol) => String(symbol).trim().toUpperCase())
      .filter((symbol) => symbol && !symbol.includes("/") && !symbol.endsWith("USDT"))
  );
}

function queueAutoStatusLoad() {
  clearTimeout(statusLoadTimer);
  statusLoadTimer = setTimeout(() => loadAutoStatus(false), 450);
}

function drawPositionChart(chart) {
  const canvas = elements.trendCanvas;
  const ctx = prepareCanvas(canvas, 260);
  const width = canvas.clientWidth;
  const height = 260;
  drawGrid(ctx, width, height);
  const points = (chart?.points || []).filter((point) => Number(point.price || 0) > 0);
  if (!points.length) {
    drawEmptyText(ctx, "선택 종목 가격 차트 대기 중");
    return;
  }
  const prices = points.map((point) => Number(point.price || 0));
  const avgPrice = Number(chart?.avgPrice || points.find((point) => Number(point.avgPrice || 0) > 0)?.avgPrice || 0);
  const latest = points[points.length - 1];
  const currentPrice = Number(chart?.currentPrice || latest.price || 0);
  const profit = Number(chart?.totalProfit ?? latest.totalProfit ?? 0);
  const scaleValues = [...prices, currentPrice, avgPrice].filter((value) => value > 0);
  const min = Math.min(...scaleValues);
  const max = Math.max(...scaleValues);
  const padding = Math.max((max - min) * 0.18, max * 0.002, 1);
  const low = min - padding;
  const high = max + padding;
  const left = 18;
  const right = width - 72;
  const top = 18;
  const bottom = height - 48;
  const yFor = (value) => bottom - ((bottom - top) * (value - low)) / (high - low || 1);
  const xFor = (index) => left + ((right - left) * index) / Math.max(1, points.length - 1);
  const color = profit >= 0 ? "#db5252" : "#2563eb";
  const areaGradient = ctx.createLinearGradient(0, top, 0, bottom);
  areaGradient.addColorStop(0, profit >= 0 ? "rgba(219, 82, 82, 0.18)" : "rgba(37, 99, 235, 0.16)");
  areaGradient.addColorStop(1, "rgba(255, 255, 255, 0)");

  ctx.beginPath();
  points.forEach((point, index) => {
    const x = xFor(index);
    const y = yFor(Number(point.price || 0));
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.lineTo(right, bottom);
  ctx.lineTo(left, bottom);
  ctx.closePath();
  ctx.fillStyle = areaGradient;
  ctx.fill();

  ctx.strokeStyle = color;
  ctx.lineWidth = 3;
  ctx.beginPath();
  points.forEach((point, index) => {
    const x = xFor(index);
    const y = yFor(Number(point.price || 0));
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();

  if (avgPrice > 0) {
    const y = yFor(avgPrice);
    ctx.save();
    ctx.setLineDash([7, 6]);
    ctx.strokeStyle = "#b77717";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.moveTo(left, y);
    ctx.lineTo(right, y);
    ctx.stroke();
    ctx.restore();
    drawChartLabel(ctx, "평균", formatMoney(avgPrice), right + 8, y, "#8a5b12");
  }

  const currentY = yFor(currentPrice);
  ctx.save();
  ctx.setLineDash([3, 5]);
  ctx.strokeStyle = "rgba(51, 64, 80, 0.45)";
  ctx.beginPath();
  ctx.moveTo(left, currentY);
  ctx.lineTo(right, currentY);
  ctx.stroke();
  ctx.restore();

  const currentX = xFor(points.length - 1);
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.arc(currentX, currentY, 5, 0, Math.PI * 2);
  ctx.fill();
  drawChartLabel(ctx, "현재", formatMoney(currentPrice), right + 8, currentY, color);

  ctx.fillStyle = "#334050";
  ctx.fillText(formatMoney(high - padding), 18, 24);
  ctx.fillText(formatMoney(low + padding), left, bottom + 18);
  ctx.fillStyle = color;
  ctx.font = '700 13px "Pretendard", "Inter", "Segoe UI", "Apple SD Gothic Neo", "Noto Sans KR", Arial, sans-serif';
  ctx.fillText(`손익 ${formatSignedMoney(profit)}`, left, height - 10);
}

function drawChartLabel(ctx, label, value, x, y, color) {
  const safeY = clamp(y, 24, 238);
  ctx.fillStyle = color;
  ctx.font = '700 11px "Pretendard", "Inter", "Segoe UI", "Apple SD Gothic Neo", "Noto Sans KR", Arial, sans-serif';
  ctx.fillText(label, x, safeY - 3);
  ctx.font = '11px "Pretendard", "Inter", "Segoe UI", "Apple SD Gothic Neo", "Noto Sans KR", Arial, sans-serif';
  ctx.fillText(value, x, safeY + 11);
}

function buildPayload() {
  const configPath = elements.config.value;
  if (configPath) {
    return { configPath, compareStrategies: selectedCompareStrategies() };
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

function selectedCompareStrategies() {
  const checked = $$("#compareStrategyList input:checked").map((input) => input.value);
  return checked.length ? checked : app.bootstrap.defaultCompareStrategies;
}

function selectedSymbols() {
  return String(elements.symbols.value || "")
    .split(/[,\n]/)
    .map((symbol) => symbol.trim())
    .filter(Boolean);
}

function selectedSymbolSummary(limit = 4) {
  const symbols = selectedSymbols();
  if (!symbols.length) return "선택한 종목";
  const shown = symbols.slice(0, limit).join(", ");
  return symbols.length > limit ? `${shown} 외 ${symbols.length - limit}개` : shown;
}

function renderBacktest(result) {
  const metrics = result.metrics || {};
  const rows = [
    ["마지막 돈", formatMoney(result.finalEquity)],
    ["번 돈 비율", formatSignedPct(metrics.total_return), metrics.total_return],
    ["수익 대비 안정감", formatNumber(metrics.sharpe)],
    ["가장 많이 빠진 때", formatLossPct(metrics.max_drawdown), -metrics.max_drawdown],
    ["주문 횟수", formatInteger(result.tradeCount)],
    ["거래 비용", formatMoney(metrics.fees_paid)],
    ["사고판 총액", formatMoney(metrics.turnover)],
    ["돈 지키기 장치", result.riskReason || "정상"],
  ];
  const validation = result.validation || null;
  if (validation) {
    rows.push(["검증 점수", `${formatInteger(validation.score)}/100`, Number(validation.score || 0) - 70]);
    rows.push(["실거래 판정", validation.readyForLive ? "검토 가능" : "보류", validation.readyForLive ? 1 : -1]);
  }
  const robustness = result.robustness || null;
  if (robustness) {
    rows.push(["Robustness", `${formatInteger(robustness.score)}/100`, Number(robustness.score || 0) - 70]);
    rows.push(["Paper gate", robustness.readyForRobustPaper ? "Pass" : "Hold", robustness.readyForRobustPaper ? 1 : -1]);
    rows.push(["Benchmark edge", robustness.edgeConfirmed ? "Confirmed" : "Weak", robustness.edgeConfirmed ? 1 : -1]);
  }
  renderResultOverview(result);
  renderResultInfographics(result);
  elements.metrics.innerHTML = "";
  const fragment = document.createDocumentFragment();
  for (const [label, value, score] of rows) {
    const metric = document.createElement("div");
    metric.className = "metric pop-in";
    metric.innerHTML = `<span>${label}</span><strong class="${score === undefined ? "" : classFor(score)}">${value}</strong>`;
    fragment.append(metric);
  }
  elements.metrics.append(fragment);
  app.equityCurve = result.equityCurve || [];
  renderResultGuide(result);
  drawEquity(app.equityCurve);
  renderTrades(result.trades || []);
  switchTab("backtest");
}

function renderResultOverview(result = null) {
  const start = Number(result?.initialCapital || $("#capitalInput").value || 0);
  const final = Number(result?.finalEquity || start || 0);
  const metrics = result?.metrics || {};
  const totalReturn = Number(metrics.total_return || 0);
  const profit = final - start;
  const tradeCount = Number(result?.tradeCount || 0);
  const rows = [
    ["현재 돈", formatMoney(final), "처음 돈에서 지금까지 남은 금액"],
    ["번 돈 비율", result ? formatSignedPct(totalReturn) : "-", "수익률을 한눈에 보는 값", totalReturn],
    ["수익/손실 금액", result ? formatSignedMoney(profit) : "-", "처음 돈과 현재 돈의 차이", profit],
    ["사고판 횟수", result ? formatInteger(tradeCount) : "-", "기록된 주문 수"],
  ];
  elements.overview.innerHTML = rows
    .map(([label, value, help, score]) => {
      const scoreClass = score === undefined ? "" : classFor(score);
      return `
        <div class="overview-card">
          <span>${label}</span>
          <strong class="${scoreClass}">${value}</strong>
          <small>${help}</small>
        </div>
      `;
    })
    .join("");
}

function renderResultInfographics(result = null) {
  if (!elements.infographics) return;
  const metrics = result?.metrics || {};
  const totalReturn = Number(metrics.total_return || 0);
  const maxDrop = Number(metrics.max_drawdown || 0);
  const tradeCount = Number(result?.tradeCount || 0);
  const returnScore = clamp(50 + totalReturn * 180, 4, 100);
  const safetyScore = clamp(100 - maxDrop * 600, 4, 100);
  const activityScore = clamp(tradeCount / 6, 4, 100);
  const tone = totalReturn >= 0 ? "good" : "warn";
  const rows = [
    ["돈 흐름", result ? formatSignedPct(totalReturn) : "대기", "벌었는지 먼저 확인", returnScore, tone],
    ["위험 온도", result ? formatLossPct(maxDrop) : "대기", "크게 빠진 구간", safetyScore, maxDrop > 0.1 ? "warn" : "good"],
    ["거래 활동", result ? `${formatInteger(tradeCount)}회` : "대기", "사고판 빈도", activityScore, tradeCount > 500 ? "warn" : "good"],
  ];
  elements.infographics.innerHTML = rows
    .map(([title, value, note, width, state]) => `
      <div class="info-card ${state}">
        <div>
          <span>${title}</span>
          <strong>${value}</strong>
          <small>${note}</small>
        </div>
        <div class="mini-meter" aria-hidden="true">
          <i style="width: ${width}%"></i>
        </div>
      </div>
    `)
    .join("");
}

function renderResultGuide(result) {
  const validation = result.validation || null;
  const robustness = result.robustness || null;
  if (validation) {
    const failedChecks = (validation.checks || [])
      .filter((check) => !check.passed)
      .slice(0, 5);
    const recommendations = (validation.recommendations || []).slice(0, 3);
    const details = failedChecks
      .map((check) => `
        <span class="validation-chip">
          <b>${escapeHtml(check.label)}</b>
          <small>${escapeHtml(check.severity)} · ${escapeHtml(check.value ?? "-")} / ${escapeHtml(check.threshold ?? "-")}</small>
        </span>
      `)
      .join("");
    const notes = recommendations.map((item) => `<span>${escapeHtml(item)}</span>`).join("");
    const tone = validation.readyForLive ? "good" : "warn";
    const title = validation.readyForLive ? "최소 검증 조건 통과" : "실거래 보류";
    const robustnessCard = robustness ? renderRobustnessGuideCard(robustness) : "";
    elements.resultGuide.innerHTML = `
      <div class="guide-card ${tone}">
        <strong>${title} · ${formatInteger(validation.score)}/100</strong>
        <span>${escapeHtml(validation.verdict || "")}</span>
        ${details ? `<div class="validation-grid">${details}</div>` : ""}
        ${notes ? `<div class="validation-notes">${notes}</div>` : ""}
      </div>
      ${robustnessCard}
    `;
    return;
  }
  const metrics = result.metrics || {};
  const totalReturn = Number(metrics.total_return || 0);
  const maxDrop = Number(metrics.max_drawdown || 0);
  let tone = "neutral";
  let title = "결과를 확인했습니다";
  let body = "얼마나 벌었는지와 중간에 얼마나 빠졌는지를 함께 보세요. 많이 벌어도 크게 흔들리면 실제로 버티기 어렵습니다.";
  if (totalReturn > 0 && maxDrop < 0.08) {
    tone = "good";
    title = "수익과 안정감이 모두 괜찮습니다";
    body = "연습 자료 기준으로는 비교적 안정적인 결과입니다. 바로 실거래보다 모의 주문으로 한 번 더 확인하세요.";
  } else if (totalReturn > 0) {
    title = "돈은 벌었지만 흔들림을 확인하세요";
    body = "수익이 있어도 중간 손실이 크면 실제 운용에서 버티기 어렵습니다. 방법 비교 탭에서 더 안정적인 후보를 찾아보세요.";
  } else if (maxDrop > 0.1) {
    tone = "warn";
    title = "초보자에게는 부담스러운 결과입니다";
    body = "중간에 크게 빠진 구간이 있습니다. 살 비율을 줄이거나 안정형 방법과 비교하는 편이 좋습니다.";
  }
  elements.resultGuide.innerHTML = `
    <div class="guide-card ${tone}">
      <strong>${title}</strong>
      <span>${body}</span>
    </div>
  `;
}

function renderRobustnessGuideCard(robustness) {
  const tone = robustness.readyForRobustPaper ? "good" : "warn";
  const edgeText = robustness.edgeConfirmed ? "benchmark edge confirmed" : "benchmark edge weak";
  const scenarios = (robustness.scenarios || [])
    .filter((scenario) => scenario.available && !scenario.passed)
    .slice(0, 4)
    .map((scenario) => {
      const metrics = scenario.metrics || {};
      return `
        <span class="validation-chip">
          <b>${escapeHtml(scenario.name)}</b>
          <small>${formatSignedPct(metrics.total_return || 0)} / ${formatLossPct(metrics.max_drawdown || 0)}</small>
        </span>
      `;
    })
    .join("");
  const notes = (robustness.recommendations || [])
    .slice(0, 3)
    .map((item) => `<span>${escapeHtml(item)}</span>`)
    .join("");
  return `
    <div class="guide-card ${tone}">
      <strong>Robustness ${formatInteger(robustness.score)}/100 / ${edgeText}</strong>
      <span>${escapeHtml(robustness.verdict || "")}</span>
      ${scenarios ? `<div class="validation-grid">${scenarios}</div>` : ""}
      ${notes ? `<div class="validation-notes">${notes}</div>` : ""}
    </div>
  `;
}

function renderCompare(data) {
  app.compareRows = data.rows || [];
  renderCompareSummary(data.summary || {});
  renderCompareTable(app.compareRows, data.errors || []);
  drawCompare(app.compareRows);
  if (app.compareRows.length && data.errors?.length) {
    showToast(`${data.errors.length}개 방법은 조건이 맞지 않아 건너뛰었습니다`, true);
  }
  const leader = data.leader;
  if (leader) {
    elements.resultGuide.innerHTML = `
      <div class="guide-card good">
        <strong>${escapeHtml(leader.label || leader.strategy)} 방법이 균형 후보입니다</strong>
        <span>${app.compareRows.length}개 방법을 ${escapeHtml(selectedSymbolSummary())} 종목 묶음에 같은 시작 돈, 기간, 거래 비용으로 돌린 결과입니다. 종목별 단독 결과가 아니라 전체 종목을 함께 운용했을 때의 비교입니다.</span>
      </div>
    `;
  } else if (data.notice || data.errors?.length) {
    const message = data.notice || data.errors[0]?.message || "종목과 가격 자료를 확인해주세요.";
    elements.resultGuide.innerHTML = `
      <div class="guide-card warn">
        <strong>비교 결과를 만들지 못했습니다</strong>
        <span>${escapeHtml(message)}</span>
      </div>
    `;
  }
}

function renderCompareSummary(summary) {
  const cards = [
    ["균형형 추천", summary.balanced],
    ["수익형 추천", summary.bestReturn],
    ["안정형 추천", summary.lowestRisk],
  ];
  elements.compareSummary.innerHTML = cards
    .map(([title, item]) => {
      if (!item) {
        return `<div class="summary-card"><span>${title}</span><strong>대기</strong><small>-</small></div>`;
      }
      return `
        <div class="summary-card">
          <span>${title}</span>
          <strong>${escapeHtml(item.label || item.strategy)}</strong>
          <small>번 돈 ${formatSignedPct(item.totalReturn)} · 빠진 정도 ${formatLossPct(item.maxDrop)} · 추천 점수 ${formatNumber(item.balanceScore, 1)}</small>
        </div>
      `;
    })
    .join("");
}

function renderCompareTable(rows, errors = []) {
  elements.compareBody.innerHTML = "";
  if (!rows.length) {
    const message = errors.length
      ? errors.slice(0, 3).map((item) => item.message || item.strategy).join(" / ")
      : "비교 결과 없음";
    elements.compareBody.innerHTML = `<tr><td colspan="8">${escapeHtml(message)}</td></tr>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  rows.forEach((row, index) => {
    const tr = document.createElement("tr");
    tr.className = index === 0 ? "leader-row" : "";
    tr.innerHTML = `
      <td>${index + 1}</td>
      <td><strong>${escapeHtml(row.label || row.strategy)}</strong><span class="subtext">${escapeHtml(row.plainSummary || "")}</span></td>
      <td><div class="score-pill">${formatNumber(row.balanceScore, 1)}</div></td>
      <td class="${classFor(row.totalReturn)}">${formatSignedPct(row.totalReturn)}</td>
      <td class="negative">${formatLossPct(row.maxDrop)}</td>
      <td>${escapeHtml(row.riskLevel)}</td>
      <td>${formatInteger(row.tradeCount)}</td>
      <td>${escapeHtml(row.plainSummary)}</td>
    `;
    fragment.append(tr);
  });
  elements.compareBody.append(fragment);
}

function renderTrades(trades) {
  elements.trades.innerHTML = "";
  if (!trades.length) {
    elements.trades.innerHTML = `<tr><td colspan="6">아직 사고판 기록 없음</td></tr>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const trade of trades.slice().reverse()) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${formatTime(trade.timestamp)}</td>
      <td>${escapeHtml(trade.symbol)}</td>
      <td>${friendlySide(trade.side)}</td>
      <td>${formatNumber(trade.quantity, 6)}</td>
      <td>${formatMoney(trade.price)}</td>
      <td>${formatMoney(trade.fee)}</td>
    `;
    fragment.append(row);
  }
  elements.trades.append(fragment);
}

function renderPaperOrders(orders, data) {
  elements.paper.innerHTML = "";
  if (!orders.length) {
    elements.paper.innerHTML = `<tr><td colspan="5">${escapeHtml(data?.message || "모의 주문 없음")}</td></tr>`;
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const order of orders) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${escapeHtml(order.symbol)}</td>
      <td>${friendlySide(order.side)}</td>
      <td>${formatNumber(order.quantity, 6)}</td>
      <td>${formatMoney(order.price)}</td>
      <td>${formatMoney(order.notional)}</td>
    `;
    fragment.append(row);
  }
  elements.paper.append(fragment);
  if (data.riskReason) {
    showToast(data.riskReason);
  }
}

function drawEquity(points) {
  const canvas = elements.canvas;
  const ctx = prepareCanvas(canvas, 260);
  const width = canvas.clientWidth;
  const height = 260;
  drawGrid(ctx, width, height);
  if (!points.length) {
    drawEmptyText(ctx, "결과 대기 중");
    return;
  }
  const values = points.map((point) => point.equity);
  drawLine(ctx, values, "#1d8f8a", width, height);
  ctx.fillStyle = "#334050";
  ctx.fillText(formatMoney(Math.max(...values)), 18, 24);
  ctx.fillText(formatMoney(Math.min(...values)), 18, height - 10);
}

function drawCompare(rows) {
  const canvas = elements.compareCanvas;
  const ctx = prepareCanvas(canvas, 280);
  const width = canvas.clientWidth;
  const height = 280;
  drawGrid(ctx, width, height);
  if (!rows.length) {
    drawEmptyText(ctx, "방법 비교 대기 중");
    return;
  }
  const maxScore = Math.max(...rows.map((row) => row.balanceScore), 1);
  const barHeight = Math.min(26, Math.max(18, (height - 52) / rows.length - 8));
  rows.slice(0, 8).forEach((row, index) => {
    const y = 36 + index * (barHeight + 10);
    const label = row.label || row.strategy;
    const x = 150;
    const barWidth = ((width - x - 32) * row.balanceScore) / maxScore;
    const fill = index === 0 ? "#16845c" : index < 3 ? "#1d8f8a" : "#b77717";
    ctx.fillStyle = "#334050";
    ctx.fillText(label.slice(0, 16), 16, y + barHeight - 7);
    roundedRect(ctx, x, y, width - x - 20, barHeight, 6, "#edf3f5");
    roundedRect(ctx, x, y, Math.max(6, barWidth), barHeight, 6, fill);
    ctx.fillStyle = "#18202a";
    ctx.fillText(formatNumber(row.balanceScore, 1), x + Math.max(8, barWidth) + 8, y + barHeight - 7);
  });
}

function prepareCanvas(canvas, height) {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(320, Math.floor(rect.width || canvas.width));
  const pixelWidth = Math.floor(width * dpr);
  const pixelHeight = Math.floor(height * dpr);
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth;
    canvas.height = pixelHeight;
  }
  canvas.style.height = `${height}px`;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#f9fbfc";
  ctx.fillRect(0, 0, width, height);
  ctx.font = '12px "Pretendard", "Inter", "Segoe UI", "Apple SD Gothic Neo", "Noto Sans KR", Arial, sans-serif';
  return ctx;
}

function drawGrid(ctx, width, height) {
  ctx.strokeStyle = "#dde6ec";
  ctx.lineWidth = 1;
  for (let i = 1; i < 5; i += 1) {
    const y = (height / 5) * i;
    ctx.beginPath();
    ctx.moveTo(12, y);
    ctx.lineTo(width - 12, y);
    ctx.stroke();
  }
}

function drawEmptyText(ctx, text) {
  ctx.fillStyle = "#687385";
  ctx.fillText(text, 18, 28);
}

function drawLine(ctx, values, color, width, height) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = max - min || 1;
  const left = 14;
  const right = width - 14;
  const top = 14;
  const bottom = height - 24;
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5;
  ctx.beginPath();
  values.forEach((value, index) => {
    const x = left + ((right - left) * index) / Math.max(1, values.length - 1);
    const y = bottom - ((bottom - top) * (value - min)) / range;
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
}

function roundedRect(ctx, x, y, width, height, radius, color) {
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.lineTo(x + width - radius, y);
  ctx.quadraticCurveTo(x + width, y, x + width, y + radius);
  ctx.lineTo(x + width, y + height - radius);
  ctx.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
  ctx.lineTo(x + radius, y + height);
  ctx.quadraticCurveTo(x, y + height, x, y + height - radius);
  ctx.lineTo(x, y + radius);
  ctx.quadraticCurveTo(x, y, x + radius, y);
  ctx.fill();
}

async function request(url, options = {}) {
  let response;
  try {
    response = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch (error) {
    throw new Error("대시보드 서버에 연결하지 못했습니다. 서버가 켜져 있는지 확인해주세요.");
  }
  let data = {};
  try {
    data = await response.json();
  } catch (error) {
    throw new Error("서버 응답을 읽지 못했습니다. 새로고침 후 다시 시도해주세요.");
  }
  if (!response.ok) {
    throw new Error(data.message || data.error || "요청을 처리하지 못했습니다.");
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
    const message = friendlyErrorMessage(error);
    showToast(message, true);
    setStatus(`문제 발생: ${message}`);
    renderErrorGuide(message);
    console.error(error);
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function selectedStrategy() {
  return app.bootstrap?.strategies?.find((item) => item.name === elements.strategy.value);
}

function displayStrategyName(name) {
  if (name === "auto_readiness") return "실거래 준비도";
  const strategy = app.bootstrap?.strategies?.find((item) => item.name === name);
  return strategy?.label || name;
}

function friendlySide(side) {
  const normalized = String(side || "").toLowerCase();
  if (normalized === "buy") return "사기";
  if (normalized === "sell") return "팔기";
  if (normalized === "short") return "내릴 때 수익 노리기";
  if (normalized === "cover") return "내릴 때 수익 정리";
  return String(side || "-");
}

function friendlyTradeType(type, side = "") {
  const labels = {
    entry_long: "신규 진입",
    add_long: "추가 매수",
    trim_long: "비중 축소",
    exit_long: "전량 청산",
    take_profit_partial: "부분 익절",
    take_profit_exit: "익절 청산",
    stop_loss_exit: "손절 청산",
    risk_reduce: "위험 축소",
    paper_auto_rebalance: "자동 조정",
    toss_dry_run: "토스 모의",
  };
  const normalized = String(type || "").toLowerCase();
  if (labels[normalized]) return labels[normalized];
  return String(side || "").toLowerCase() === "buy" ? "매수 판단" : "매도 판단";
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
  elements.status.title = text;
}

function showToast(message, isError = false) {
  elements.toast.textContent = message;
  elements.toast.classList.toggle("error", isError);
  elements.toast.classList.remove("hidden");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => elements.toast.classList.add("hidden"), 3200);
}

function renderErrorGuide(message) {
  if (!elements.resultGuide) return;
  elements.resultGuide.innerHTML = `
    <div class="guide-card warn">
      <strong>처리하지 못했습니다</strong>
      <span>${escapeHtml(message)}</span>
    </div>
  `;
}

function friendlyErrorMessage(error) {
  const raw = String(error?.message || error || "알 수 없는 문제가 발생했습니다.");
  if (raw.includes("Failed to fetch") || raw.includes("NetworkError")) {
    return "대시보드 서버에 연결하지 못했습니다. 서버를 다시 켠 뒤 새로고침해주세요.";
  }
  if (raw.includes("At least one") || raw.includes("하나 이상")) {
    return "살펴볼 종목이나 비교할 매매 방법을 하나 이상 선택해주세요.";
  }
  if (raw.includes("CSV")) {
    return "내 파일을 쓰려면 가격 파일 위치를 입력해주세요.";
  }
  if (raw.includes("optional dependencies") || raw.includes("pip install -e .[market]")) {
    return "실제 시장 가격 자료 기능이 아직 설치되지 않았습니다. 지금은 연습용 가격 자료를 사용해주세요.";
  }
  return raw;
}

function friendlyParam(name) {
  const labels = {
    fast: "짧은 흐름을 보는 기간",
    slow: "긴 흐름을 보는 기간",
    weight: "신호가 나오면 넣을 비율",
    lookback: "강한 종목을 찾을 과거 기간",
    top_k: "골라 담을 종목 수",
    window: "계산에 사용할 기간",
    oversold: "너무 싸졌다고 볼 기준",
    overbought: "너무 비싸졌다고 볼 기준",
    stdevs: "평소 가격 범위 여유",
    entry_z: "시작할 차이 기준",
    exit_z: "빠져나올 차이 기준",
    gross_weight: "전체 돈 중 투자할 비율",
    levels: "나눠 사고팔 가격 구간 수",
    max_weight: "한 종목에 넣을 최대 비율",
    max_position_weight: "한 종목에 넣을 최대 비율",
    trend_window: "큰 추세를 확인할 기간",
    k: "움직임에 반응할 정도",
    entry_window: "새 고점을 확인할 기간",
    exit_window: "흐름 약해짐을 확인할 기간",
    ma_window: "큰 흐름을 보는 기간",
    vol_window: "흔들림을 계산할 기간",
    target_vol: "목표로 삼을 흔들림",
    rebalance_every: "비율을 다시 맞추는 간격",
  };
  return labels[name] || name;
}

function formatMoney(value) {
  return `${moneyFormatter.format(Number(value || 0))} USD`;
}

function formatSignedMoney(value) {
  const number = Number(value || 0);
  if (number === 0) return formatMoney(0);
  return `${number > 0 ? "+" : "-"}${formatMoney(Math.abs(number))}`;
}

function formatPct(value) {
  return `${(Number(value || 0) * 100).toFixed(2)}%`;
}

function formatSignedPct(value) {
  const number = Number(value || 0);
  if (number === 0) return "0.00%";
  return `${number > 0 ? "+" : "-"}${formatPct(Math.abs(number))}`;
}

function formatLossPct(value) {
  const number = Math.abs(Number(value || 0));
  return number === 0 ? "0.00%" : `-${formatPct(number)}`;
}

function formatNumber(value, digits = 3) {
  if (!decimalFormatters.has(digits)) {
    decimalFormatters.set(digits, new Intl.NumberFormat("ko-KR", { maximumFractionDigits: digits }));
  }
  return decimalFormatters.get(digits).format(Number(value || 0));
}

function formatInteger(value) {
  return integerFormatter.format(Number(value || 0));
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, Number(value || 0)));
}

function formatTime(value) {
  if (!value) return "-";
  const source = String(value);
  const date = new Date(source.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(source) ? source : `${source}Z`);
  if (Number.isNaN(date.getTime())) return source.replace("T", " ").slice(0, 19);
  const parts = kstFormatter.formatToParts(date);
  const get = (type) => parts.find((part) => part.type === type)?.value || "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}:${get("second")} KST`;
}

function classFor(value) {
  return Number(value || 0) >= 0 ? "positive" : "negative";
}

function symbolLogoBase(symbol) {
  return String(symbol || "")
    .split("/")[0]
    .replace(/[-.]/g, "")
    .toUpperCase();
}

function fallbackLogoPath(symbol) {
  const base = symbolLogoBase(symbol);
  return `/assets/symbols/${localLogoSymbols.has(base) ? base : "ASSET"}.svg`;
}

function logoImage(src, symbol, alt = "") {
  const fallback = fallbackLogoPath(symbol);
  const imageSrc = src || fallback;
  return `<img src="${escapeHtml(imageSrc)}" alt="${escapeHtml(alt)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='${escapeHtml(fallback)}';">`;
}

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = String(value ?? "");
  return div.innerHTML;
}

function compactText(value, maxLength = 72) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  return text.length > maxLength ? `${text.slice(0, maxLength - 1)}…` : text;
}

function scheduleChartRedraw() {
  if (chartResizeFrame) cancelAnimationFrame(chartResizeFrame);
  chartResizeFrame = requestAnimationFrame(() => {
    chartResizeFrame = 0;
    if (app.activeTab === "backtest") drawEquity(app.equityCurve);
    if (app.activeTab === "compare") drawCompare(app.compareRows);
    if (app.activeTab === "auto") drawPositionChart(app.trend);
  });
}

window.addEventListener("resize", () => {
  scheduleChartRedraw();
}, { passive: true });

window.addEventListener("orientationchange", () => {
  scheduleChartRedraw();
}, { passive: true });

function startRealtimeLoops() {
  scheduleAutoStatusRefresh(800);
  clearInterval(liveClockTimer);
  liveClockTimer = setInterval(() => {
    if (document.visibilityState === "visible" && app.activeTab === "auto" && app.trend) {
      drawPositionChart(app.trend);
    }
  }, 1000);
}

function scheduleAutoStatusRefresh(delayMs = autoStatusRefreshDelay()) {
  clearTimeout(autoRefreshTimer);
  autoRefreshTimer = setTimeout(async () => {
    if (document.visibilityState === "visible" && app.activeTab === "auto") {
      await loadAutoStatus(false);
    }
    scheduleAutoStatusRefresh();
  }, delayMs);
}

function autoStatusRefreshDelay() {
  const intervalSeconds = Number(app.autoStatus?.config?.intervalSeconds || 5);
  return clamp(intervalSeconds * 1000, 2000, 8000);
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    scheduleAutoStatusRefresh(200);
  }
});

init().then(startRealtimeLoops).catch((error) => {
  const message = friendlyErrorMessage(error);
  showToast(message, true);
  setStatus(`시작 문제: ${message}`);
  renderErrorGuide(message);
  console.error(error);
});
