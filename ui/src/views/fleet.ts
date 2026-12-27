import { ICONS } from "../icons.js";
import type { AccountSummary, Snapshot } from "../types.js";
import { esc, type AccountsUiState } from "./accounts.js";

export type FleetFilter = "all" | "running" | "attention";

const hasUsage = (a: AccountSummary) =>
  a.authenticated === true && (a.usage_known ?? !a.error) && a.burn_rate != null;
// Older panels can return a previous balance on a failed probe without freshness flags.
const hasBalance = (a: AccountSummary) =>
  a.authenticated === true && a.balance != null && (!a.error || a.usage_known !== undefined);
const hasInventory = (a: AccountSummary) =>
  a.authenticated === true && (a.inventory_known ?? !a.error) && a.assignments_count != null;
const running = (a: AccountSummary) => Boolean(a.assignments_count || (a.burn_rate || 0) > 0);
const incomplete = (a: AccountSummary) => !hasUsage(a) || !hasInventory(a) || !hasBalance(a);

export function fleetUncertain(snap: Snapshot) {
  return Boolean(snap.cloud.error || snap.accounts?.items.some(incomplete));
}

function remaining(a: AccountSummary) {
  if (!hasUsage(a) || !hasBalance(a) || a.balance == null || !a.burn_rate || a.burn_rate <= 0) return "—";
  const minutes = Math.floor((Math.max(0, a.balance) * 60) / a.burn_rate);
  if (!minutes) return a.balance > 0 ? "< 1 分钟" : "已耗尽";
  return minutes < 60 ? `${minutes} 分钟` : `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
}

function accountRow(a: AccountSummary, snap: Snapshot, ui: AccountsUiState) {
  const current = a.account_id === snap.cloud.account_id;
  const id = esc(a.account_id);
  const identity = esc(a.email || a.account_id);
  const expires = a.expiring_days != null && a.expiring_units != null
    ? `${a.expiring_units.toFixed(2)} CU · ${a.expiring_days <= 0 ? "今天" : a.expiring_days + " 天后"}到期`
    : "暂无到期记录";
  const detail = a.authenticated === false ? "需重新授权"
    : !hasInventory(a) ? "实例待确认" : !hasUsage(a) ? "速率待确认"
    : !hasBalance(a) ? "余额待确认" : running(a) ? "活跃" : "空闲";
  const instances = (a.assignments || []).map(vm => {
    const endpoint = esc(vm.endpoint);
    const confirm = ui.confirmOtherStop;
    const selected = confirm?.account === a.account_id && confirm.endpoint === vm.endpoint;
    const busy = ui.stoppingOtherKey === a.account_id + "::" + vm.endpoint;
    const attrs = `data-account="${id}" data-endpoint="${endpoint}"`;
    return `<div class="fleet-vm">
      <span class="tag tag-accent">${esc(vm.hardware)}</span>
      <strong>${esc(vm.name)}</strong>
      <small>${esc(vm.shape)} · ${endpoint}</small>
      ${vm.kernel_status === "busy" ? '<span class="tag">执行中</span>' : ""}
      <div class="flex-row">
        ${busy ? "释放中…" : !current && selected ? `
          <button class="btn btn-sm btn-danger" data-action="other-stop-confirm" ${attrs} data-force="${confirm.force ? 1 : 0}">
            ${confirm.force ? "强制中断并释放" : "确认释放"} ${esc(vm.name)}</button>
          <button class="btn btn-sm" data-action="other-stop-cancel">取消</button>`
          : `<button class="btn btn-sm btn-danger" data-action="${current ? "rt-stop-ask" : "other-stop-ask"}" ${attrs}>选择停机</button>`}
      </div>
    </div>`;
  }).join("");
  return `<article class="panel fleet-account">
    <div class="fleet-grid">
      <div>
        <div class="flex-row"><strong>${esc(a.label || a.email || a.account_id)}</strong>
          ${current ? '<span class="tag tag-accent">当前</span>' : ""}
          <span class="${incomplete(a) ? "fleet-warn" : "muted"}">${detail}</span>
        </div>
        <small>${a.label ? identity + " · " : ""}${a.cached ? "缓存 · " : ""}${hasInventory(a) ? a.assignments_count + " 台实例" : "实例数未知"}</small>
      </div>
      <div><small>余额</small><strong>${!hasBalance(a) ? "—" : a.balance!.toFixed(2) + " CU"}</strong><small>${expires}</small></div>
      <div><small>消耗速率</small><strong>${hasUsage(a) ? a.burn_rate!.toFixed(2) + " CU/h" : "—"}</strong></div>
      <div><small>预计可用</small><strong>${esc(remaining(a))}</strong></div>
      <button class="btn btn-sm" data-action="${current ? "go-tab" : "switch-account"}" data-account="${id}" data-tab="overview">
        ${current ? "查看总览" : "切换并查看"}</button>
    </div>
    ${instances}
    ${a.eligible_gpus?.length ? `<small>可选 GPU　${esc(a.eligible_gpus.join(" · "))}</small>` : ""}
  </article>`;
}

export function renderFleet(snap: Snapshot, ui: AccountsUiState, filter: FleetFilter) {
  const rows = snap.accounts?.items || [];
  const attention = (a: AccountSummary) => incomplete(a) ||
    (a.balance != null && a.balance <= snap.preferences.low_balance_threshold) ||
    (a.expiring_days != null && a.expiring_days <= 7 && (a.expiring_units || 0) > 0);
  const groups = { all: rows, running: rows.filter(running), attention: rows.filter(attention) };
  const labels = { all: "全部", running: "活跃", attention: "需关注" };
  const metric = (label: string, items: AccountSummary[], value: number, unit: string) =>
    `<div><small>${label}${items.length < rows.length ? " · 部分" : ""}</small>
    <strong>${items.length ? value.toFixed(unit === "台" ? 0 : 2) : "—"}</strong> ${unit}</div>`;
  const balances = rows.filter(hasBalance);
  const rates = rows.filter(hasUsage);
  const inventories = rows.filter(hasInventory);
  const count = rows.filter(incomplete).length;
  return `<section class="fleet">
    <div class="fleet-head">
      <h2>多账号算力中心</h2>
      <div class="flex-row">
        <button class="btn btn-sm" data-action="open-account-drawer">${ICONS.user}管理账号</button>
        <button class="btn btn-primary btn-sm" data-action="refresh-all-accounts" ${ui.scanningAll ? "disabled" : ""}>
          ${ICONS.refresh}${ui.scanningAll ? "扫描中…" : "扫描全部"}</button>
      </div>
    </div>
    ${!rows.length ? '<div class="panel">还没有绑定账号。打开「管理账号」添加 Google 账号后即可查看算力。</div>' : `
    <div class="panel fleet-totals">
      ${metric("账号余额合计", balances, balances.reduce((n,a) => n + a.balance!, 0), "CU")}
      ${metric("当前总消耗", rates, rates.reduce((n,a) => n + a.burn_rate!, 0), "CU/h")}
      ${metric("运行实例", inventories, inventories.reduce((n,a) => n + a.assignments_count!, 0), "台")}
    </div>
    ${count ? `<div class="fleet-warn" role="status">${count} 个账号的数据不完整，合计仅含已确认的数值。仍可能有实例计费。</div>` : ""}
    <div class="fleet-head">
      <div class="flex-row">${(Object.keys(groups) as FleetFilter[]).map(key =>
        `<button class="btn btn-sm ${key === filter ? "btn-primary" : ""}" aria-pressed="${key === filter}" data-action="fleet-filter" data-filter="${key}">${labels[key]} ${groups[key].length}</button>`).join("")}</div>
      <small>各账号额度独立，时长按当前速率估算。其他账号缓存最多 45 秒。</small>
    </div>
    ${filter === "attention" ? "<small>显示查询不完整、余额触及预警线或 7 天内有额度到期的账号。</small>" : ""}
    ${groups[filter].map(a => accountRow(a, snap, ui)).join("") || '<div class="panel muted">没有符合条件的账号</div>'}`}
  </section>`;
}
