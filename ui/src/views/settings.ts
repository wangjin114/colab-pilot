import { getUpdateCommand, ICONS } from "../icons.js";
import type { Snapshot } from "../types.js";
import { esc } from "./accounts.js";

export interface SettingsUiState {
  drawerOpen: boolean;
  pollSec: number;
  defaultHw: string;
  billingDay: number;
  monthlyCu: number;
  localMarginGb: number;
  maxLocalMin: number;
  autoApproveMin: number;
  autoApproveCu: number;
  idleAlertMin: number;
  idleStopMin: number;
  lowBalanceCu: number;
  historyLimit: number;
  pricingUrl: string;
  localPythonPath: string;
  autoFailoverGpu: boolean;
  autoCheckUpdates: boolean;
  confirmSignOut: boolean;
  saving: boolean;
  checkingUpdate: boolean;
}

export function renderUpdatePopup(snap: Snapshot, copiedKey: string | null = null): string {
  const upd = snap.update;
  if (!upd) return "";
  if (upd.needs_restart) {
    return `
      <aside class="update-popup" role="status" aria-live="polite">
        <div class="update-popup-head">
          <div class="flex-row">
            <span class="tag tag-local">${ICONS.sparkle}<span>已更新待重启</span></span>
            <strong>v${esc(upd.current_version)}</strong>
          </div>
        </div>
        <div class="update-popup-hint">
          当前运行进程仍为 v${esc(upd.running_version)}，重启软件或重新启用插件即可生效。
        </div>
      </aside>
    `;
  }
  if (!upd.has_update || upd.dismissed || !upd.latest_version) return "";

  const updateCmd = getUpdateCommand(snap.local?.host_os);
  const isCopied = copiedKey === "update-cmd";

  return `
    <aside class="update-popup" role="status" aria-live="polite">
      <div class="update-popup-head">
        <div class="flex-row">
          <span class="tag tag-accent">${ICONS.sparkle}<span>发现新版本</span></span>
          <strong>v${esc(upd.latest_version)}</strong>
        </div>
        <button
          class="icon-inline-btn"
          data-action="dismiss-update"
          data-ver="${esc(upd.latest_version)}"
          title="忽略此版本更新提醒"
        >
          ${ICONS.close}
        </button>
      </div>
      <div class="update-popup-body">
        当前 v${esc(upd.current_version)} 可升级至 v${esc(upd.latest_version)}${
          upd.release_title ? ` · ${esc(upd.release_title)}` : ""
        }
      </div>
      <div class="update-popup-hint">
        拉取更新后重启软件即可生效。
      </div>
      <div class="update-popup-actions">
        <a
          class="btn btn-primary btn-sm"
          href="${esc(upd.release_url)}"
          target="_blank"
          rel="noreferrer"
          data-action="open-external"
          data-url="${esc(upd.release_url)}"
        >
          ${ICONS.external}<span>前往更新</span>
        </a>
        <button
          class="btn btn-sm"
          data-action="copy-update-cmd"
          title="${esc(updateCmd)}"
        >
          ${isCopied ? ICONS.check : ICONS.copy}
          <span>${isCopied ? "已复制命令" : "复制更新命令"}</span>
        </button>
        <button class="btn btn-ghost btn-sm" data-action="dismiss-update" data-ver="${esc(upd.latest_version)}">忽略此版</button>
      </div>
    </aside>
  `;
}

export function renderClientSetup(snap: Snapshot): string {
  const shell = snap.local.host_os === "Windows" ? "PowerShell" : "终端";
  const rows = (["claude", "codex"] as const).map(id => {
    const command = snap.client_setup?.[id];
    if (!command) return "";
    return `<div class="client-setup-entry"><div class="client-setup-row">
      <strong>${id === "claude" ? "Claude Code" : "Codex"}</strong>
      <button class="btn btn-sm" data-action="copy-client-setup" data-client="${id}">
        ${ICONS.copy}<span>复制接入命令</span>
      </button>
    </div>
    <details><summary class="muted">查看命令</summary><code>${esc(command)}</code></details></div>`;
  }).join("");
  if (!rows) return "";
  return `<div class="settings-group client-setup">
    <h3 class="settings-group-title">${ICONS.terminal}<span>AI 客户端接入</span></h3>
    <p class="muted">安装对应 CLI 后，在本机 ${shell} 执行命令，再打开新会话。用户级服务可在各项目中执行本机代码、管理云端实例。</p>
    ${rows}
    <p class="muted">验证时输入「用 ColabPilot 查看显卡，不创建实例」。</p>
  </div>`;
}

export function renderSettingsDrawer(snap: Snapshot, st: SettingsUiState): string {
  if (!st.drawerOpen) return "";
  const wdEvents = snap.watchdog_events || [];

  return `
    <div class="drawer-backdrop" data-action="close-backdrop">
      <div class="drawer-panel">
        <div class="drawer-head">
          <div class="panel-title">${ICONS.settings}<span>偏好与成本守卫</span></div>
          <div class="flex-row">
            <button class="btn btn-primary btn-sm" data-action="save-settings" ${st.saving ? "disabled" : ""}>
              ${ICONS.check}<span>${st.saving ? "保存中..." : "保存设置"}</span>
            </button>
            <button class="btn btn-ghost btn-sm" data-action="close-settings-drawer" aria-label="关闭">${ICONS.close}</button>
          </div>
        </div>

        <div class="drawer-body">
          ${renderClientSetup(snap)}
          <div class="settings-group">
            <h3 class="settings-group-title">${ICONS.sliders}<span>常规与账单周期</span></h3>
            <div class="form-grid">
              <div class="field">
                <label>自动刷新间隔</label>
                <select class="select" id="st-poll">
                  ${[
                    [15, "每 15 秒自动刷新"],
                    [30, "每 30 秒自动刷新"],
                    [60, "每 60 秒自动刷新"],
                    [0, "仅手动刷新"],
                  ]
                    .map(([v, label]) => `<option value="${v}" ${st.pollSec === v ? "selected" : ""}>${label}</option>`)
                    .join("")}
                </select>
              </div>

              <div class="field">
                <label>默认云端机型</label>
                <select class="select" id="st-def-hw">
                  ${["CPU", "T4", "L4", "A100", "G4", "V5E1", "V6E1", "H100"]
                    .map((hw) => `<option value="${hw}" ${st.defaultHw === hw ? "selected" : ""}>${hw}</option>`)
                    .join("")}
                </select>
              </div>

              <div class="field">
                <label>每月发放日 (1~31，0 为自动检测)</label>
                <input class="input" type="number" min="0" max="31" id="st-bday" value="${st.billingDay}" />
              </div>

              <div class="field">
                <label>每月发放 CU 额度</label>
                <div class="flex-row" style="gap:5px;flex-wrap:nowrap;">
                  <input class="input" type="number" min="1" id="st-mcu" value="${st.monthlyCu}" style="flex:1;min-width:68px;" />
                  <button class="preset-chip" data-action="fill-mcu" data-val="100">100</button>
                  <button class="preset-chip" data-action="fill-mcu" data-val="200">200</button>
                  <button class="preset-chip" data-action="fill-mcu" data-val="500">500</button>
                </div>
              </div>
            </div>
          </div>

          <div class="settings-group">
            <h3 class="settings-group-title">${ICONS.gpu}<span>本机显卡与解释器</span></h3>
            <div class="form-grid">
              <div class="field">
                <label>本机安全显存余量 (GB)</label>
                <input class="input" type="number" step="0.1" min="0.2" max="6" id="st-margin" value="${st.localMarginGb}" />
              </div>

              <div class="field">
                <label>本机任务最长时长上限 (分钟)</label>
                <input class="input" type="number" min="1" max="240" id="st-local-min" value="${st.maxLocalMin}" />
              </div>
            </div>

            <div class="field mt-10">
              <label>本机默认 Python 解释器（留空自动探测项目环境）</label>
              <input class="input mono" id="st-local-py" value="${esc(st.localPythonPath)}" placeholder="例如 C:\\Projects\\app\\.venv\\Scripts\\python.exe" />
            </div>
          </div>

          <div class="settings-group">
            <h3 class="settings-group-title">${ICONS.shield}<span>云端预算守卫与看门狗</span></h3>
            <div class="form-grid">
              <div class="field">
                <label>免确认时长上限 (分钟)</label>
                <input class="input" type="number" min="1" max="240" id="st-auto-min" value="${st.autoApproveMin}" />
              </div>

              <div class="field">
                <label>单次免确认额度上限 (CU)</label>
                <input class="input" type="number" step="0.1" min="0.1" max="100" id="st-auto-cu" value="${st.autoApproveCu}" />
              </div>

              <div class="field">
                <label>闲置高亮提醒时长 (分钟)</label>
                <input class="input" type="number" min="0" max="1440" id="st-idle-alert" value="${st.idleAlertMin}" />
              </div>

              <div class="field">
                <label>后台自动停机时长 (分钟，0 为关闭)</label>
                <input class="input" type="number" min="0" max="1440" id="st-idle-stop" value="${st.idleStopMin}" />
              </div>

              <div class="field">
                <label>低余额预警阈值 (CU)</label>
                <input class="input" type="number" step="1" min="0" id="st-low-bal" value="${st.lowBalanceCu}" />
              </div>

              <div class="field">
                <label>控制台历史保留条数 (1~50)</label>
                <input class="input" type="number" min="1" max="50" id="st-hist-limit" value="${st.historyLimit}" />
              </div>
            </div>

            <div class="mt-12">
              <label class="check-line"><input type="checkbox" id="st-auto-failover" ${st.autoFailoverGpu ? "checked" : ""}/> 云端 429 容量满时自动跨账号或同档次优机型重试</label>
            </div>
          </div>

          <div class="settings-group">
            <h3 class="settings-group-title">${ICONS.server}<span>费率源、更新与审计</span></h3>
            <div class="field">
              <label>自定义远端费率表 URL（仅支持 https，留空使用内置与实测校准）</label>
              <input class="input mono" id="st-pricing-url" value="${esc(st.pricingUrl)}" placeholder="https://example.com/pricing_catalog.json" />
            </div>

            <div class="flex-row between mt-12">
              <label class="check-line"><input type="checkbox" id="st-auto-upd" ${st.autoCheckUpdates ? "checked" : ""}/> 后台自动检查版本更新</label>
              <button class="btn btn-sm ${st.checkingUpdate ? "is-spinning" : ""}" data-action="check-update-now" ${st.checkingUpdate ? "disabled" : ""}>
                ${ICONS.refresh}<span>${st.checkingUpdate ? "检查中..." : "检查更新"}</span>
              </button>
            </div>

            <div class="mt-12">
              <div class="muted" style="font-size:12.5px;margin-bottom:6px;">看门狗自动停机审计 (${wdEvents.length})</div>
              <div class="list-col" style="margin-top:0;">
                ${
                  wdEvents.length === 0
                    ? `<div class="muted" style="font-size:12.5px;">暂无后台自动关机记录。</div>`
                    : wdEvents
                        .slice(0, 6)
                        .map(
                          (ev) => `
                            <div class="list-row" style="font-size:12px;">
                              <span>${esc(ev.hardware)} (${esc(ev.account_id || "")}) 空闲 ${esc(ev.idle_minutes)}m 自动停机</span>
                              <span class="muted">${esc(String(ev.timestamp || "").slice(5, 19).replace("T", " "))}</span>
                            </div>
                          `
                        )
                        .join("")
                }
              </div>
            </div>

            <div class="flex-row mt-12">
              <button class="btn btn-sm" data-action="clear-history">清空控制台历史</button>
              <button class="btn btn-sm" data-action="clear-rates">重置费率缓存</button>
              <button class="btn btn-sm" data-action="clear-wd-log">清空看门狗日志</button>
            </div>

            ${
              snap.cloud.authenticated
                ? `
                  <div class="flex-row mt-12">
                    ${
                      st.confirmSignOut
                        ? `
                          <button class="btn btn-danger btn-sm" data-action="confirm-signout-current">确认退出 (${esc(
                            snap.cloud.email
                          )})</button>
                          <button class="btn btn-sm" data-action="cancel-signout-current">取消</button>
                        `
                        : `<button class="btn btn-danger btn-sm" data-action="ask-signout-current">退出当前 Google 账号</button>`
                    }
                  </div>
                `
                : ""
            }
          </div>
        </div>
      </div>
    </div>
  `;
}
