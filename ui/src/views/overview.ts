import { ICONS } from "../icons.js";
import type { AssignmentItem, CatalogModel, RuntimeSpecs, Snapshot } from "../types.js";
import { esc } from "./accounts.js";

export interface OverviewUiState {
  selectedGpu: string;
  minutes: number;
  gateReason: string;
  createOpen: boolean;
  createName: string;
  createAccount: string;
  createHighMem: boolean;
  createConfirmed: boolean;
  advancedOpen: boolean;
  workDir: string;
  packages: string;
  envText: string;
  startupCode: string;
  showBatches: boolean;
  editingBilling: boolean;
  savingBilling: boolean;
  quickBillingDay: string;
  quickMonthlyCu: string;
  onboardLabel: string;
  onboardAuthUrl: string | null;
  onboardCode: string;
  busyAction: string | null;
  refreshingPricing: boolean;
  restartingLocalKernel: boolean;
  probingSessions: Record<string, boolean>;
  restartingSessions: Record<string, boolean>;
  stoppingEndpoints: Record<string, boolean>;
  confirmStopEndpoint: string | null;
  confirmStopForce: boolean;
  copiedKey: string | null;
}

const MODEL_ORDER = ["CPU", "T4", "L4", "A100", "G4", "V5E1", "V6E1", "H100"];
const COLAB_BILLING_URL = "https://colab.research.google.com/signup";

function hardwareTier(hw: string): "cpu" | "t4" | "mid" | "high" | "tpu" {
  const upper = (hw || "CPU").toUpperCase();
  if (upper === "CPU" || upper === "NONE") return "cpu";
  if (upper.includes("A100") || upper.includes("H100")) return "high";
  if (upper.includes("L4") || upper.includes("G4")) return "mid";
  if (upper.includes("V5") || upper.includes("V6") || upper.includes("TPU")) return "tpu";
  return "t4";
}

function hardwareBadgeClass(hw: string): string {
  const t = hardwareTier(hw);
  if (t === "cpu") return "badge-cpu";
  if (t === "high") return "badge-high-gpu";
  if (t === "mid") return "badge-mid-gpu";
  if (t === "tpu") return "badge-tpu";
  return "badge-t4";
}

function hardwareAccentClass(hw: string): string {
  return `accent-${hardwareTier(hw)}`;
}

function renderMeter(label: string, used: number, total: number, unit: string, extra = ""): string {
  const pct = total > 0 ? Math.min(100, Math.round((used / total) * 100)) : 0;
  const cls = pct >= 88 ? "bar-danger" : pct >= 70 ? "bar-cloud" : "bar-local";
  return `
    <div class="meter-wrap">
      <div class="meter-head">
        <span>${esc(label)}${extra ? ` · ${esc(extra)}` : ""}</span>
        <span>${used.toFixed(1)} / ${total.toFixed(1)} ${esc(unit)} (${pct}%)</span>
      </div>
      <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
    </div>
  `;
}

function resolveEstimatedSpecs(snap: Snapshot, a: AssignmentItem): { vram: string; ram: string } {
  const cat = snap.cloud.catalog[a.hardware] || snap.cloud.catalog[(a.hardware || "").toUpperCase()];
  const est = a.estimated_specs || cat;
  const vram = est?.vram || "以实时检测为准";
  const isHighMem = (a.shape || "").toLowerCase().includes("high");
  const ram =
    (isHighMem && est?.ram_high_mem ? est.ram_high_mem : est?.ram_standard) ||
    (isHighMem ? "High-RAM" : "Standard");
  return { vram, ram };
}

function renderRuntimeSpecs(
  snap: Snapshot,
  a: AssignmentItem,
  isProbing: boolean
): string {
  const specs: RuntimeSpecs | null = a.specs;
  const targetKey = a.name || a.endpoint;

  if (!specs) {
    const est = resolveEstimatedSpecs(snap, a);
    return `
      <div class="specs-fallback">
        <div class="specs-fallback-info">
          <span>参考规格</span>
          <span class="specs-kv">${ICONS.gpu}<span>显存 ${esc(est.vram)}</span></span>
          <span class="local-env-sep">/</span>
          <span class="specs-kv">${ICONS.server}<span>内存 ${esc(est.ram)}</span></span>
        </div>
        <button
          class="btn btn-sm ${isProbing ? "is-spinning" : ""}"
          data-action="rt-probe"
          data-session="${esc(targetKey)}"
          ${isProbing ? "disabled" : ""}
        >
          ${isProbing ? ICONS.refresh : ICONS.gpu}
          <span>${isProbing ? "检测实时硬件..." : "检测实时硬件"}</span>
        </button>
      </div>
    `;
  }

  const items: string[] = [];
  const gpuName = specs.gpu?.name || specs.gpu_name;
  const gpuUsed = specs.gpu?.vram_used_gb ?? specs.gpu_vram_used_gb;
  const gpuTotal = specs.gpu?.vram_total_gb ?? specs.gpu_vram_total_gb;
  const gpuUtil = specs.gpu?.utilization_pct ?? specs.gpu_util_pct;
  const gpuTemp = specs.gpu?.temperature_c ?? specs.gpu_temp_c;

  if (gpuName && gpuTotal != null) {
    const extra = [
      gpuUtil != null ? `负载 ${gpuUtil}%` : "",
      gpuTemp != null ? `${gpuTemp}°C` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    items.push(`<div>${renderMeter(`显存 (${gpuName})`, gpuUsed ?? 0, gpuTotal, "GB", extra)}</div>`);
  }
  if (specs.ram_total_gb != null && specs.ram_used_gb != null) {
    items.push(
      `<div>${renderMeter(
        "系统内存",
        specs.ram_used_gb,
        specs.ram_total_gb,
        "GB",
        specs.cpu_count ? `${specs.cpu_count} vCPU` : ""
      )}</div>`
    );
  }
  if (specs.disk_total_gb != null && specs.disk_used_gb != null) {
    items.push(`<div>${renderMeter("/content 磁盘", specs.disk_used_gb, specs.disk_total_gb, "GB")}</div>`);
  }

  const pyVer = specs.python || specs.python_version;
  const cudaVer = specs.cuda || specs.cuda_version;
  const torchVer = specs.torch || specs.torch_version;
  const envItems = [
    pyVer ? `Python ${pyVer}` : "",
    cudaVer ? `CUDA ${cudaVer}` : "",
    torchVer ? `PyTorch ${torchVer}` : "",
    specs.hostname ? `Host ${specs.hostname}` : "",
    specs.cwd && specs.cwd !== "/content" ? `CWD ${specs.cwd}` : "",
  ].filter(Boolean);

  return `
    <div class="specs-grid">${items.join("")}</div>
    ${
      envItems.length || specs.probed_at
        ? `
          <div class="specs-env-row">
            <span>${envItems.map((t) => esc(t)).join(" · ")}</span>
            ${
              specs.probed_at
                ? `<span>探测于 ${esc(String(specs.probed_at).slice(11, 19))}</span>`
                : ""
            }
          </div>
        `
        : ""
    }
  `;
}

function renderRenewalBar(snap: Snapshot, ui: OverviewUiState): string {
  const ren = snap.cloud.renewal;
  const exp = snap.cloud.expiring;
  const monthlyUnits = ren.monthly_grant_units || 100;

  if (ui.editingBilling) {
    const selectedDay = Number(ui.quickBillingDay || ren.billing_day || new Date().getDate());
    const currentMcu = ui.quickMonthlyCu || String(monthlyUnits);
    const dayOpts = Array.from({ length: 31 }, (_, i) => i + 1)
      .map(
        (d) => `<option value="${d}" ${selectedDay === d ? "selected" : ""}>每月 ${d} 日</option>`
      )
      .join("");

    return `
      <div class="renewal-bar">
        <div class="renewal-edit">
          <span class="muted">${ICONS.calendar} 发放日</span>
          <select class="select select-compact" id="quick-bday" ${ui.savingBilling ? "disabled" : ""}>
            ${dayOpts}
          </select>
          <span class="muted">月额度</span>
          <input
            class="input input-compact"
            type="number"
            min="1"
            max="100000"
            step="10"
            id="quick-mcu"
            list="quick-mcu-presets"
            value="${esc(currentMcu)}"
            style="width:84px;"
            ${ui.savingBilling ? "disabled" : ""}
          />
          <datalist id="quick-mcu-presets">
            <option value="100"></option>
            <option value="200"></option>
            <option value="500"></option>
          </datalist>
          <span class="muted">CU</span>
          <button type="button" class="preset-chip ${currentMcu === "100" ? "active" : ""}" data-action="fill-quick-mcu" data-val="100" ${ui.savingBilling ? "disabled" : ""}>100</button>
          <button type="button" class="preset-chip ${currentMcu === "200" ? "active" : ""}" data-action="fill-quick-mcu" data-val="200" ${ui.savingBilling ? "disabled" : ""}>200</button>
          <button type="button" class="preset-chip ${currentMcu === "500" ? "active" : ""}" data-action="fill-quick-mcu" data-val="500" ${ui.savingBilling ? "disabled" : ""}>500</button>
          <button class="btn btn-primary btn-sm" data-action="save-quick-billing" ${ui.savingBilling ? "disabled" : ""}>
            ${ICONS.check}<span>${ui.savingBilling ? "保存中..." : "保存"}</span>
          </button>
          ${
            ren.billing_day
              ? `<button class="btn btn-danger btn-sm" data-action="clear-quick-billing" ${ui.savingBilling ? "disabled" : ""}>改回自动</button>`
              : ""
          }
          <button class="btn btn-ghost btn-sm" data-action="cancel-billing-edit" ${ui.savingBilling ? "disabled" : ""}>取消</button>
        </div>
      </div>
    `;
  }

  const expTone = exp
    ? exp.days_until_expiry <= 7
      ? "expiry-danger"
      : exp.days_until_expiry <= 14
      ? "expiry-warn"
      : ""
    : "";

  return `
    <div class="renewal-bar">
      <div class="renewal-main">
        ${ICONS.calendar}
        ${
          ren.billing_day
            ? `<span>每月 <strong>${ren.billing_day}</strong> 日发放 <strong>+${monthlyUnits} CU</strong> · 下次 <strong>${esc(ren.next_renewal_date)}</strong>（${ren.days_until_renewal} 天后）</span>`
            : `<span>未设置发放日，下次到账自动检测</span>`
        }
      </div>
      <div class="renewal-actions">
        ${
          exp
            ? `<button class="expiry-chip ${expTone}" data-action="toggle-batches" title="展开或收起 90 天 FIFO 过期批次明细">
                <span>近到期 ${exp.units} CU (${exp.days_until_expiry}天)</span>
                ${ui.showBatches ? ICONS.chevronUp : ICONS.chevronDown}
              </button>`
            : ""
        }
        <a
          class="btn btn-ghost btn-sm"
          href="${COLAB_BILLING_URL}"
          target="_blank"
          rel="noreferrer"
          data-action="open-external"
          data-url="${COLAB_BILLING_URL}"
          title="打开 Google Colab 官方账单与套餐页"
        >
          ${ICONS.external}<span>账单</span>
        </a>
        <button class="btn btn-ghost btn-sm" data-action="open-billing-edit">
          ${ICONS.edit}<span>${ren.billing_day ? "修改" : "设置"}</span>
        </button>
      </div>
    </div>
  `;
}

function renderLocalEnvStatus(loc: Snapshot["local"], ui: OverviewUiState): string {
  const env = loc.python_env;
  if (!env && !loc.kernel_active) return "";
  const parts: string[] = [];
  if (env) {
    const pyVer = env.version || loc.python_version || "";
    const pyTitle = env.source ? `${env.executable} (${env.source})` : env.executable;
    parts.push(`<span class="local-env-item" title="${esc(pyTitle)}">Python ${esc(pyVer)}</span>`);
    if (env.torch_available) {
      const torchVer = env.torch_version ? ` ${env.torch_version}` : "";
      const devLabel = env.cuda_available ? " CUDA" : " CPU";
      parts.push(`<span class="local-env-item">PyTorch${esc(torchVer)}${devLabel}</span>`);
    } else if (env.torch_available === false) {
      parts.push(`<span class="muted">未检出 PyTorch</span>`);
    }
  }
  return `
    <div class="local-env-strip">
      <div class="local-env-meta">
        ${parts.join('<span class="local-env-sep">·</span>')}
        ${
          loc.kernel_active
            ? `<span class="status-label status-local"><span class="pulse-dot"></span>常驻内核在线</span>`
            : ""
        }
      </div>
      ${
        loc.kernel_active
          ? `<button class="btn btn-ghost btn-sm ${ui.restartingLocalKernel ? "is-spinning" : ""}" data-action="restart-local-kernel" ${ui.restartingLocalKernel ? "disabled" : ""}>
              ${ICONS.refresh}<span>${ui.restartingLocalKernel ? "重启中..." : "重启内核"}</span>
            </button>`
          : ""
      }
    </div>
  `;
}

export function renderOverviewTab(snap: Snapshot, ui: OverviewUiState): string {
  const loc = snap.local;
  const p = loc.primary;
  const prefs = snap.preferences;
  const cloud = snap.cloud;
  const accounts = snap.accounts?.items || [];

  const usableGb = p ? Math.max(0, Number((p.vram_free_gb - prefs.local_vram_margin_gb).toFixed(2))) : 0;
  const pct = p?.utilization_pct;
  const clampedPct = Math.max(0, Math.min(100, pct ?? 0));
  const used = p && p.vram_total_mib > 0 ? (p.vram_used_mib / p.vram_total_mib) * 100 : 0;
  const free = p && p.vram_total_mib > 0 ? (p.vram_free_mib / p.vram_total_mib) * 100 : 0;

  const localPanel = `
    <section class="panel instrument">
      <div class="panel-head">
        <div class="panel-title panel-title-local">${ICONS.gpu}<span>本机 GPU</span></div>
        <button class="btn btn-sm" data-action="console-use-local">${ICONS.terminal}<span>打开控制台</span></button>
      </div>
      ${
        loc.available && p
          ? `
            <div class="gpu-readout">
              <div class="dial">
                <svg viewBox="0 0 120 109" aria-hidden="true">
                  <defs>
                    <linearGradient id="cp-dial-grad" x1="0" y1="1" x2="1" y2="0">
                      <stop offset="0%" stop-color="#16a34a" />
                      <stop offset="100%" stop-color="#4ade80" />
                    </linearGradient>
                  </defs>
                  <path d="M22 90 A48 48 0 1 1 98 90" pathLength="100" class="dial-track" />
                  <path d="M22 90 A48 48 0 1 1 98 90" pathLength="100" class="dial-value"
                    stroke="url(#cp-dial-grad)"
                    stroke-dasharray="${clampedPct} 100" />
                </svg>
                <div class="dial-center">
                  <strong>${pct == null ? "--" : `${pct}%`}</strong>
                  <small>核心负载</small>
                </div>
              </div>
              <div class="gpu-meta">
                <h2>${esc(p.name.replace(/^NVIDIA GeForce /, ""))}</h2>
                <div class="instruments-line">
                  <span>温度<b>${p.temperature_c == null ? "--" : `${p.temperature_c}°C`}</b></span>
                  <span>功耗<b>${p.power_draw_w == null ? "--" : `${p.power_draw_w.toFixed(1)} W`}</b></span>
                </div>
                <div class="muted" style="font-size:12.5px;">内存 ${loc.ram_used_gb} / ${loc.ram_total_gb} GB · ${loc.cpu_count} 线程</div>
              </div>
            </div>

            <div class="vram-block">
              <div class="vram-caption">
                <span>空闲显存 <b>${p.vram_free_gb.toFixed(2)} GB</b></span>
                <span>共 ${p.vram_total_gb.toFixed(2)} GB</span>
              </div>
              <div class="vram-track" aria-hidden="true">
                <i style="width:${used}%"></i>
                <i style="width:${Math.max(0, 100 - used - free)}%"></i>
              </div>
              <div class="vram-caption muted">
                <span>已用 ${p.vram_used_gb.toFixed(2)} GB</span>
                <span>预留 ${prefs.local_vram_margin_gb} GB 后可调度 ${usableGb.toFixed(2)} GB</span>
              </div>
            </div>

            <div class="device-foot">
              <span>驱动 ${esc(p.driver_version)} · 本机上限 ${prefs.max_local_minutes} 分钟</span>
              <span title="${esc(loc.processes.map((pr) => pr.process_name).join("、"))}">${loc.processes.length} 个 CUDA 进程</span>
            </div>
          `
          : `<p class="muted">${esc(loc.error || "未检测到本机 NVIDIA GPU")}</p>`
      }
      ${renderLocalEnvStatus(loc, ui)}
    </section>
  `;

  if (!cloud.authenticated) {
    const onboardingPanel = `
      <section class="panel panel-accent instrument">
        <div class="panel-head">
          <div class="panel-title panel-title-cloud">${ICONS.cloud}<span>连接 Google Colab 云端算力</span></div>
          <span class="status-label status-danger">未授权</span>
        </div>
        <div class="muted" style="margin-bottom:14px;">
          通过 Google 官方 OAuth 客户端直连 Colab 算力池，凭据仅保存在本机系统凭据管理器中。${
            cloud.error ? `<div style="color:var(--danger);margin-top:6px;">${esc(cloud.error)}</div>` : ""
          }
        </div>
        <div class="field" style="max-width:340px;">
          <label>账号备注（可选）</label>
          <input class="input" id="onboard-label" value="${esc(ui.onboardLabel)}" placeholder="例如 主力 Pro 号，留空默认使用邮箱" />
        </div>
        <div class="flex-row mt-12">
          <button class="btn btn-primary" data-action="onboard-begin">${ICONS.external}<span>打开 Google 授权页</span></button>
        </div>
        ${
          ui.onboardAuthUrl
            ? `
              <div class="mt-12">
                <div class="muted" style="font-size:12.5px;margin-bottom:8px;">在浏览器勾选「全选」同意授权后，将授权码粘贴到下方：</div>
                <div class="flex-row">
                  <input class="input" id="onboard-code" value="${esc(ui.onboardCode)}" placeholder="粘贴 Google 授权码" style="flex:1;" />
                  <button class="btn btn-local" data-action="onboard-complete">${ICONS.check}<span>完成登录</span></button>
                </div>
              </div>
            `
            : ""
        }
      </section>
    `;
    return `<div class="grid-2 instrument-grid">${localPanel}${onboardingPanel}</div>`;
  }

  const usage = cloud.usage;
  const balText = usage?.balance != null ? `${usage.balance.toFixed(2)}` : "--";
  const burn = usage?.usage_known === false ? null : usage?.burn_rate_hourly;
  const exp = cloud.expiring;
  const pm = cloud.pricing_meta;

  const batchesDetail = ui.showBatches && exp && exp.batches.length > 0
    ? `
      <div class="list-col mt-10">
        ${exp.batches
          .map(
            (b) => `
              <div class="list-row" style="font-size:12.5px;">
                <span class="muted">发放 ${esc(b.granted_at)} 至过期 ${esc(b.expires_at)}（${b.days_until_expiry} 天后）</span>
                <strong>剩余 ${b.remaining_units.toFixed(2)} CU（${b.source === "auto" || b.source === "recorded" ? "实测" : "推算"}）</strong>
              </div>
            `
          )
          .join("")}
      </div>
    `
    : "";

  const cloudPanel = `
    <section class="panel instrument">
      <div class="panel-head">
        <div class="panel-title panel-title-cloud">${ICONS.cloud}<span>Google Colab</span></div>
        <button class="btn btn-primary btn-sm" data-action="open-create-default">${ICONS.plus}<span>新建实例</span></button>
      </div>
      <div class="cu-readout">
        <div>可用余额<strong>${balText}<small>CU</small></strong></div>
        <div>当前消耗<strong class="${burn ? "spending" : ""}">${burn == null ? "--" : burn.toFixed(2)}<small>CU/h</small></strong></div>
      </div>
      <div class="guard-line">
        ${ICONS.shield}
        <span>${prefs.idle_alert_minutes ? `闲置 ${prefs.idle_alert_minutes} 分钟提醒` : "闲置提醒已关闭"} · ${prefs.idle_auto_stop_minutes ? `${prefs.idle_auto_stop_minutes} 分钟自动停机` : "自动停机已关闭"}</span>
        <button class="btn btn-ghost btn-sm" data-action="open-settings">调整策略</button>
      </div>
      ${renderRenewalBar(snap, ui)}
      ${batchesDetail}
    </section>
  `;

  const maxRate = Math.max(0.01, ...Object.values(cloud.catalog).map((m) => m.rate_standard || 0));
  const chipsHtml = MODEL_ORDER.filter((k) => cloud.catalog[k])
    .map((k) => {
      const m: CatalogModel = cloud.catalog[k];
      const rate = m.rate_standard != null ? `${m.rate_standard.toFixed(2)} CU/h` : "--";
      const cost = m.rate_standard == null ? null : (m.rate_standard * ui.minutes) / 60;
      const selected = ui.createOpen && ui.selectedGpu === k;
      const gated =
        prefs.require_confirm_tiers.includes(k) ||
        (k !== "CPU" &&
          (ui.minutes > prefs.auto_approve_max_minutes ||
            (cost ?? 0) > prefs.auto_approve_max_cu ||
            (usage?.balance != null && usage.balance <= prefs.low_balance_threshold)));
      const widthPct = m.rate_standard ? Math.max(3, (100 * m.rate_standard) / maxRate) : 0;
      return `
        <button class="rate-row" aria-pressed="${selected}" data-action="pick-chip" data-gpu="${esc(k)}"
          ${!m.eligible || ui.busyAction ? "disabled" : ""}>
          <span class="hw-badge ${hardwareBadgeClass(k)}">${esc(k)}</span>
          <span>${esc(m.vram || "--")}</span>
          <span class="cost-track" aria-hidden="true"><i style="width:${widthPct}%"></i></span>
          <span class="hour-price">${rate}</span>
          <strong>${cost == null ? "--" : `${cost.toFixed(2)} CU`}</strong>
          <span class="rate-state">${!m.eligible ? "不可用" : gated ? "需确认" : "配置"} ${m.eligible ? "›" : ""}</span>
        </button>`;
    })
    .join("");

  const selModel = cloud.catalog[ui.selectedGpu];
  const useHm = Boolean(ui.createHighMem && selModel?.supports_high_mem);
  const effRate = selModel
    ? useHm && selModel.rate_high_mem != null
      ? selModel.rate_high_mem
      : selModel.rate_standard
    : null;
  const effRam = selModel ? (useHm ? selModel.ram_high_mem : selModel.ram_standard) : "";
  const effHours = selModel ? (useHm ? selModel.est_high_mem_hours : selModel.est_max_hours) : null;
  const estimate = effRate == null ? null : (effRate * ui.minutes) / 60;
  const needGate =
    Boolean(ui.gateReason) ||
    prefs.require_confirm_tiers.includes(ui.selectedGpu) ||
    (ui.selectedGpu !== "CPU" &&
      (ui.minutes > prefs.auto_approve_max_minutes ||
        (estimate ?? 0) > prefs.auto_approve_max_cu ||
        (usage?.balance != null && usage.balance <= prefs.low_balance_threshold)));
  const showCreateAccount = accounts.length > 1 || Boolean(ui.createAccount);
  const matchedCreateAcc = ui.createAccount
    ? accounts.find((a) => a.account_id === ui.createAccount || a.email === ui.createAccount)
    : null;
  const createAccVal = matchedCreateAcc ? matchedCreateAcc.account_id : ui.createAccount;
  const createAccLabel = matchedCreateAcc
    ? matchedCreateAcc.label || matchedCreateAcc.email
    : ui.createAccount;

  const createDrawer = ui.createOpen
    ? `
      <section class="panel panel-accent" id="create-panel" tabindex="-1">
        <div class="panel-head">
          <div class="panel-title">
            ${ICONS.server}
            <span>配置新建 Colab ${esc(ui.selectedGpu)}</span>
            ${
              createAccVal
                ? `<span class="tag tag-accent">${ICONS.user}<span>${esc(createAccLabel)}</span></span>`
                : ""
            }
          </div>
          <span class="muted" style="font-size:12.5px;">显存 ${esc(selModel?.vram || "-")} · 内存 ${esc(effRam || "-")} · 费率 ${
            effRate != null ? `${effRate.toFixed(2)} CU/h` : "--"
          }${effHours != null ? ` · 当前余额约可跑 ${effHours} 小时` : ""}</span>
        </div>

        <div class="form-grid">
          <div class="field">
            <label>实例会话别名（可选）</label>
            <input class="input" id="cr-name" value="${esc(ui.createName)}" placeholder="留空自动生成，如 l4-a1b2c" />
          </div>
          ${
            showCreateAccount
              ? `
                <div class="field">
                  <label>目标账号</label>
                  <select class="select" id="cr-account">
                    <option value="" ${!createAccVal ? "selected" : ""}>当前激活账号 (${esc(
                      cloud.label || cloud.email || "默认"
                    )})</option>
                    ${accounts
                      .map(
                        (a) =>
                          `<option value="${esc(a.account_id)}" ${
                            createAccVal === a.account_id ? "selected" : ""
                          }>${esc(a.label || a.email)}${a.is_active ? "（当前）" : ""}</option>`
                      )
                      .join("")}
                    ${
                      createAccVal && !accounts.some((a) => a.account_id === createAccVal)
                        ? `<option value="${esc(createAccVal)}" selected>${esc(createAccVal)}</option>`
                        : ""
                    }
                  </select>
                </div>
              `
              : ""
          }
          <div class="field" style="justify-content:flex-end;">
            ${
              selModel?.supports_high_mem
                ? `<label class="check-line"><input type="checkbox" id="cr-highmem" ${ui.createHighMem ? "checked" : ""}/> 开启 High-RAM 高内存 (${esc(selModel.ram_high_mem || "")})</label>`
                : `<div class="muted" style="font-size:12.5px;">固定内存规格：${esc(selModel?.ram_standard || "Standard")}</div>`
            }
            ${
              needGate
                ? `<label class="check-line" style="color:var(--danger);margin-top:6px;"><input type="checkbox" id="cr-confirm" ${ui.createConfirmed ? "checked" : ""}/> 我已确认本次建机预算 ${esc(ui.gateReason)}</label>`
                : ""
            }
          </div>
        </div>

        <div class="mt-12">
          <button class="btn btn-ghost btn-sm" data-action="toggle-cr-adv">
            ${ICONS.sliders}
            <span>${ui.advancedOpen ? "收起高级启动配置" : "高级启动配置（工作目录、预装依赖、环境变量、初始化脚本）"}</span>
            ${ui.advancedOpen ? ICONS.chevronUp : ICONS.chevronDown}
          </button>
        </div>

        ${
          ui.advancedOpen
            ? `
              <div class="form-grid mt-10">
                <div class="field">
                  <label>初始工作目录</label>
                  <input class="input mono" id="cr-workdir" value="${esc(ui.workDir)}" placeholder="/content/workspace" />
                </div>
                <div class="field">
                  <label>预装 Python 包（逗号分隔，优先 uv）</label>
                  <input class="input" id="cr-pkgs" value="${esc(ui.packages)}" placeholder="transformers, accelerate, datasets" />
                </div>
                <div class="field">
                  <label>环境变量（每行 KEY=VALUE）</label>
                  <textarea class="textarea mono" id="cr-env" style="min-height:72px;" placeholder="HF_HOME=/content/hf_cache">${esc(ui.envText)}</textarea>
                </div>
                <div class="field">
                  <label>开机初始化脚本（Python）</label>
                  <textarea class="textarea mono" id="cr-startup" style="min-height:72px;" placeholder="import torch; print(torch.cuda.is_available())">${esc(ui.startupCode)}</textarea>
                </div>
              </div>
            `
            : ""
        }

        <div class="create-summary">
          <span class="muted">预计 ${ui.minutes} 分钟消耗 <strong style="color:var(--text);">${estimate == null ? "未知" : `${estimate.toFixed(2)} CU`}</strong>，到期不会自动停机</span>
          <div class="flex-row">
            <button class="btn" data-action="close-create-rt">取消</button>
            <button class="btn btn-primary" data-action="submit-create-rt" ${
              ui.busyAction || (needGate && !ui.createConfirmed) ? "disabled" : ""
            }>${ICONS.plus}<span>${ui.busyAction === "create" ? "正在申请并预热实例..." : `确认新建 Colab ${esc(ui.selectedGpu)}`}</span></button>
          </div>
        </div>
      </section>
    `
    : "";

  const chipCatalogPanel = `
    <section class="panel rates">
      <div class="panel-head">
        <div class="panel-title">${ICONS.gpu}<span>机型与费用估算</span></div>
        <div class="duration" role="group" aria-label="预计运行时长">
          ${[...new Set([5, 15, 30, 60, ui.minutes])]
            .sort((a, b) => a - b)
            .map(
              (n) =>
                `<button data-action="duration" data-minutes="${n}" aria-pressed="${ui.minutes === n}" ${ui.busyAction ? "disabled" : ""}>${n} 分钟</button>`
            )
            .join("")}
        </div>
      </div>
      <div class="rate-table">
        <div class="rate-row rate-head">
          <span>机型</span>
          <span>显存规格</span>
          <span>相对费率</span>
          <span>标准费率</span>
          <span>预计消耗</span>
          <span>操作</span>
        </div>
        ${chipsHtml}
      </div>
      <div class="device-foot">
        <span>${pm.source === "remote" ? "远端费率" : "内置费率"}${pm.observed_count ? ` · ${pm.observed_count} 项实测校准` : ""} · 点击任意机型展开建机配置</span>
        <button class="btn btn-ghost btn-sm ${ui.refreshingPricing ? "is-spinning" : ""}" data-action="refresh-pricing" ${ui.refreshingPricing ? "disabled" : ""}>
          ${ICONS.refresh}<span>刷新费率</span>
        </button>
      </div>
    </section>`;

  const runtimesHtml = cloud.assignments.length === 0
    ? ""
    : cloud.assignments
        .map((a: AssignmentItem) => {
          const wd = a.watchdog;
          const targetKey = a.name || a.endpoint;
          const isProbing = Boolean(ui.probingSessions[targetKey]);
          const isRestarting = Boolean(ui.restartingSessions[targetKey]);
          const isStopping = Boolean(ui.stoppingEndpoints[a.endpoint]);
          const isConfirmStop = ui.confirmStopEndpoint === a.endpoint;
          const isForceStop = Boolean(isConfirmStop && ui.confirmStopForce);
          const isCopiedEp = ui.copiedKey === `ep:${a.endpoint}`;
          const curAccId = cloud.account_id || "";

          const idleBadge = wd?.busy
            ? `<span class="pill pill-accent"><span class="pulse-dot"></span>执行中</span>`
            : `<span class="pill ${a.is_idle_alert ? "pill-danger" : "pill-ok"}">${ICONS.shield}<span>空闲 ${wd?.idle_minutes ?? a.idle_minutes ?? 0}m${
                wd?.auto_stop_enabled
                  ? ` / ${wd.auto_stop_minutes}m 自动停`
                  : wd?.managed === false && prefs.idle_auto_stop_minutes > 0
                  ? " · 外部实例免自动停"
                  : ""
              }</span></span>`;

          return `
            <div class="runtime-card ${hardwareAccentClass(a.hardware)} ${a.is_idle_alert ? "idle-warn" : ""}" id="rt-card-${esc(a.endpoint)}">
              <div class="runtime-top">
                <div class="flex-row">
                  <span class="hw-badge ${hardwareBadgeClass(a.hardware)}">${esc(a.hardware)}</span>
                  <strong class="mono">${esc(a.name)}</strong>
                  <span class="muted" style="font-size:12.5px;">${esc(a.shape)}${
                    a.rate_hourly != null ? ` · ${a.rate_hourly.toFixed(2)} CU/h` : ""
                  }</span>
                  <span class="muted mono" style="font-size:12px;">${esc(a.endpoint)}</span>
                  <button
                    class="icon-inline-btn"
                    data-action="rt-copy-ep"
                    data-endpoint="${esc(a.endpoint)}"
                    title="复制 Endpoint ID"
                  >${isCopiedEp ? ICONS.check : ICONS.copy}</button>
                  ${idleBadge}
                </div>
                <div class="runtime-actions">
                  ${
                    isStopping
                      ? `<span class="muted" style="font-size:12.5px;">正在停止并释放实例...</span>`
                      : isConfirmStop
                      ? `
                        <button
                          class="btn btn-danger btn-sm"
                          data-action="rt-stop-confirm"
                          data-account="${esc(curAccId)}"
                          data-endpoint="${esc(a.endpoint)}"
                          ${isForceStop ? 'data-force="1"' : ""}
                        >
                          ${isForceStop ? ICONS.alert : ICONS.stop}
                          <span>${
                            isForceStop
                              ? `强制终止任务并释放 ${esc(a.hardware)} (${esc(a.name)})`
                              : `确认释放 ${esc(a.hardware)} (${esc(a.name)})`
                          }</span>
                        </button>
                        <button class="btn btn-sm" data-action="rt-stop-cancel">取消</button>
                      `
                      : `
                        <button class="btn btn-local btn-sm" data-action="rt-to-console" data-session="${esc(targetKey)}">${ICONS.terminal}<span>控制台</span></button>
                        <button class="btn btn-sm" data-action="rt-to-files" data-session="${esc(targetKey)}">${ICONS.folder}<span>文件</span></button>
                        <button class="btn btn-sm ${isProbing ? "is-spinning" : ""}" data-action="rt-probe" data-session="${esc(targetKey)}" ${isProbing ? "disabled" : ""}>
                          ${isProbing ? ICONS.refresh : ICONS.gpu}<span>${isProbing ? "检测中..." : "刷新硬件"}</span>
                        </button>
                        <button class="btn btn-sm ${isRestarting ? "is-spinning" : ""}" data-action="rt-restart" data-session="${esc(targetKey)}" ${isRestarting ? "disabled" : ""}>
                          ${ICONS.refresh}<span>${isRestarting ? "重启中..." : "重启内核"}</span>
                        </button>
                        <a class="btn btn-sm" href="${esc(a.web_url)}" target="_blank" rel="noreferrer" data-action="open-external" data-url="${esc(a.web_url)}">${ICONS.external}<span>网页</span></a>
                        <button class="btn btn-danger btn-sm" data-action="rt-stop-ask" data-account="${esc(curAccId)}" data-endpoint="${esc(a.endpoint)}">${ICONS.stop}<span>停机</span></button>
                      `
                  }
                </div>
              </div>
              ${renderRuntimeSpecs(snap, a, isProbing)}
            </div>
          `;
        })
        .join("");

  const activeRuntimesPanel = `
    <section class="panel" style="margin-bottom:16px;">
      <div class="panel-head">
        <div class="panel-title">${ICONS.server}<span>运行中的云端实例 (${cloud.assignments.length})</span></div>
        <div class="flex-row">
          <span class="muted" style="font-size:12.5px;">逐台确认停机 · 桌面端关窗后转入托盘继续守护托管实例</span>
        </div>
      </div>
      ${runtimesHtml}
    </section>
  `;

  const emptyRuntimeStrip = `
    <div class="empty-runtime">
      <div class="empty-runtime-main">
        ${ICONS.server}
        <span>${cloud.usage?.inventory_known === false ? "无法确认当前实例列表，仍可能计费" : "当前账号没有运行中的云端实例"}</span>
      </div>
      <span style="font-size:12.5px;">请以账号实际扣费为准 · 关闭窗口后托盘继续守护</span>
    </div>
  `;

  return `<div class="grid-2 instrument-grid">${localPanel}${cloudPanel}</div>${cloud.assignments.length ? activeRuntimesPanel : emptyRuntimeStrip}${chipCatalogPanel}${createDrawer}`;
}
