import { ICONS } from "../icons.js";
import type { Snapshot } from "../types.js";

export function esc(val: unknown): string {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || isNaN(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1073741824) return `${(bytes / 1048576).toFixed(1)} MB`;
  return `${(bytes / 1073741824).toFixed(2)} GB`;
}

export interface AccountsUiState {
  drawerOpen: boolean;
  addingOpen: boolean;
  addLabelDraft: string;
  authUrl: string | null;
  authCodeDraft: string;
  editingAccount: string | null;
  editLabelDraft: string;
  confirmRemoveAccount: string | null;
  expandedStopAccount: string | null;
  confirmOtherStop: { account: string; endpoint: string; force: boolean } | null;
  stoppingOtherKey: string | null;
  busy: boolean;
  scanningAll: boolean;
}

export function renderOtherAccountsBurnBanner(snap: Snapshot, ui: AccountsUiState): string {
  const burning = snap.accounts?.other_burning_accounts || [];
  if (!burning.length) return "";
  return burning
    .map((b) => {
      const disp = b.label ? `${b.label} (${b.email})` : b.email;
      const hws = (b.hardwares || []).join(", ") || "VM";
      const list = b.assignments || [];
      const isExpanded = ui.expandedStopAccount === b.account_id;

      const subListHtml =
        isExpanded && list.length > 0
          ? `
            <div class="banner-sublist">
              ${list
                .map((a) => {
                  const key = `${b.account_id}::${a.endpoint}`;
                  const isStopping = ui.stoppingOtherKey === key;
                  const isConfirm =
                    ui.confirmOtherStop?.account === b.account_id &&
                    ui.confirmOtherStop?.endpoint === a.endpoint;
                  const isForce = Boolean(isConfirm && ui.confirmOtherStop?.force);
                  return `
                    <div class="banner-subrow">
                      <div class="flex-row">
                        <span class="tag tag-accent">${esc(a.hardware)}</span>
                        <strong class="mono">${esc(a.name)}</strong>
                        <span class="muted">${esc(a.shape)}</span>
                        <span class="muted mono" style="font-size:12px;">${esc(a.endpoint)}</span>
                        ${
                          a.kernel_status === "busy"
                            ? `<span class="pill pill-accent"><span class="pulse-dot"></span>执行中</span>`
                            : ""
                        }
                      </div>
                      <div class="flex-row">
                        ${
                          isStopping
                            ? `<span class="muted" style="font-size:12px;">正在停机释放...</span>`
                            : isConfirm
                            ? `
                              <button
                                class="btn btn-danger btn-sm"
                                data-action="other-stop-confirm"
                                data-account="${esc(b.account_id)}"
                                data-endpoint="${esc(a.endpoint)}"
                                ${isForce ? 'data-force="1"' : ""}
                              >
                                ${isForce ? ICONS.alert : ICONS.stop}
                                <span>${
                                  isForce
                                    ? `强制终止任务并释放 ${esc(a.hardware)} (${esc(a.name)})`
                                    : `确认释放 ${esc(a.hardware)} (${esc(a.name)})`
                                }</span>
                              </button>
                              <button class="btn btn-sm" data-action="other-stop-cancel">取消</button>
                            `
                            : `<button class="btn btn-danger btn-sm" data-action="other-stop-ask" data-account="${esc(b.account_id)}" data-endpoint="${esc(a.endpoint)}">${ICONS.stop}<span>停机此实例</span></button>`
                        }
                      </div>
                    </div>
                  `;
                })
                .join("")}
            </div>
          `
          : "";

      return `
        <div class="banner banner-danger">
          <div class="banner-body">
            ${ICONS.alert}
            <span><strong>跨账号算力消耗提醒：</strong>账号 <span class="mono">${esc(disp)}</span> ${b.inventory_known === false ? "实例数未知" : `有 ${b.assignments_count} 台实例（${esc(hws)}）`}，速率 <strong>${b.usage_known === false ? "未知" : b.burn_rate.toFixed(2) + " CU/h"}</strong></span>
          </div>
          <div class="flex-row">
            <button class="btn btn-sm" data-action="switch-account" data-account="${esc(b.account_id)}">${ICONS.user}<span>切换查看</span></button>
            ${
              list.length > 0
                ? `<button class="btn btn-danger btn-sm" data-action="toggle-other-stop" data-account="${esc(b.account_id)}">${ICONS.stop}<span>${
                    isExpanded ? "收起选择" : "逐台停机"
                  }</span></button>`
                : ""
            }
          </div>
          ${subListHtml}
        </div>
      `;
    })
    .join("");
}

export function renderAccountDrawer(snap: Snapshot, ui: AccountsUiState): string {
  if (!ui.drawerOpen) return "";
  const items = snap.accounts?.items || [];

  const rowsHtml =
    items.length === 0
      ? `<div class="muted" style="font-size:13px;">尚未绑定任何 Google 账号，点击下方按钮完成授权。</div>`
      : items
          .map((acc) => {
            const disp = acc.label ? `${acc.label}` : acc.email;
            const isEditing = ui.editingAccount === acc.account_id;
            const isConfirmDel = ui.confirmRemoveAccount === acc.account_id;
            const bal = acc.balance != null ? `${acc.balance.toFixed(2)} CU` : "--";
            const burn = acc.usage_known === false ? "未知" : `${(acc.burn_rate || 0).toFixed(2)} CU/h`;
            const expTxt =
              acc.expiring_units != null && acc.expiring_days != null
                ? ` · 近到期 ${acc.expiring_units} CU (${acc.expiring_days}天)`
                : "";

            return `
              <div class="runtime-card ${acc.is_active ? "accent-high" : "accent-cpu"}">
                <div class="runtime-top">
                  <div>
                    <div class="flex-row">
                      <strong>${esc(disp)}</strong>
                      <span class="tag ${acc.is_active ? "tag-accent" : ""}">${acc.is_active ? "当前使用" : "备用"}</span>
                    </div>
                    <div class="muted mono" style="font-size:12px;margin-top:3px;">${esc(acc.email)}</div>
                    <div style="font-size:12.5px;margin-top:6px;color:var(--text-secondary);">
                      余额 <strong style="color:var(--text);">${bal}</strong> · 速率 <span style="color:${
                        (acc.burn_rate || 0) > 0 ? "var(--accent)" : "var(--local)"
                      };">${burn}</span> · 活跃 ${acc.inventory_known === false ? "未知" : (acc.assignments_count ?? 0) + " 台"}${esc(expTxt)}
                    </div>
                  </div>
                  <div class="flex-row">
                    ${
                      !acc.is_active
                        ? `<button class="btn btn-primary btn-sm" data-action="switch-account" data-account="${esc(acc.account_id)}">切换</button>`
                        : ""
                    }
                    <button class="btn btn-ghost btn-sm" data-action="start-rename-account" data-account="${esc(acc.account_id)}" data-label="${esc(acc.label)}">${ICONS.edit}<span>备注</span></button>
                    ${
                      isConfirmDel
                        ? `
                          <button class="btn btn-danger btn-sm" data-action="confirm-signout-account" data-account="${esc(acc.account_id)}">确认移除</button>
                          <button class="btn btn-sm" data-action="cancel-signout-account">取消</button>
                        `
                        : `<button class="btn btn-danger btn-sm" data-action="ask-signout-account" data-account="${esc(acc.account_id)}">${ICONS.trash}<span>移除</span></button>`
                    }
                  </div>
                </div>
                ${
                  isEditing
                    ? `
                      <div class="flex-row mt-10">
                        <input class="input" id="rename-account-input" value="${esc(ui.editLabelDraft)}" placeholder="自定义备注（如 主力 Pro 号）" style="flex:1;" />
                        <button class="btn btn-local btn-sm" data-action="save-rename-account" data-account="${esc(acc.account_id)}">${ICONS.check}<span>保存</span></button>
                        <button class="btn btn-sm" data-action="cancel-rename-account">取消</button>
                      </div>
                    `
                    : ""
                }
              </div>
            `;
          })
          .join("");

  return `
    <div class="drawer-backdrop" data-action="close-backdrop">
      <div class="drawer-panel">
        <div class="drawer-head">
          <div class="panel-title">${ICONS.user}<span>多 Google 账号池 (${items.length})</span></div>
          <div class="flex-row">
            <button class="btn btn-sm ${ui.scanningAll ? "is-spinning" : ""}" data-action="refresh-all-accounts" ${ui.scanningAll ? "disabled" : ""}>
              ${ICONS.refresh}<span>${ui.scanningAll ? "扫描中..." : "扫描全账号"}</span>
            </button>
            <button class="btn btn-ghost btn-sm" data-action="close-account-drawer" aria-label="关闭">${ICONS.close}</button>
          </div>
        </div>

        <div class="drawer-body">
          <div class="muted" style="font-size:12.5px;margin-bottom:14px;">
            所有 OAuth 凭据独立保存在本机系统凭据管理器中。非当前账号若有实例在线，顶部会自动提示。
          </div>

          ${rowsHtml}

          <div class="settings-group mt-12" style="padding-top:16px;border-top:1px solid var(--border-subtle);">
            <h3 class="settings-group-title">${ICONS.plus}<span>添加或重新授权 Google 账号</span></h3>
            <div class="field">
              <label>账号备注（可选）</label>
              <input class="input" id="add-acc-label" value="${esc(ui.addLabelDraft)}" placeholder="例如 主力号或实验室号，留空默认邮箱" />
            </div>
            <div class="flex-row mt-10">
              <button class="btn btn-primary btn-sm" data-action="begin-oauth" ${ui.busy ? "disabled" : ""}>${ICONS.external}<span>1. 打开 Google 授权页</span></button>
            </div>
            ${
              ui.authUrl
                ? `
                  <div class="mt-10">
                    <div class="muted" style="font-size:12.5px;margin-bottom:8px;">在浏览器中勾选「全选」同意授权，复制生成的授权码粘贴到下方：</div>
                    <a class="btn btn-sm" href="${esc(ui.authUrl)}" target="_blank" rel="noreferrer" data-action="open-external" data-url="${esc(ui.authUrl)}">${ICONS.external}<span>重新打开授权链接</span></a>
                    <div class="flex-row mt-10">
                      <input class="input" id="add-acc-code" value="${esc(ui.authCodeDraft)}" placeholder="粘贴 Google 授权码" style="flex:1;" />
                      <button class="btn btn-local btn-sm" data-action="complete-oauth" ${ui.busy ? "disabled" : ""}>${ICONS.check}<span>2. 完成绑定</span></button>
                    </div>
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
