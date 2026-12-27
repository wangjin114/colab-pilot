import { getUpdateCommand, ICONS } from "./icons.js";
import { WorkbenchTransport } from "./transport.js";
import type { Snapshot } from "./types.js";
import {
  esc,
  renderAccountDrawer,
  renderOtherAccountsBurnBanner,
  type AccountsUiState,
} from "./views/accounts.js";
import {
  buildCombinedConsoleText,
  consoleStatusText,
  renderConsoleTab,
  type ConsoleUiState,
} from "./views/console.js";
import { renderMetrics } from "./views/progress.js";
import { renderOverviewTab, type OverviewUiState } from "./views/overview.js";
import { renderRouterTab, type RouterUiState } from "./views/router.js";
import {
  renderSettingsDrawer,
  renderUpdatePopup,
  type SettingsUiState,
} from "./views/settings.js";

import { fleetUncertain, renderFleet, type FleetFilter } from "./views/fleet.js";

let fleetFilter: FleetFilter = "all";
const transport = new WorkbenchTransport();

let activeTab: "overview" | "fleet" | "router" | "console" = "overview";
let snapshot: Snapshot | null = null;
let hasRenderedSnapshot = false;
let loading = true;
let refreshing = false;
let refreshFailed = false;
let refreshId = 0;
let toast: { msg: string; error: boolean } | null = null;
let toastTimer: number | null = null;
let pollTimer: number | null = null;
let jobPollTimer: number | null = null;
let copiedKey: string | null = null;
let copiedTimer: number | null = null;
let lastAttachedJobId: string | null = null;

const accountsUi: AccountsUiState = {
  drawerOpen: false,
  addingOpen: false,
  addLabelDraft: "",
  authUrl: null,
  authCodeDraft: "",
  editingAccount: null,
  editLabelDraft: "",
  confirmRemoveAccount: null,
  expandedStopAccount: null,
  confirmOtherStop: null,
  stoppingOtherKey: null,
  busy: false,
  scanningAll: false,
};

const overviewUi: OverviewUiState = {
  selectedGpu: "T4",
  minutes: 15,
  gateReason: "",
  createOpen: false,
  createName: "",
  createAccount: "",
  createHighMem: false,
  createConfirmed: false,
  advancedOpen: false,
  workDir: "",
  packages: "",
  envText: "",
  startupCode: "",
  showBatches: false,
  editingBilling: false,
  savingBilling: false,
  quickBillingDay: "",
  quickMonthlyCu: "100",
  onboardLabel: "",
  onboardAuthUrl: null,
  onboardCode: "",
  busyAction: null,
  refreshingPricing: false,
  restartingLocalKernel: false,
  probingSessions: {},
  restartingSessions: {},
  stoppingEndpoints: {},
  confirmStopEndpoint: null,
  confirmStopForce: false,
  copiedKey: null,
};

const routerUi: RouterUiState = {
  taskType: "inference",
  useModelMode: false,
  vramGb: 12,
  modelSizeB: 7,
  precision: "bf16",
  minutes: 15,
  requiresBf16: false,
  preferLocal: false,
  highMem: false,
  account: "",
  loading: false,
  result: null,
};

const consoleUi: ConsoleUiState = {
  target: "auto",
  account: "",
  highMem: false,
  code: "import platform, subprocess\nprint('运行节点:', platform.platform())\nr = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.free,memory.total,temperature.gpu', '--format=csv,noheader'], capture_output=True, text=True)\nprint('显卡信息:', r.stdout.strip() or r.stderr.strip() or 'CPU Runtime')",
  autoStop: false,
  pullArtifacts: "",
  confirmed: false,
  jobId: null,
  job: null,
  queueBusy: false,
  reconnecting: false,
  jobStatus: null,
  elapsedSec: 0,
  interrupting: false,
  restartingLocalKernel: false,
  execution: null,
  recoveredNotice: null,
  copiedKey: null,
  fileSession: "",
  remotePath: "/content",
  files: [],
  filesLoading: false,
  uploading: false,
  localUploadOpen: false,
  localUploadPath: "",
  useGitignore: true,
  incrementalSync: true,
  localDownloadDir: "",
  confirmDeletePath: null,
};

const settingsUi: SettingsUiState = {
  drawerOpen: false,
  pollSec: 15,
  defaultHw: "T4",
  billingDay: 0,
  monthlyCu: 100,
  localMarginGb: 1.2,
  maxLocalMin: 15,
  autoApproveMin: 20,
  autoApproveCu: 1.5,
  idleAlertMin: 10,
  idleStopMin: 20,
  lowBalanceCu: 20,
  historyLimit: 15,
  pricingUrl: "",
  localPythonPath: "",
  autoFailoverGpu: true,
  autoCheckUpdates: true,
  confirmSignOut: false,
  saving: false,
  checkingUpdate: false,
};

function renderToast() {
  let host = document.getElementById("toast-host");
  if (!host) {
    host = document.createElement("div");
    host.id = "toast-host";
    host.setAttribute("aria-live", "polite");
    document.body.appendChild(host);
  }
  host.innerHTML = toast
    ? `<div class="toast ${toast.error ? "error" : ""}">${toast.error ? ICONS.alert : ICONS.check}<span>${esc(
        toast.msg
      )}</span></div>`
    : "";
}

function showToast(msg: string, error = false) {
  toast = { msg, error };
  if (toastTimer !== null) window.clearTimeout(toastTimer);
  renderToast();
  toastTimer = window.setTimeout(() => {
    toast = null;
    toastTimer = null;
    renderToast();
  }, 5000);
}

function isTyping(): boolean {
  const el = document.activeElement;
  return Boolean(el && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
}

function setCopiedKey(key: string | null) {
  copiedKey = key;
  consoleUi.copiedKey = key;
  overviewUi.copiedKey = key;
}

async function copyText(text: string, key: string, successToast?: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    setCopiedKey(key);
    if (copiedTimer !== null) window.clearTimeout(copiedTimer);
    render();
    if (successToast) showToast(successToast);
    copiedTimer = window.setTimeout(() => {
      setCopiedKey(null);
      copiedTimer = null;
      if (!isTyping()) render();
    }, 1800);
  } catch {
    showToast("复制失败，请手动选中复制", true);
  }
}

function syncPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
  const sec = snapshot?.preferences?.poll_interval_seconds ?? 15;
  if (sec > 0) {
    pollTimer = window.setInterval(() => {
      if (
        isTyping() ||
        accountsUi.drawerOpen ||
        settingsUi.drawerOpen ||
        overviewUi.editingBilling ||
        overviewUi.createOpen
      ) {
        return;
      }
      void refreshNow({ silent: true });
    }, sec * 1000);
  }
}

function isConsoleJobRunning(): boolean {
  return consoleUi.jobStatus === "starting" || consoleUi.jobStatus === "running";
}

function publishGuardState() {
  const otherBurn = snapshot?.accounts?.other_burning_accounts || [];
  const activeVms =
    (snapshot?.cloud.assignments.length || 0) +
    otherBurn.reduce((acc, item) => acc + (item.assignments_count || 0), 0);
  const burnRate =
    (snapshot?.cloud.usage?.burn_rate_hourly || 0) +
    otherBurn.reduce((acc, item) => acc + (item.burn_rate || 0), 0);
  (window as any).__CPILOT_GUARD_STATE__ = {
    uncertain: refreshFailed || !snapshot || fleetUncertain(snapshot),
    checkedAt: snapshot ? Date.parse(snapshot.timestamp) : 0,
    activeVms,
    burnRate: Number(burnRate.toFixed(2)),
    jobRunning: isConsoleJobRunning(),
  };
}

function restoreConsoleControlsFromJob(snap: Snapshot, recJob: NonNullable<Snapshot["active_console_job"]>) {
  if (recJob.target === "local") {
    consoleUi.target = "local";
    consoleUi.account = "";
    consoleUi.highMem = false;
  } else {
    const sess = String(recJob.execution?.session || "").trim();
    const hw = String(recJob.execution?.hardware || "T4").trim().toUpperCase();
    const active = snap.cloud.assignments || [];
    if (sess && active.some((a) => a.name === sess)) {
      consoleUi.target = `session:${sess}`;
    } else if (["CPU", "T4", "L4", "A100", "G4"].includes(hw)) {
      consoleUi.target = `auto:${hw}`;
    }
    if (recJob.account !== undefined) consoleUi.account = recJob.account || "";
    if (recJob.high_mem !== undefined) consoleUi.highMem = Boolean(recJob.high_mem);
  }
  if (recJob.auto_stop !== undefined) consoleUi.autoStop = Boolean(recJob.auto_stop);
  if (Array.isArray(recJob.pull_artifacts) && recJob.pull_artifacts.length > 0) {
    consoleUi.pullArtifacts = recJob.pull_artifacts.join(", ");
  }
}

function syncRecoverableConsoleJob(snap: Snapshot) {
  const recJob = snap.active_console_job;
  if (!recJob || !recJob.job_id) return;

  if (isConsoleJobRunning()) return;
  if (!recJob.finished) {
    if (consoleUi.jobId !== recJob.job_id) {
      const wasDetached = lastAttachedJobId !== recJob.job_id;
      consoleUi.job = recJob;
      consoleUi.jobId = recJob.job_id;
      lastAttachedJobId = recJob.job_id;
      consoleUi.jobStatus = recJob.status;
      consoleUi.elapsedSec = recJob.elapsed_seconds || 0;
      consoleUi.interrupting = Boolean(recJob.interrupt_requested);
      consoleUi.execution = recJob.execution || null;
      if (recJob.code && !isTyping()) {
        consoleUi.code = recJob.code;
      }
      restoreConsoleControlsFromJob(snap, recJob);
      if (wasDetached) {
        consoleUi.recoveredNotice = "已自动接管后台正在运行的控制台任务，实时输出已恢复连接。";
      }
      scheduleJobPoll();
    }
    return;
  }

  if (!consoleUi.jobId && !consoleUi.execution && lastAttachedJobId !== recJob.job_id) {
    lastAttachedJobId = recJob.job_id;
    consoleUi.job = recJob;
    consoleUi.jobId = recJob.job_id;
    consoleUi.jobStatus = recJob.status;
    consoleUi.elapsedSec = recJob.elapsed_seconds || 0;
    consoleUi.interrupting = false;
    let execObj = recJob.execution || null;
    if (recJob.error && (!execObj?.errors || execObj.errors.length === 0)) {
      execObj = {
        ...(execObj || {}),
        errors: [{ ename: "RuntimeError", evalue: recJob.error, traceback: "" }],
      };
    }
    consoleUi.execution = execObj;
    if (recJob.code && !isTyping()) {
      consoleUi.code = recJob.code;
    }
    restoreConsoleControlsFromJob(snap, recJob);
    consoleUi.recoveredNotice = recJob.recovered_after_restart
      ? "检测到本地服务曾重启，已为你恢复断连前的代码与输出记录。"
      : "已恢复最近一次后台控制台任务的执行输出。";
  }
}

function applySnapshot(snap: Snapshot) {
  if (
    snapshot?.cloud.account_id !== snap.cloud.account_id ||
    snapshot?.cloud.assignments.map((a) => a.endpoint).join(",") !==
      snap.cloud.assignments.map((a) => a.endpoint).join(",")
  ) {
    overviewUi.confirmStopEndpoint = null;
    overviewUi.confirmStopForce = false;
  }
  const nextOtherEps = new Set(
    (snap.accounts?.other_burning_accounts || []).flatMap((b) =>
      (b.assignments || []).map((a) => `${b.account_id}::${a.endpoint}`)
    )
  );
  if (
    accountsUi.confirmOtherStop &&
    !nextOtherEps.has(`${accountsUi.confirmOtherStop.account}::${accountsUi.confirmOtherStop.endpoint}`)
  ) {
    accountsUi.confirmOtherStop = null;
  }
  refreshFailed = false;
  snapshot = snap;
  if (snap.notice) showToast(snap.notice);
  const active = snap.cloud.assignments || [];
  if (consoleUi.fileSession && !active.some((a) => a.name === consoleUi.fileSession)) {
    consoleUi.fileSession = active[0]?.name || "";
  } else if (!consoleUi.fileSession && active.length > 0) {
    consoleUi.fileSession = active[0].name;
  }
  syncRecoverableConsoleJob(snap);
  publishGuardState();
  syncPolling();
}

function shouldDeferSilentRender(): boolean {
  return Boolean(
    isTyping() ||
      accountsUi.drawerOpen ||
      settingsUi.drawerOpen ||
      overviewUi.editingBilling ||
      overviewUi.createOpen
  );
}

async function refreshNow(
  opts: {
    silent?: boolean;
    refreshPricing?: boolean;
    checkUpdate?: boolean;
    allAccounts?: boolean;
  } = {}
) {
  if (refreshing && opts.silent) return;
  const request = ++refreshId;
  const previous = snapshot;
  refreshing = true;
  if (opts.refreshPricing) overviewUi.refreshingPricing = true;
  if (opts.allAccounts) accountsUi.scanningAll = true;
  if (!opts.silent) {
    loading = true;
    render();
  }
  try {
    const res = await transport.callTool("get_pilot_status", {
      refresh_pricing: Boolean(opts.refreshPricing),
      check_update: Boolean(opts.checkUpdate),
      all_accounts: Boolean(opts.allAccounts),
    });
    // Ignore stale reads that predate an account switch, a stop or a newer refresh.
    if (request !== refreshId || previous !== snapshot) return;
    if (res && res.local && res.cloud) {
      applySnapshot(res as Snapshot);
    } else {
      throw new Error("未收到完整的状态数据");
    }
  } catch (err: any) {
    if (request !== refreshId || previous !== snapshot) return;
    refreshFailed = true;
    publishGuardState();
    if (!opts.silent) showToast(err?.message || "状态刷新失败", true);
  } finally {
    if (request !== refreshId) return;
    refreshing = false;
    loading = false;
    overviewUi.refreshingPricing = false;
    accountsUi.scanningAll = false;
    if (opts.silent && shouldDeferSilentRender()) {
      const tsEl = document.getElementById("topbar-sync-time");
      if (tsEl && snapshot) {
        tsEl.textContent = `${snapshot.timestamp.slice(11, 19)} UTC`;
      }
    } else {
      render();
    }
  }
}

function openSettingsDrawer() {
  if (!snapshot) return;
  const p = snapshot.preferences;
  const r = snapshot.cloud.renewal;
  settingsUi.pollSec = p.poll_interval_seconds;
  settingsUi.defaultHw = p.default_accelerator;
  settingsUi.billingDay = r.billing_day ?? 0;
  settingsUi.monthlyCu = r.monthly_grant_units ?? 100;
  settingsUi.localMarginGb = p.local_vram_margin_gb;
  settingsUi.maxLocalMin = p.max_local_minutes;
  settingsUi.autoApproveMin = p.auto_approve_max_minutes;
  settingsUi.autoApproveCu = p.auto_approve_max_cu;
  settingsUi.idleAlertMin = p.idle_alert_minutes;
  settingsUi.idleStopMin = p.idle_auto_stop_minutes;
  settingsUi.lowBalanceCu = p.low_balance_threshold;
  settingsUi.historyLimit = p.console_history_limit;
  settingsUi.pricingUrl = p.pricing_url || "";
  settingsUi.localPythonPath = p.local_python_path || "";
  settingsUi.autoFailoverGpu = p.auto_failover_gpu ?? true;
  settingsUi.autoCheckUpdates = p.auto_check_updates;
  settingsUi.confirmSignOut = false;
  settingsUi.drawerOpen = true;
  render();
}

function captureInputs() {
  if (!hasRenderedSnapshot) return;
  const val = (id: string) =>
    (document.getElementById(id) as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement | null)?.value;
  const chk = (id: string) => (document.getElementById(id) as HTMLInputElement | null)?.checked;

  if (val("onboard-label") !== undefined) overviewUi.onboardLabel = val("onboard-label")!;
  if (val("onboard-code") !== undefined) overviewUi.onboardCode = val("onboard-code")!;
  if (val("quick-bday") !== undefined) overviewUi.quickBillingDay = val("quick-bday")!;
  if (val("quick-mcu") !== undefined) overviewUi.quickMonthlyCu = val("quick-mcu")!;
  if (val("cr-name") !== undefined) overviewUi.createName = val("cr-name")!;
  if (val("cr-account") !== undefined) overviewUi.createAccount = val("cr-account")!;
  if (chk("cr-highmem") !== undefined) overviewUi.createHighMem = chk("cr-highmem")!;
  if (chk("cr-confirm") !== undefined) overviewUi.createConfirmed = chk("cr-confirm")!;
  if (val("cr-workdir") !== undefined) overviewUi.workDir = val("cr-workdir")!;
  if (val("cr-pkgs") !== undefined) overviewUi.packages = val("cr-pkgs")!;
  if (val("cr-env") !== undefined) overviewUi.envText = val("cr-env")!;
  if (val("cr-startup") !== undefined) overviewUi.startupCode = val("cr-startup")!;

  if (val("add-acc-label") !== undefined) accountsUi.addLabelDraft = val("add-acc-label")!;
  if (val("add-acc-code") !== undefined) accountsUi.authCodeDraft = val("add-acc-code")!;
  if (val("rename-account-input") !== undefined) accountsUi.editLabelDraft = val("rename-account-input")!;

  if (val("con-code") !== undefined) consoleUi.code = val("con-code")!;
  if (val("con-target") !== undefined) consoleUi.target = val("con-target")!;
  if (val("con-account") !== undefined) consoleUi.account = val("con-account")!;
  if (chk("con-highmem") !== undefined) consoleUi.highMem = chk("con-highmem")!;
  if (chk("con-autostop") !== undefined) consoleUi.autoStop = chk("con-autostop")!;
  if (val("con-pull-artifacts") !== undefined) consoleUi.pullArtifacts = val("con-pull-artifacts")!;
  if (chk("con-confirmed") !== undefined) consoleUi.confirmed = chk("con-confirmed")!;
  if (val("file-session") !== undefined) consoleUi.fileSession = val("file-session")!;
  if (val("file-remote-path") !== undefined) consoleUi.remotePath = val("file-remote-path")!;
  if (val("local-upload-path") !== undefined) consoleUi.localUploadPath = val("local-upload-path")!;
  if (chk("local-use-gitignore") !== undefined) consoleUi.useGitignore = chk("local-use-gitignore")!;
  if (chk("local-incremental") !== undefined) consoleUi.incrementalSync = chk("local-incremental")!;
  if (val("local-download-dir") !== undefined) consoleUi.localDownloadDir = val("local-download-dir")!;

  if (settingsUi.drawerOpen) {
    if (val("st-poll") !== undefined) settingsUi.pollSec = Number(val("st-poll"));
    if (val("st-def-hw") !== undefined) settingsUi.defaultHw = val("st-def-hw")!;
    if (val("st-bday") !== undefined) settingsUi.billingDay = Number(val("st-bday"));
    if (val("st-mcu") !== undefined) settingsUi.monthlyCu = Number(val("st-mcu"));
    if (val("st-margin") !== undefined) settingsUi.localMarginGb = Number(val("st-margin"));
    if (val("st-local-min") !== undefined) settingsUi.maxLocalMin = Number(val("st-local-min"));
    if (val("st-auto-min") !== undefined) settingsUi.autoApproveMin = Number(val("st-auto-min"));
    if (val("st-auto-cu") !== undefined) settingsUi.autoApproveCu = Number(val("st-auto-cu"));
    if (val("st-idle-alert") !== undefined) settingsUi.idleAlertMin = Number(val("st-idle-alert"));
    if (val("st-idle-stop") !== undefined) settingsUi.idleStopMin = Number(val("st-idle-stop"));
    if (val("st-low-bal") !== undefined) settingsUi.lowBalanceCu = Number(val("st-low-bal"));
    if (val("st-hist-limit") !== undefined) settingsUi.historyLimit = Number(val("st-hist-limit"));
    if (val("st-pricing-url") !== undefined) settingsUi.pricingUrl = val("st-pricing-url")!;
    if (val("st-local-py") !== undefined) settingsUi.localPythonPath = val("st-local-py")!;
    if (chk("st-auto-failover") !== undefined) settingsUi.autoFailoverGpu = chk("st-auto-failover")!;
    if (chk("st-auto-upd") !== undefined) settingsUi.autoCheckUpdates = chk("st-auto-upd")!;
  }
}

function parseEnvText(raw: string): Record<string, string> | undefined {
  const out: Record<string, string> = {};
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq <= 0) throw new Error(`环境变量格式错误（需 KEY=VALUE）：${trimmed}`);
    out[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1).trim();
  }
  return Object.keys(out).length ? out : undefined;
}

async function changeQueue(itemId?: string) {
  const jobId = consoleUi.jobId;
  if (!jobId || consoleUi.queueBusy || !isConsoleJobRunning()) return;
  captureInputs();
  const code = consoleUi.code;
  if (!itemId && !code.trim()) return showToast("请先输入要追加的代码", true);
  consoleUi.queueBusy = true;
  render();
  try {
    await transport.callTool("app_console_job", itemId
      ? { action: "dequeue", job_id: jobId, item_id: itemId }
      : { action: "enqueue", job_id: jobId, code });
    if (jobId !== consoleUi.jobId) return;
    showToast(itemId ? "已移除待执行步骤" : "已加入当前会话的执行队列");
  } catch (err: any) {
    showToast(err?.message || "未确认队列变化，请核对任务状态", true);
  } finally {
    consoleUi.queueBusy = false;
    if (jobId === consoleUi.jobId && isConsoleJobRunning()) scheduleJobPoll(0);
    render();
  }
}

async function startConsoleRun() {
  if (isConsoleJobRunning()) {
    showToast("已有任务执行中，请用「追加到当前会话」排队");
    return;
  }
  captureInputs();
  if (!consoleUi.code.trim()) {
    showToast("请先输入要执行的代码", true);
    return;
  }
  let target = "colab";
  let session = "";
  let accelerator = "";
  if (consoleUi.target === "auto") target = "auto";
  else if (consoleUi.target === "local") target = "local";
  else if (consoleUi.target.startsWith("session:")) {
    target = "colab";
    session = consoleUi.target.slice("session:".length);
  } else if (consoleUi.target.startsWith("auto:")) {
    target = "colab";
    accelerator = consoleUi.target.slice("auto:".length);
  }

  consoleUi.jobId = null;
  consoleUi.job = null;
  consoleUi.reconnecting = false;
  consoleUi.jobStatus = "starting";
  consoleUi.elapsedSec = 0;
  consoleUi.interrupting = false;
  consoleUi.execution = null;
  consoleUi.recoveredNotice = null;
  render({ autoScrollOutput: true });

  const pullArtifacts = consoleUi.autoStop
    ? consoleUi.pullArtifacts
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
    : [];

  try {
    const res = await transport.callTool("app_console_job", {
      action: "start",
      code: consoleUi.code,
      target,
      session,
      accelerator,
      account: target === "local" ? undefined : consoleUi.account || undefined,
      high_mem: target === "local" ? false : consoleUi.highMem,
      auto_stop: consoleUi.autoStop,
      pull_artifacts: pullArtifacts.length ? pullArtifacts : undefined,
      local_artifact_dir:
        pullArtifacts.length && consoleUi.localDownloadDir.trim()
          ? consoleUi.localDownloadDir.trim()
          : undefined,
      confirmed: consoleUi.confirmed,
    });
    if (res.requires_confirmation) {
      consoleUi.jobStatus = null;
      showToast(res.error || "触发高费率机型闸门，请勾选「允许高费率机型」后重试", true);
      render();
      return;
    }
    consoleUi.job = res;
    consoleUi.jobId = res.job_id;
    lastAttachedJobId = res.job_id;
    consoleUi.jobStatus = res.status;
    consoleUi.execution = res.execution;
    publishGuardState();
    scheduleJobPoll();
  } catch (err: any) {
    consoleUi.jobStatus = "error";
    showToast(err?.message || "启动执行失败", true);
  }
  render({ autoScrollOutput: true });
}

function patchStreamingConsoleDom(): boolean {
  if (activeTab !== "console") return false;
  const outEl = document.getElementById("console-output-box");
  const statusLbl = document.getElementById("console-status-label");
  if (!outEl || !statusLbl) return false;

  const metrics = document.getElementById("console-metrics");
  if (metrics) metrics.innerHTML = renderMetrics(consoleUi.execution);
  const nextText = buildCombinedConsoleText(consoleUi.execution);
  const hasCopyBtn = Boolean(document.querySelector('[data-action="copy-output"]'));
  if (nextText && !hasCopyBtn) {
    return false;
  }

  const prevScrollTop = outEl.scrollTop;
  const wasNearBottom = outEl.scrollHeight - outEl.scrollTop - outEl.clientHeight <= 44;
  outEl.textContent = nextText || "等待实时输出流...";
  if (wasNearBottom) {
    outEl.scrollTop = outEl.scrollHeight;
  } else {
    outEl.scrollTop = prevScrollTop;
  }

  statusLbl.textContent = `${consoleStatusText(consoleUi.jobStatus, consoleUi.interrupting)} · ${consoleUi.elapsedSec.toFixed(1)}s`;

  const runBtnLbl = document.getElementById("console-run-btn-label");
  if (runBtnLbl) {
    runBtnLbl.textContent = `流式运行中 (${consoleUi.elapsedSec.toFixed(1)}s)...`;
  }

  const metaEl = document.getElementById("console-exec-meta");
  if (metaEl && consoleUi.execution?.hardware) {
    metaEl.textContent = `目标: ${consoleUi.execution.hardware} (${
      consoleUi.execution.session || consoleUi.execution.target || ""
    })`;
  }
  return true;
}

let pollGeneration = 0;
function scheduleJobPoll(delay = 420) {
  const generation = ++pollGeneration;
  const jobId = consoleUi.jobId;
  if (jobPollTimer !== null) window.clearTimeout(jobPollTimer);
  if (!consoleUi.jobId) return;
  jobPollTimer = window.setTimeout(async () => {
    if (!consoleUi.jobId) return;
    try {
      const prevImgCount = Array.isArray(consoleUi.execution?.image_previews)
        ? consoleUi.execution.image_previews.length
        : 0;
      const view = await transport.callTool("app_console_job", {
        action: "poll",
        job_id: jobId,
      });
      if (jobId !== consoleUi.jobId || generation !== pollGeneration) return;
      const prior = consoleUi.job;
      const changed = consoleUi.reconnecting || prior?.step !== view.step || prior?.status !== view.status
        || prior?.skipped !== view.skipped || JSON.stringify(prior?.queue) !== JSON.stringify(view.queue);
      consoleUi.reconnecting = false;
      consoleUi.job = view;
      consoleUi.jobStatus = view.status;
      consoleUi.elapsedSec = view.elapsed_seconds || 0;
      consoleUi.execution = view.execution;
      if (view.error && (!view.execution?.errors || view.execution.errors.length === 0)) {
        consoleUi.execution = {
          ...(view.execution || {}),
          errors: [{ ename: "RuntimeError", evalue: view.error, traceback: "" }],
        };
      }

      const nextImgCount = Array.isArray(consoleUi.execution?.image_previews)
        ? consoleUi.execution.image_previews.length
        : 0;

      if (!view.finished) {
        if (!changed && nextImgCount === prevImgCount && patchStreamingConsoleDom()) {
          // Updated live output & scroll in-place without disturbing focus or drafts
        } else {
          render({ autoScrollOutput: true });
        }
        scheduleJobPoll();
      } else {
        consoleUi.interrupting = false;
        publishGuardState();
        if (view.execution?.auto_stop_error) {
          showToast(view.execution.auto_stop_error, true);
        } else if (view.execution?.pulled_artifacts?.length) {
          const dirSuffix = view.execution?.artifact_dir ? ` -> ${view.execution.artifact_dir}` : "";
          showToast(`已校验回传 ${view.execution.pulled_artifacts.length} 项产物${dirSuffix}`);
        }
        render({ autoScrollOutput: true });
        void refreshNow({ silent: true });
      }
    } catch (err: any) {
      if (jobId !== consoleUi.jobId || generation !== pollGeneration) return;
      if (String(err?.message).includes("未找到控制台任务")) {
        consoleUi.jobStatus = "interrupted";
        consoleUi.interrupting = false;
        consoleUi.reconnecting = false;
        showToast("服务未找到此任务，请核对实例状态。未重新提交代码。", true);
      } else {
        consoleUi.reconnecting = true;
        scheduleJobPoll(Math.min(8000, Math.max(1000, delay * 2)));
      }
      render();
    }
  }, delay);
}

async function refreshRemoteFiles(newPath?: string) {
  captureInputs();
  if (newPath) consoleUi.remotePath = newPath;
  consoleUi.filesLoading = true;
  consoleUi.confirmDeletePath = null;
  render();
  try {
    const res = await transport.callTool("colab_list_files", {
      path: consoleUi.remotePath,
      session: consoleUi.fileSession,
    });
    consoleUi.files = res.items || [];
    consoleUi.remotePath = res.path || consoleUi.remotePath;
  } catch (err: any) {
    showToast(err?.message || "读取云端目录失败", true);
  } finally {
    consoleUi.filesLoading = false;
    render();
  }
}

function renderAlertsBar(snap: Snapshot): string {
  const parts: string[] = [];
  if (isConsoleJobRunning() && activeTab !== "console") {
    const targetDesc = consoleUi.execution?.hardware
      ? `${consoleUi.execution.hardware} (${consoleUi.execution.session || consoleUi.execution.target || ""})`
      : consoleUi.target === "local"
      ? "本机 Python / RTX"
      : "云端实例";
    parts.push(`
      <div class="banner banner-info">
        <div class="banner-body">
          ${ICONS.terminal}
          <span><strong>控制台任务后台运行中：</strong>目标 <span class="mono">${esc(targetDesc)}</span> · 已运行 ${consoleUi.elapsedSec.toFixed(1)}s</span>
        </div>
        <button class="btn btn-primary btn-sm" data-action="go-tab" data-tab="console">${ICONS.terminal}<span>查看实时输出</span></button>
      </div>
    `);
  }
  if (snap.alerts?.low_balance?.active) {
    const lb = snap.alerts.low_balance;
    parts.push(`
      <div class="banner banner-warn">
        <div class="banner-body">
          ${ICONS.alert}
          <span><strong>低算力余额预警：</strong>当前账号仅剩 <span class="mono">${lb.balance} CU</span>（低于预警线 ${lb.threshold} CU）</span>
        </div>
      </div>
    `);
  }
  for (const ir of snap.alerts?.idle_runtimes || []) {
    parts.push(`
      <div class="banner banner-warn">
        <div class="banner-body">
          ${ICONS.shield}
          <span>
            <strong>实例闲置防忘关机提醒：</strong>云端 <span class="mono">${esc(ir.hardware)} (${esc(ir.name)})</span> 已空闲 ${ir.idle_minutes} 分钟${
              ir.auto_stop_minutes > 0 ? `，将在达到 ${ir.auto_stop_minutes} 分钟时自动停机` : ""
            }
          </span>
        </div>
        <button class="btn btn-danger btn-sm" data-action="rt-stop-ask" data-account="${esc(snap.cloud.account_id || "")}" data-endpoint="${esc(ir.endpoint)}">${ICONS.stop}<span>选择停机</span></button>
      </div>
    `);
  }
  return parts.join("");
}

function render(opts: { autoScrollOutput?: boolean } = {}) {
  const root = document.getElementById("root");
  if (!root) return;

  if (!snapshot) {
    root.innerHTML = `<div class="shell"><div class="panel flex-row">${ICONS.refresh}<span>${
      loading ? "正在探测本机 NVIDIA 显卡与 Google Colab 多账号算力池..." : `连接中断，请从工作台入口重新打开。<button class="btn" data-action="refresh">重试</button>`
    }</span></div></div>`;
    return;
  }

  // Inputs are captured on edit. Reading the old form here would restore a cleared approval.

  const prevOut = document.getElementById("console-output-box") || document.querySelector(".output-box");
  const prevOutScrollTop = prevOut ? prevOut.scrollTop : 0;
  const prevOutNearBottom = prevOut
    ? prevOut.scrollHeight - prevOut.scrollTop - prevOut.clientHeight <= 44
    : true;

  const prevDrawer = document.querySelector(".drawer-body") || document.querySelector(".drawer-panel");
  const prevDrawerScrollTop = prevDrawer ? prevDrawer.scrollTop : 0;

  let prevFocus: {
    id: string;
    selStart: number | null;
    selEnd: number | null;
    selDir: "forward" | "backward" | "none" | null;
  } | null = null;
  const activeEl = document.activeElement as
    | HTMLInputElement
    | HTMLTextAreaElement
    | HTMLSelectElement
    | null;
  if (
    activeEl &&
    activeEl.id &&
    ["INPUT", "TEXTAREA", "SELECT"].includes(activeEl.tagName)
  ) {
    const hasSelection =
      activeEl.tagName === "TEXTAREA" ||
      (activeEl.tagName === "INPUT" &&
        !["checkbox", "radio", "range", "number"].includes((activeEl as HTMLInputElement).type));
    prevFocus = {
      id: activeEl.id,
      selStart: hasSelection ? (activeEl as HTMLInputElement).selectionStart : null,
      selEnd: hasSelection ? (activeEl as HTMLInputElement).selectionEnd : null,
      selDir: hasSelection ? (activeEl as HTMLInputElement).selectionDirection : null,
    };
  }

  const accDisp = snapshot.cloud.authenticated
    ? snapshot.cloud.label || snapshot.cloud.email || "已连接"
    : "未登录";
  const totalAcc = snapshot.accounts?.total_accounts ?? 0;
  const otherBurningCount = snapshot.accounts?.other_burning_accounts?.length ?? 0;
  const activeCount = snapshot.cloud.assignments.length;
  const jobRunning = isConsoleJobRunning();
  const isLightTheme = document.documentElement.dataset.theme === "light";
  publishGuardState();

  let mainBody = "";
  if (activeTab === "overview") mainBody = renderOverviewTab(snapshot, overviewUi);
  else if (activeTab === "fleet") mainBody = renderFleet(snapshot, accountsUi, fleetFilter);
  else if (activeTab === "router") mainBody = renderRouterTab(snapshot, routerUi);
  else mainBody = renderConsoleTab(snapshot, consoleUi);

  root.innerHTML = `
    <div class="shell">
      <header class="topbar">
        <div class="brand">
          ${ICONS.brandLogo}
          <div class="brand-copy">
            <div class="brand-title">ColabPilot</div>
            <div class="brand-sub">云算领航 v${esc(snapshot.version)} · <span id="topbar-sync-time">${esc(snapshot.timestamp.slice(11, 19))} UTC</span></div>
          </div>
        </div>

        <nav class="tabs" aria-label="主导航">
          <button class="tab-btn ${activeTab === "overview" ? "active" : ""}" data-action="go-tab" data-tab="overview">
            ${ICONS.server}
            <span>算力总览</span>
            <span class="tab-badge ${activeCount > 0 ? "has-active" : ""}">${activeCount}</span>
          </button>
          <button class="tab-btn ${activeTab === "fleet" ? "active" : ""}" data-action="go-tab" data-tab="fleet">
            ${ICONS.cloud}
            <span>算力中心</span>
          </button>
          <button class="tab-btn ${activeTab === "router" ? "active" : ""}" data-action="go-tab" data-tab="router">
            ${ICONS.compass}
            <span>智能选卡</span>
          </button>
          <button class="tab-btn ${activeTab === "console" ? "active" : ""}" data-action="go-tab" data-tab="console">
            ${ICONS.terminal}
            <span>控制台</span>
            ${jobRunning ? `<span class="tab-badge has-active">运行中</span>` : ""}
          </button>
        </nav>

        <div class="top-actions">
          <button class="btn btn-sm account-btn" data-action="open-account-drawer" title="切换或管理多 Google Colab 账号">
            <span class="dot ${snapshot.cloud.authenticated ? "dot-local" : "dot-danger"}"></span>
            <span class="account-name">${esc(accDisp)}${totalAcc > 1 ? ` (${totalAcc})` : ""}</span>
            ${otherBurningCount > 0 ? `<span class="account-burn-dot" title="其他账号有活跃计费实例"></span>` : ""}
            ${ICONS.chevronDown}
          </button>
          <button class="btn icon-btn ${loading || refreshing ? "is-spinning" : ""}" data-action="refresh" title="立即刷新本地显卡与云端状态" aria-label="刷新状态">
            ${ICONS.refresh}
          </button>
          <button class="btn icon-btn" data-action="toggle-theme" title="${isLightTheme ? "切换到深色主题" : "切换到浅色主题"}" aria-label="切换主题">
            ${ICONS.theme}
          </button>
          <button class="btn icon-btn" data-action="open-settings" title="打开成本守卫与插件偏好设置" aria-label="打开设置">
            ${ICONS.settings}
          </button>
        </div>
      </header>

      ${activeTab === "fleet" ? "" : renderOtherAccountsBurnBanner(snapshot, accountsUi)}
      ${refreshFailed ? '<div class="banner banner-warn" role="status">刷新失败，当前显示上一次的结果。请重试并核对计费状态。</div>' : ""}
      ${renderAlertsBar(snapshot)}

      <main>${mainBody}</main>
    </div>

    ${renderAccountDrawer(snapshot, accountsUi)}
    ${renderSettingsDrawer(snapshot, settingsUi)}
    ${renderUpdatePopup(snapshot, copiedKey)}
  `;

  hasRenderedSnapshot = true;

  // Restore .output-box scroll (auto-scroll to bottom when streaming new output and user was near bottom)
  const nextOut = document.getElementById("console-output-box") || document.querySelector(".output-box");
  if (nextOut) {
    if (opts.autoScrollOutput && prevOutNearBottom) {
      nextOut.scrollTop = nextOut.scrollHeight;
    } else if (prevOut) {
      nextOut.scrollTop = prevOutScrollTop;
    }
  }

  // Restore drawer scroll position
  const nextDrawer = document.querySelector(".drawer-body") || document.querySelector(".drawer-panel");
  if (nextDrawer && prevDrawer) {
    nextDrawer.scrollTop = prevDrawerScrollTop;
  }

  // Restore active input focus & cursor position
  if (prevFocus) {
    const nextEl = document.getElementById(prevFocus.id) as
      | HTMLInputElement
      | HTMLTextAreaElement
      | HTMLSelectElement
      | null;
    if (nextEl && !nextEl.disabled) {
      try {
        nextEl.focus({ preventScroll: true });
        if (prevFocus.selStart !== null && prevFocus.selEnd !== null && "setSelectionRange" in nextEl) {
          nextEl.setSelectionRange(prevFocus.selStart, prevFocus.selEnd, prevFocus.selDir || undefined);
        }
      } catch {
        // Ignore focus errors on unsupported input types
      }
    }
  }
}

// Browser file picker & form change handler
document.addEventListener("change", (ev) => {
  const el = ev.target as HTMLInputElement | HTMLSelectElement | null;
  if (!el) return;

  if (el.id === "hidden-file-picker") {
    const fileInput = el as HTMLInputElement;
    const file = fileInput.files?.[0];
    fileInput.value = "";
    if (!file) return;
    if (file.size > 20 * 1024 * 1024) {
      showToast("网页直传限 20 MB 以内，大文件请展开「本机路径同步」直接上传", true);
      return;
    }
    const reader = new FileReader();
    consoleUi.uploading = true;
    render();
    reader.onload = async () => {
      try {
        const resStr = String(reader.result || "");
        const b64 = resStr.includes(",") ? resStr.split(",", 2)[1] : resStr;
        await transport.callTool("app_upload_file", {
          filename: file.name,
          data_b64: b64,
          remote_dir: consoleUi.remotePath,
          session: consoleUi.fileSession,
        });
        showToast(`已上传 ${file.name} 至 ${consoleUi.remotePath}`);
        await refreshRemoteFiles();
      } catch (err: any) {
        showToast(err?.message || "上传失败", true);
      } finally {
        consoleUi.uploading = false;
        render();
      }
    };
    reader.readAsDataURL(file);
    return;
  }

  if (
    el.id === "cr-highmem" ||
    el.id === "cr-confirm" ||
    el.id === "cr-account" ||
    el.id === "con-target" ||
    el.id === "con-autostop"
  ) {
    captureInputs();
    if (el.id === "cr-highmem" || el.id === "cr-account") {
      overviewUi.createConfirmed = false;
      overviewUi.gateReason = "";
    }
    render();
  } else if (el.id === "con-account") {
    consoleUi.account = el.value;
  } else if (el.id === "con-highmem") {
    consoleUi.highMem = (el as HTMLInputElement).checked;
  } else if (el.id === "local-incremental") {
    consoleUi.incrementalSync = (el as HTMLInputElement).checked;
  } else if (el.id === "quick-bday") {
    overviewUi.quickBillingDay = el.value;
  } else if (el.id === "sim-task") routerUi.taskType = el.value;
  else if (el.id === "sim-precision") routerUi.precision = el.value;
  else if (el.id === "sim-account") routerUi.account = el.value;
  else if (el.id === "sim-model-b") routerUi.modelSizeB = Number(el.value || 7);
  else if (el.id === "sim-use-model") {
    routerUi.useModelMode = (el as HTMLInputElement).checked;
    render();
  } else if (el.id === "sim-bf16") routerUi.requiresBf16 = (el as HTMLInputElement).checked;
  else if (el.id === "sim-highmem") routerUi.highMem = (el as HTMLInputElement).checked;
  else if (el.id === "sim-prefer-local") routerUi.preferLocal = (el as HTMLInputElement).checked;
  else if (el.id === "file-session") {
    consoleUi.fileSession = el.value;
    void refreshRemoteFiles();
  }
});

// Live input draft capture & flicker-free range slider label updates
document.addEventListener("input", (ev) => {
  const el = ev.target as HTMLInputElement | HTMLTextAreaElement | null;
  if (!el) return;
  captureInputs();
  if (el.id === "sim-vram") {
    routerUi.vramGb = Number(el.value);
    el.style.setProperty("--range-pct", `${(routerUi.vramGb / 96) * 100}%`);
    const lbl = document.getElementById("sim-vram-val");
    if (lbl) lbl.textContent = `${routerUi.vramGb} GB`;
  } else if (el.id === "sim-minutes") {
    routerUi.minutes = Number(el.value);
    el.style.setProperty("--range-pct", `${((routerUi.minutes - 1) / 119) * 100}%`);
    const lbl = document.getElementById("sim-minutes-val");
    if (lbl) lbl.textContent = `${routerUi.minutes} 分钟`;
  } else if (el.id === "con-code") {
    consoleUi.code = el.value;
  } else if (el.id === "quick-mcu") {
    overviewUi.quickMonthlyCu = el.value;
  } else if (el.id === "file-remote-path") {
    consoleUi.remotePath = el.value;
  } else if (el.id === "con-pull-artifacts") {
    consoleUi.pullArtifacts = el.value;
  } else if (el.id === "local-upload-path") {
    consoleUi.localUploadPath = el.value;
  } else if (el.id === "local-download-dir") {
    consoleUi.localDownloadDir = el.value;
  }
});

document.addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter" && activeTab === "console") {
    ev.preventDefault();
    void startConsoleRun();
  }
});

document.addEventListener("click", async (ev) => {
  const rawTarget = ev.target as HTMLElement | null;
  if (!rawTarget) return;
  if (rawTarget.dataset.action === "close-backdrop") {
    accountsUi.drawerOpen = false;
    settingsUi.drawerOpen = false;
    render();
    return;
  }
  const btn = rawTarget.closest("[data-action]") as HTMLElement | null;
  if (!btn) return;
  const action = btn.dataset.action;

  if (action === "open-external") {
    const url = btn.dataset.url || (btn as HTMLAnchorElement).href;
    if (url && transport.mode === "mcp-app") {
      ev.preventDefault();
      await transport.openExternal(url);
    }
    return;
  }

  captureInputs();

  if (action === "refresh") {
    await refreshNow();
  } else if (action === "refresh-pricing") {
    await refreshNow({ refreshPricing: true });
  } else if (action === "refresh-all-accounts") {
    await refreshNow({ allAccounts: true });
  } else if (action === "toggle-theme") {
    const nextTheme = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = nextTheme;
    try {
      localStorage.setItem("cp-theme", nextTheme);
    } catch {
      // Ignore storage failures in private webview mode
    }
    render();
  } else if (action === "fleet-filter") {
    fleetFilter = btn.dataset.filter as FleetFilter;
    accountsUi.confirmOtherStop = null;
    render();
  } else if (action === "go-tab") {
    accountsUi.confirmOtherStop = null;
    activeTab = (btn.dataset.tab as any) || "overview";
    render();
  } else if (action === "open-account-drawer") {
    accountsUi.drawerOpen = true;
    render();
  } else if (action === "close-account-drawer") {
    accountsUi.drawerOpen = false;
    render();
  } else if (action === "open-settings") {
    openSettingsDrawer();
  } else if (action === "close-settings-drawer") {
    settingsUi.drawerOpen = false;
    render();
  } else if (action === "console-use-local") {
    consoleUi.target = "local";
    consoleUi.account = "";
    consoleUi.highMem = false;
    activeTab = "console";
    render();
  } else if (action === "restart-local-kernel") {
    if (overviewUi.restartingLocalKernel || consoleUi.restartingLocalKernel) return;
    overviewUi.restartingLocalKernel = true;
    consoleUi.restartingLocalKernel = true;
    render();
    try {
      await transport.callTool("restart_local_kernel", { session: "local" });
      showToast("已重启本机常驻 Python 内核，变量与显存已清空");
      await refreshNow({ silent: true });
    } catch (err: any) {
      showToast(err?.message || "重启本机内核失败", true);
    } finally {
      overviewUi.restartingLocalKernel = false;
      consoleUi.restartingLocalKernel = false;
      render();
    }
  } else if (action === "toggle-batches") {
    overviewUi.showBatches = !overviewUi.showBatches;
    render();
  } else if (action === "open-billing-edit") {
    const ren = snapshot?.cloud.renewal;
    overviewUi.quickBillingDay = String(ren?.billing_day || new Date().getDate());
    overviewUi.quickMonthlyCu = String(ren?.monthly_grant_units || 100);
    overviewUi.editingBilling = true;
    render();
  } else if (action === "cancel-billing-edit") {
    overviewUi.editingBilling = false;
    render();
  } else if (action === "fill-quick-mcu") {
    const nextVal = btn.dataset.val || "100";
    overviewUi.quickMonthlyCu = nextVal;
    const inp = document.getElementById("quick-mcu") as HTMLInputElement | null;
    if (inp) inp.value = nextVal;
    render();
  } else if (action === "save-quick-billing") {
    const day = Number(overviewUi.quickBillingDay);
    const cu = Number(overviewUi.quickMonthlyCu || 100);
    if (!Number.isInteger(day) || day < 1 || day > 31) {
      showToast("请选择 1~31 之间的每月发放日", true);
      return;
    }
    if (!Number.isFinite(cu) || cu < 1 || cu > 100000) {
      showToast("每月发放额度需为 1~100000 之间的正数", true);
      return;
    }
    overviewUi.savingBilling = true;
    render();
    try {
      const res = await transport.callTool("app_update_settings", {
        billing_day: day,
        monthly_grant_units: Math.round(cu),
      });
      if (res.snapshot) applySnapshot(res.snapshot);
      overviewUi.editingBilling = false;
      showToast(`已设置每月 ${day} 日发放 ${Math.round(cu)} CU`);
    } catch (err: any) {
      showToast(err?.message || "保存发放日失败", true);
    } finally {
      overviewUi.savingBilling = false;
      render();
    }
  } else if (action === "clear-quick-billing") {
    overviewUi.savingBilling = true;
    render();
    try {
      const res = await transport.callTool("app_update_settings", {
        billing_day: 0,
      });
      if (res.snapshot) applySnapshot(res.snapshot);
      overviewUi.editingBilling = false;
      showToast("已清除手动发放日，改回自动检测");
    } catch (err: any) {
      showToast(err?.message || "清除发放日失败", true);
    } finally {
      overviewUi.savingBilling = false;
      render();
    }
  } else if (action === "onboard-begin" || action === "begin-oauth") {
    const label = action === "onboard-begin" ? overviewUi.onboardLabel : accountsUi.addLabelDraft;
    try {
      const res = await transport.callTool("app_colab_auth", { action: "begin", label });
      if (action === "onboard-begin") overviewUi.onboardAuthUrl = res.auth_url;
      else accountsUi.authUrl = res.auth_url;
      await transport.openExternal(res.auth_url);
      render();
    } catch (err: any) {
      showToast(err?.message || "生成授权链接失败", true);
    }
  } else if (action === "onboard-complete" || action === "complete-oauth") {
    const code = action === "onboard-complete" ? overviewUi.onboardCode : accountsUi.authCodeDraft;
    const label = action === "onboard-complete" ? overviewUi.onboardLabel : accountsUi.addLabelDraft;
    accountsUi.busy = true;
    render();
    try {
      const res = await transport.callTool("app_colab_auth", { action: "complete", code, label });
      overviewUi.onboardAuthUrl = null;
      overviewUi.onboardCode = "";
      accountsUi.authUrl = null;
      accountsUi.authCodeDraft = "";
      if (res.snapshot) applySnapshot(res.snapshot);
      showToast(`已成功连接账号 ${res.email}`);
    } catch (err: any) {
      showToast(err?.message || "授权失败", true);
    } finally {
      accountsUi.busy = false;
      render();
    }
  } else if (action === "switch-account") {
    const acc = btn.dataset.account || "";
    try {
      const res = await transport.callTool("app_colab_auth", { action: "switch", account: acc });
      overviewUi.editingBilling = false;
      overviewUi.confirmStopEndpoint = null;
      overviewUi.confirmStopForce = false;
      accountsUi.confirmOtherStop = null;
      if (res.snapshot) applySnapshot(res.snapshot);
      if (activeTab === "fleet" && btn.dataset.tab === "overview") activeTab = "overview";
      showToast(`已切换至账号 ${res.label || res.email}`);
    } catch (err: any) {
      showToast(err?.message || "切换账号失败", true);
    }
    render();
  } else if (action === "toggle-other-stop") {
    const acc = btn.dataset.account || "";
    accountsUi.expandedStopAccount = accountsUi.expandedStopAccount === acc ? null : acc;
    accountsUi.confirmOtherStop = null;
    render();
  } else if (action === "other-stop-ask") {
    const acc = btn.dataset.account || "";
    const ep = btn.dataset.endpoint || "";
    if (!acc || !ep) return;
    accountsUi.expandedStopAccount = acc;
    accountsUi.confirmOtherStop = { account: acc, endpoint: ep, force: false };
    render();
  } else if (action === "other-stop-cancel") {
    accountsUi.confirmOtherStop = null;
    render();
  } else if (action === "other-stop-confirm") {
    const acc = btn.dataset.account || "";
    const ep = btn.dataset.endpoint || "";
    const force = btn.dataset.force === "1";
    if (
      !acc ||
      !ep ||
      accountsUi.confirmOtherStop?.account !== acc ||
      accountsUi.confirmOtherStop?.endpoint !== ep ||
      accountsUi.confirmOtherStop?.force !== force
    ) {
      return;
    }
    const key = `${acc}::${ep}`;
    accountsUi.confirmOtherStop = null;
    accountsUi.stoppingOtherKey = key;
    render();
    try {
      const res = await transport.callTool("stop_colab_runtime", {
        account: acc,
        endpoint_or_name: ep,
        guarded: true,
        force,
      });
      if (res.snapshot) applySnapshot(res.snapshot);
      else await refreshNow({ allAccounts: true, silent: true });
      showToast(`已请求释放账号 ${acc} 的实例 ${ep}，请复核计费速率`);
    } catch (err: any) {
      const msg = String(err?.message || "跨账号停机失败");
      if (!force && (msg.includes("执行任务") || msg.includes("强制停机"))) {
        accountsUi.expandedStopAccount = acc;
        accountsUi.confirmOtherStop = { account: acc, endpoint: ep, force: true };
      }
      showToast(msg, true);
    } finally {
      accountsUi.stoppingOtherKey = null;
      render();
    }
  } else if (action === "start-rename-account") {
    accountsUi.editingAccount = btn.dataset.account || null;
    accountsUi.editLabelDraft = btn.dataset.label || "";
    render();
  } else if (action === "cancel-rename-account") {
    accountsUi.editingAccount = null;
    render();
  } else if (action === "save-rename-account") {
    try {
      const res = await transport.callTool("app_colab_auth", {
        action: "rename",
        account: btn.dataset.account || "",
        label: accountsUi.editLabelDraft,
      });
      accountsUi.editingAccount = null;
      if (res.snapshot) applySnapshot(res.snapshot);
      showToast("已更新账号备注");
    } catch (err: any) {
      showToast(err?.message || "修改备注失败", true);
    }
    render();
  } else if (action === "ask-signout-account") {
    accountsUi.confirmRemoveAccount = btn.dataset.account || null;
    render();
  } else if (action === "cancel-signout-account") {
    accountsUi.confirmRemoveAccount = null;
    render();
  } else if (action === "confirm-signout-account") {
    try {
      const res = await transport.callTool("app_colab_auth", {
        action: "sign_out",
        account: btn.dataset.account || "",
      });
      accountsUi.confirmRemoveAccount = null;
      if (res.snapshot) applySnapshot(res.snapshot);
      showToast("已移除该账号本地凭据");
    } catch (err: any) {
      showToast(err?.message || "移除账号失败", true);
    }
    render();
  } else if (action === "duration") {
    overviewUi.minutes = Number(btn.dataset.minutes);
    overviewUi.createConfirmed = false;
    overviewUi.gateReason = "";
    render();
  } else if (action === "pick-chip" || action === "open-create-default") {
    if (overviewUi.busyAction) return;
    overviewUi.selectedGpu = btn.dataset.gpu || snapshot?.preferences.default_accelerator || "T4";
    overviewUi.createOpen = true;
    overviewUi.createAccount = "";
    overviewUi.createHighMem = false;
    overviewUi.createConfirmed = false;
    overviewUi.gateReason = "";
    render();
    document.getElementById("create-panel")?.focus();
  } else if (action === "close-create-rt") {
    overviewUi.createOpen = false;
    render();
  } else if (action === "toggle-cr-adv") {
    overviewUi.advancedOpen = !overviewUi.advancedOpen;
    render();
  } else if (action === "submit-create-rt") {
    if (overviewUi.busyAction) return;
    overviewUi.busyAction = "create";
    render();
    try {
      const pkgs = overviewUi.packages
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const env = parseEnvText(overviewUi.envText);
      const res = await transport.callTool("create_colab_runtime", {
        accelerator: overviewUi.selectedGpu,
        name: overviewUi.createName,
        account: overviewUi.createAccount || undefined,
        high_mem: overviewUi.createHighMem,
        confirmed: overviewUi.createConfirmed,
        estimated_minutes: overviewUi.minutes,
        work_dir: overviewUi.workDir,
        packages: pkgs.length ? pkgs : undefined,
        env,
        startup_code: overviewUi.startupCode,
      });
      if (res.requires_confirmation) {
        overviewUi.gateReason = res.message || "需要确认本次预算";
        overviewUi.createConfirmed = false;
        showToast(overviewUi.gateReason, true);
      } else {
        overviewUi.createOpen = false;
        showToast(`已成功创建 Colab ${res.hardware} (${res.session})`);
        await refreshNow({ silent: true });
      }
    } catch (err: any) {
      showToast(err?.message || "新建服务器失败", true);
    } finally {
      overviewUi.busyAction = null;
      render();
    }
  } else if (action === "rt-copy-ep") {
    const ep = btn.dataset.endpoint || "";
    if (ep) await copyText(ep, `ep:${ep}`, "已复制 Endpoint ID");
  } else if (action === "rt-to-console") {
    const sess = btn.dataset.session || "";
    consoleUi.target = `session:${sess}`;
    consoleUi.account = "";
    consoleUi.highMem = false;
    activeTab = "console";
    render();
  } else if (action === "rt-to-files") {
    const sess = btn.dataset.session || "";
    consoleUi.fileSession = sess;
    activeTab = "console";
    await refreshRemoteFiles("/content");
  } else if (action === "rt-probe") {
    const sess = btn.dataset.session || "";
    if (!sess || overviewUi.probingSessions[sess]) return;
    overviewUi.probingSessions[sess] = true;
    render();
    try {
      await transport.callTool("inspect_colab_runtime", { session: sess });
      showToast(`已完成 ${sess} 实时硬件与显存探测`);
      await refreshNow({ silent: true });
    } catch (err: any) {
      showToast(err?.message || "硬件探针失败", true);
    } finally {
      delete overviewUi.probingSessions[sess];
      render();
    }
  } else if (action === "rt-restart") {
    const sess = btn.dataset.session || "";
    if (!sess || overviewUi.restartingSessions[sess]) return;
    overviewUi.restartingSessions[sess] = true;
    render();
    try {
      await transport.callTool("restart_colab_kernel", { session: sess });
      showToast(`已重启 ${sess} 远程 Python 内核（显存已释放）`);
    } catch (err: any) {
      showToast(err?.message || "重启内核失败", true);
    } finally {
      delete overviewUi.restartingSessions[sess];
      render();
    }
  } else if (action === "rt-stop-ask") {
    const ep = btn.dataset.endpoint || null;
    activeTab = "overview";
    overviewUi.confirmStopEndpoint = ep;
    overviewUi.confirmStopForce = false;
    render();
    if (ep) {
      document.getElementById(`rt-card-${ep}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    document.querySelector<HTMLElement>('[data-action="rt-stop-cancel"]')?.focus();
  } else if (action === "rt-stop-cancel") {
    overviewUi.confirmStopEndpoint = null;
    overviewUi.confirmStopForce = false;
    render();
  } else if (action === "rt-stop-confirm") {
    const ep = btn.dataset.endpoint;
    const acc = btn.dataset.account || snapshot?.cloud.account_id || "";
    const force = btn.dataset.force === "1";
    if (!ep || !acc || acc !== snapshot?.cloud.account_id || ep !== overviewUi.confirmStopEndpoint || force !== overviewUi.confirmStopForce) return;
    overviewUi.confirmStopEndpoint = null;
    overviewUi.confirmStopForce = false;
    overviewUi.stoppingEndpoints[ep] = true;
    render();
    try {
      const res = await transport.callTool("stop_colab_runtime", {
        account: acc,
        endpoint_or_name: ep,
        guarded: true,
        force,
      });
      if (res.snapshot) applySnapshot(res.snapshot);
      else await refreshNow({ silent: true });
      showToast(`已请求释放实例 ${ep}，请复核计费速率`);
    } catch (err: any) {
      const msg = String(err?.message || "停机失败");
      if (!force && (msg.includes("执行任务") || msg.includes("强制停机"))) {
        overviewUi.confirmStopEndpoint = ep;
        overviewUi.confirmStopForce = true;
      }
      showToast(msg, true);
    } finally {
      delete overviewUi.stoppingEndpoints[ep];
      render();
    }
  } else if (action === "sim-preset") {
    const p = btn.dataset.preset;
    routerUi.useModelMode = false;
    routerUi.preferLocal = false;
    routerUi.highMem = false;
    if (p === "local_fast") {
      routerUi.taskType = "inference";
      routerUi.vramGb = 4;
      routerUi.minutes = 8;
      routerUi.requiresBf16 = false;
    } else if (p === "t4_quant") {
      routerUi.taskType = "inference";
      routerUi.vramGb = 11;
      routerUi.minutes = 15;
      routerUi.requiresBf16 = false;
    } else if (p === "l4_bf16") {
      routerUi.taskType = "diffusion";
      routerUi.vramGb = 18;
      routerUi.minutes = 18;
      routerUi.requiresBf16 = true;
    } else if (p === "a100_lora") {
      routerUi.taskType = "finetune";
      routerUi.vramGb = 34;
      routerUi.minutes = 35;
      routerUi.requiresBf16 = true;
    }
    routerUi.loading = true;
    render();
    try {
      const res = await transport.callTool("recommend_compute", {
        task_type: routerUi.taskType,
        estimated_vram_gb: routerUi.vramGb,
        estimated_minutes: routerUi.minutes,
        requires_bf16: routerUi.requiresBf16,
        account: routerUi.account,
      });
      routerUi.result = res.recommendation;
    } catch (err: any) {
      showToast(err?.message || "选卡评估失败", true);
    } finally {
      routerUi.loading = false;
      render();
    }
  } else if (action === "run-sim") {
    routerUi.loading = true;
    render();
    try {
      const args: Record<string, any> = {
        task_type: routerUi.taskType,
        estimated_minutes: routerUi.minutes,
        requires_bf16: routerUi.requiresBf16,
        prefer_local: routerUi.preferLocal,
        high_mem: routerUi.highMem,
        account: routerUi.account,
      };
      if (routerUi.useModelMode) {
        args.model_size_b = routerUi.modelSizeB;
        args.precision = routerUi.precision;
      } else {
        args.estimated_vram_gb = routerUi.vramGb;
      }
      const res = await transport.callTool("recommend_compute", args);
      routerUi.result = res.recommendation;
    } catch (err: any) {
      showToast(err?.message || "选卡评估失败", true);
    } finally {
      routerUi.loading = false;
      render();
    }
  } else if (action === "sim-to-console" && routerUi.result) {
    const rec = routerUi.result;
    if (rec.target === "local") {
      consoleUi.target = "local";
      consoleUi.account = "";
      consoleUi.highMem = false;
    } else {
      const recAccRaw = rec.recommended_account || "";
      const accounts = snapshot?.accounts?.items || [];
      const matchedAcc = recAccRaw
        ? accounts.find((a) => a.account_id === recAccRaw || a.email === recAccRaw)
        : null;
      const resolvedAcc = matchedAcc ? matchedAcc.account_id : recAccRaw;
      const wantHw = (rec.accelerator || "T4").toUpperCase();
      const wantHighMem = Boolean(rec.high_mem);
      const isCurrentAccount =
        !resolvedAcc ||
        resolvedAcc === snapshot?.cloud?.account_id ||
        resolvedAcc === snapshot?.cloud?.email ||
        resolvedAcc === snapshot?.accounts?.active_account;
      const matchingIdle = isCurrentAccount
        ? (snapshot?.cloud?.assignments || []).find((a) => {
            if ((a.hardware || "").toUpperCase() !== wantHw) return false;
            if (a.watchdog?.busy) return false;
            if (wantHighMem && !(a.shape || "").toLowerCase().includes("high")) return false;
            return true;
          })
        : undefined;

      consoleUi.target = matchingIdle
        ? `session:${matchingIdle.name}`
        : `auto:${rec.accelerator || "T4"}`;
      consoleUi.account = resolvedAcc;
      consoleUi.highMem = wantHighMem;
    }
    activeTab = "console";
    render();
  } else if (action === "sim-open-create") {
    const rec = routerUi.result;
    const recAccRaw = rec?.recommended_account || "";
    const accounts = snapshot?.accounts?.items || [];
    const matchedAcc = recAccRaw
      ? accounts.find((a) => a.account_id === recAccRaw || a.email === recAccRaw)
      : null;
    overviewUi.selectedGpu = btn.dataset.gpu || rec?.accelerator || "T4";
    overviewUi.createAccount = matchedAcc ? matchedAcc.account_id : recAccRaw;
    overviewUi.createHighMem = Boolean(rec?.high_mem);
    overviewUi.createOpen = true;
    overviewUi.createConfirmed = false;
    overviewUi.gateReason = "";
    overviewUi.minutes = routerUi.minutes;
    activeTab = "overview";
    render();
    document.getElementById("create-panel")?.focus();
  } else if (action === "snippet") {
    const kind = btn.dataset.kind;
    if (kind === "gpu") {
      consoleUi.code =
        "import platform, subprocess\nprint('节点系统:', platform.platform())\nr = subprocess.run(['nvidia-smi'], capture_output=True, text=True)\nprint(r.stdout or '当前为纯 CPU 环境')";
    } else if (kind === "torch") {
      consoleUi.code =
        "import time, torch\ndev = 'cuda' if torch.cuda.is_available() else 'cpu'\nprint('PyTorch:', torch.__version__, '| Device:', torch.cuda.get_device_name(0) if dev == 'cuda' else 'CPU')\nx = torch.randn(3072, 3072, device=dev)\nif dev == 'cuda': torch.cuda.synchronize()\nt0 = time.perf_counter()\n_ = x @ x\nif dev == 'cuda': torch.cuda.synchronize()\nprint(f'3072x3072 矩阵乘法耗时: {(time.perf_counter() - t0) * 1000:.2f} ms')";
    } else if (kind === "plot") {
      consoleUi.code =
        "import matplotlib.pyplot as plt\nimport numpy as np\nx = np.linspace(0, 8, 200)\nplt.figure(figsize=(6, 3.2))\nplt.plot(x, np.sin(x), label='sin(x)', color='#10b981', linewidth=2)\nplt.plot(x, np.cos(x), label='cos(x)', color='#38bdf8', linestyle='--')\nplt.title('ColabPilot Matplotlib Preview')\nplt.legend()\nplt.grid(alpha=0.25)\nplt.tight_layout()\nplt.show()";
    } else if (kind === "disk") {
      consoleUi.code = "!df -h && ls -la";
    }
    render();
  } else if (action === "con-clear-code") {
    consoleUi.code = "";
    render();
  } else if (action === "con-clear-output") {
    const oldId = consoleUi.jobId;
    consoleUi.execution = null;
    consoleUi.jobStatus = null;
    consoleUi.jobId = null;
    consoleUi.job = null;
    consoleUi.recoveredNotice = null;
    if (oldId) {
      void transport.callTool("app_console_job", { action: "dismiss", job_id: oldId }).catch(() => {});
    }
    render();
  } else if (action === "con-enqueue") {
    await changeQueue();
  } else if (action === "con-dequeue" && btn.dataset.item) {
    await changeQueue(btn.dataset.item);
  } else if (action === "con-run") {
    await startConsoleRun();
  } else if (action === "con-interrupt" && consoleUi.jobId) {
    consoleUi.interrupting = true;
    render();
    try {
      await transport.callTool("app_console_job", {
        action: "interrupt",
        job_id: consoleUi.jobId,
      });
      showToast("已请求中断，后续步骤将不再执行");
    } catch (err: any) {
      consoleUi.interrupting = false;
      showToast(err?.message || "中断失败", true);
      render();
    }
  } else if (action === "copy-output") {
    await copyText(buildCombinedConsoleText(consoleUi.execution), "console-out");
  } else if (action === "copy-artifact-dir") {
    const p = btn.dataset.path || "";
    if (p) await copyText(p, "artifact-dir", "已复制产物目录路径");
  } else if (action === "copy-client-setup") {
    const name = btn.dataset.client;
    if (name === "claude" || name === "codex") {
      const command = snapshot?.client_setup?.[name];
      if (command) await copyText(command, `setup-${name}`, "已复制接入命令，请在本机终端执行");
    }
  } else if (action === "copy-update-cmd") {
    const cmd = getUpdateCommand(snapshot?.local?.host_os);
    await copyText(cmd, "update-cmd", `已复制更新命令：${cmd}`);
  } else if (action === "refill-history") {
    const idx = Number(btn.dataset.idx);
    const entry = snapshot?.console_history?.[idx];
    if (entry) {
      consoleUi.code = entry.code;
      showToast("已回填历史代码");
      render();
    }
  } else if (action === "file-refresh") {
    await refreshRemoteFiles();
  } else if (action === "file-cd") {
    await refreshRemoteFiles(btn.dataset.path || "/content");
  } else if (action === "file-pick-browser") {
    (document.getElementById("hidden-file-picker") as HTMLInputElement | null)?.click();
  } else if (action === "toggle-local-sync") {
    consoleUi.localUploadOpen = !consoleUi.localUploadOpen;
    render();
  } else if (action === "submit-local-upload") {
    if (!consoleUi.localUploadPath.trim()) {
      showToast("请填写本机文件或项目目录的绝对路径", true);
      return;
    }
    consoleUi.uploading = true;
    render();
    try {
      const res = await transport.callTool("colab_upload_file", {
        local_path: consoleUi.localUploadPath.trim(),
        remote_path: consoleUi.remotePath,
        use_gitignore: consoleUi.useGitignore,
        incremental: consoleUi.incrementalSync,
        session: consoleUi.fileSession,
      });
      if (res.unchanged_files > 0) {
        showToast(
          `增量同步完成：上传 ${res.uploaded_files} 个变更文件，跳过 ${res.unchanged_files} 个未修改文件 -> ${res.remote_path}`
        );
      } else {
        showToast(`已同步 ${res.uploaded_files} 个文件至 ${res.remote_path}`);
      }
      await refreshRemoteFiles();
    } catch (err: any) {
      showToast(err?.message || "本机路径同步失败", true);
    } finally {
      consoleUi.uploading = false;
      render();
    }
  } else if (action === "file-copy-path") {
    const p = btn.dataset.path || "";
    await copyText(p, p);
  } else if (action === "file-download") {
    const p = btn.dataset.path || "";
    try {
      const res = await transport.callTool("colab_download_file", {
        remote_path: p,
        local_path: consoleUi.localDownloadDir.trim(),
        session: consoleUi.fileSession,
      });
      showToast(
        res.renamed
          ? `检测到同名历史文件，已自动重命名保存至：${res.local_path}`
          : `已下载至本机：${res.local_path}`
      );
    } catch (err: any) {
      showToast(err?.message || "下载失败", true);
    }
  } else if (action === "file-delete-ask") {
    consoleUi.confirmDeletePath = btn.dataset.path || null;
    render();
  } else if (action === "file-delete-cancel") {
    consoleUi.confirmDeletePath = null;
    render();
  } else if (action === "file-delete-confirm") {
    const p = btn.dataset.path || "";
    try {
      await transport.callTool("colab_delete_file", {
        remote_path: p,
        session: consoleUi.fileSession,
      });
      consoleUi.confirmDeletePath = null;
      showToast(`已删除云端路径 ${p}`);
      await refreshRemoteFiles();
    } catch (err: any) {
      showToast(err?.message || "删除失败", true);
    }
  } else if (action === "fill-mcu") {
    const val = btn.dataset.val || "100";
    settingsUi.monthlyCu = Number(val);
    const el = document.getElementById("st-mcu") as HTMLInputElement | null;
    if (el) el.value = val;
  } else if (action === "save-settings") {
    settingsUi.saving = true;
    render();
    try {
      const res = await transport.callTool("app_update_settings", {
        poll_interval_seconds: settingsUi.pollSec,
        default_accelerator: settingsUi.defaultHw,
        billing_day: settingsUi.billingDay,
        monthly_grant_units: settingsUi.monthlyCu,
        local_vram_margin_gb: settingsUi.localMarginGb,
        max_local_minutes: settingsUi.maxLocalMin,
        auto_approve_max_minutes: settingsUi.autoApproveMin,
        auto_approve_max_cu: settingsUi.autoApproveCu,
        idle_alert_minutes: settingsUi.idleAlertMin,
        idle_auto_stop_minutes: settingsUi.idleStopMin,
        low_balance_threshold: settingsUi.lowBalanceCu,
        console_history_limit: settingsUi.historyLimit,
        pricing_url: settingsUi.pricingUrl,
        local_python_path: settingsUi.localPythonPath,
        auto_failover_gpu: settingsUi.autoFailoverGpu,
        auto_check_updates: settingsUi.autoCheckUpdates,
      });
      if (res.snapshot) applySnapshot(res.snapshot);
      settingsUi.drawerOpen = false;
      showToast("偏好与成本守卫策略已保存");
    } catch (err: any) {
      showToast(err?.message || "保存设置失败", true);
    } finally {
      settingsUi.saving = false;
      render();
    }
  } else if (action === "check-update-now") {
    settingsUi.checkingUpdate = true;
    render();
    await refreshNow({ checkUpdate: true, silent: true });
    settingsUi.checkingUpdate = false;
    if (snapshot?.update?.configured === false) {
      showToast(
        `当前为本地独立构建版 v${snapshot?.version}，尚未配置远程 GitHub Release 仓库`
      );
    } else {
      showToast(
        snapshot?.update?.has_update
          ? `发现新版本 v${snapshot.update.latest_version}`
          : `当前已是最新版本 v${snapshot?.version}`
      );
    }
    render();
  } else if (action === "dismiss-update") {
    const ver = btn.dataset.ver || "";
    const res = await transport.callTool("app_update_settings", { dismiss_update_version: ver });
    if (res.snapshot) applySnapshot(res.snapshot);
    render();
  } else if (action === "clear-history") {
    const res = await transport.callTool("app_update_settings", { clear_history: true });
    if (res.snapshot) applySnapshot(res.snapshot);
    showToast("已清空控制台历史");
    render();
  } else if (action === "clear-rates") {
    const res = await transport.callTool("app_update_settings", {
      clear_pricing_cache: true,
      clear_observed_rates: true,
    });
    if (res.snapshot) applySnapshot(res.snapshot);
    showToast("已重置费率缓存与实测记录");
    render();
  } else if (action === "clear-wd-log") {
    const res = await transport.callTool("app_update_settings", { clear_watchdog_events: true });
    if (res.snapshot) applySnapshot(res.snapshot);
    showToast("已清空看门狗审计日志");
    render();
  } else if (action === "ask-signout-current") {
    settingsUi.confirmSignOut = true;
    render();
  } else if (action === "cancel-signout-current") {
    settingsUi.confirmSignOut = false;
    render();
  } else if (action === "confirm-signout-current") {
    const res = await transport.callTool("app_colab_auth", { action: "sign_out" });
    settingsUi.confirmSignOut = false;
    settingsUi.drawerOpen = false;
    if (res.snapshot) applySnapshot(res.snapshot);
    showToast("已退出当前 Google 账号");
    render();
  }
});

async function boot() {
  try {
    const savedTheme = localStorage.getItem("cp-theme");
    if (savedTheme === "light" || savedTheme === "dark") {
      document.documentElement.dataset.theme = savedTheme;
    }
  } catch {
    // Ignore storage failures
  }
  render();
  try {
    await transport.connect((snap) => {
      applySnapshot(snap);
      loading = false;
      render();
    });
    await refreshNow();
  } catch (err: any) {
    loading = false;
    render();
    showToast(err?.message || "连接工作台失败", true);
  }
}

void boot();
