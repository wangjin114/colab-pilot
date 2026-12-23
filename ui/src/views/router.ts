import { ICONS } from "../icons.js";
import type { Recommendation, Snapshot } from "../types.js";
import { esc } from "./accounts.js";

export interface RouterUiState {
  taskType: string;
  useModelMode: boolean;
  vramGb: number;
  modelSizeB: number;
  precision: string;
  minutes: number;
  requiresBf16: boolean;
  preferLocal: boolean;
  highMem: boolean;
  account: string;
  loading: boolean;
  result: Recommendation | null;
}

export function renderRouterTab(snap: Snapshot, sim: RouterUiState): string {
  const rec = sim.result;
  const p = snap.local.primary;
  const accounts = snap.accounts?.items || [];
  const minPct = Math.max(0, Math.min(100, ((sim.minutes - 1) / 119) * 100));
  const vramPct = Math.max(0, Math.min(100, (sim.vramGb / 96) * 100));

  return `
    <section class="panel">
      <div class="panel-head">
        <div class="panel-title">
          ${ICONS.compass}
          <span>混合算力选卡顾问</span>
        </div>
        <span class="muted" style="font-size:12.5px;">
          本机空闲 ${p ? `${p.vram_free_gb.toFixed(2)} GB (${esc(p.name.replace(/^NVIDIA GeForce /, ""))})` : "无本机 GPU"} · 账号池 ${accounts.length} 个
        </span>
      </div>

      <div class="preset-grid">
        <button class="scenario-card scenario-card-local" data-action="sim-preset" data-preset="local_fast">
          <div class="scenario-card-head">${ICONS.gpu}<span>本机轻量推理</span></div>
          <div class="scenario-card-meta">4 GB 显存 · 约 8 分钟</div>
        </button>
        <button class="scenario-card" data-action="sim-preset" data-preset="t4_quant">
          <div class="scenario-card-head">${ICONS.cloud}<span>14B 量化推理</span></div>
          <div class="scenario-card-meta">11 GB 显存 · 约 15 分钟</div>
        </button>
        <button class="scenario-card" data-action="sim-preset" data-preset="l4_bf16">
          <div class="scenario-card-head">${ICONS.bolt}<span>BF16 生图与评测</span></div>
          <div class="scenario-card-meta">18 GB 显存 · 约 18 分钟</div>
        </button>
        <button class="scenario-card" data-action="sim-preset" data-preset="a100_lora">
          <div class="scenario-card-head">${ICONS.server}<span>大模型 LoRA 微调</span></div>
          <div class="scenario-card-meta">34 GB 显存 · 约 35 分钟</div>
        </button>
      </div>

      <div class="form-grid">
        <div class="field">
          <label>任务类型</label>
          <select class="select" id="sim-task">
            ${[
              ["inference", "模型推理 / 评测 (inference)"],
              ["finetune", "LoRA / QLoRA 微调 (finetune)"],
              ["training", "全量训练 (training)"],
              ["diffusion", "图像 / 视频生成 (diffusion)"],
              ["whisper", "语音转录 (whisper)"],
              ["embedding", "批量向量化 (embedding)"],
              ["general", "通用 CUDA 计算 (general)"],
            ]
              .map(([v, label]) => `<option value="${v}" ${sim.taskType === v ? "selected" : ""}>${label}</option>`)
              .join("")}
          </select>
        </div>

        <div class="field">
          <label>
            <span>预计运行时长</span>
            <strong id="sim-minutes-val" style="color:var(--accent);">${sim.minutes} 分钟</strong>
          </label>
          <input class="range-slider" type="range" id="sim-minutes" min="1" max="120" value="${sim.minutes}" style="--range-pct:${minPct}%;" />
        </div>

        ${
          sim.useModelMode
            ? `
              <div class="field">
                <label>模型参数量 (Billion)</label>
                <input class="input" type="number" step="0.5" min="0.5" max="200" id="sim-model-b" value="${sim.modelSizeB}" />
              </div>
              <div class="field">
                <label>数值精度</label>
                <select class="select" id="sim-precision">
                  ${["int4", "int8", "bf16", "fp16", "fp32"]
                    .map((pr) => `<option value="${pr}" ${sim.precision === pr ? "selected" : ""}>${pr.toUpperCase()}</option>`)
                    .join("")}
                </select>
              </div>
            `
            : `
              <div class="field">
                <label>
                  <span>预估显存需求</span>
                  <strong id="sim-vram-val" style="color:var(--accent);">${sim.vramGb} GB</strong>
                </label>
                <input class="range-slider" type="range" id="sim-vram" min="0" max="96" step="1" value="${sim.vramGb}" style="--range-pct:${vramPct}%;" />
              </div>
            `
        }

        <div class="field">
          <label>账号池范围</label>
          <select class="select" id="sim-account">
            <option value="" ${sim.account === "" ? "selected" : ""}>跨全部账号优选（优先消耗临期额度）</option>
            ${accounts
              .map(
                (a) =>
                  `<option value="${esc(a.account_id)}" ${sim.account === a.account_id ? "selected" : ""}>仅使用 ${esc(
                    a.label || a.email
                  )}</option>`
              )
              .join("")}
          </select>
        </div>
      </div>

      <div class="router-options">
        <label class="check-line"><input type="checkbox" id="sim-use-model" ${sim.useModelMode ? "checked" : ""}/> 按模型参数量与精度推算显存</label>
        <label class="check-line"><input type="checkbox" id="sim-bf16" ${sim.requiresBf16 ? "checked" : ""}/> 需要原生 BF16 / FP8 加速</label>
        <label class="check-line"><input type="checkbox" id="sim-highmem" ${sim.highMem ? "checked" : ""}/> 需要 High-RAM 高内存</label>
        <label class="check-line"><input type="checkbox" id="sim-prefer-local" ${sim.preferLocal ? "checked" : ""}/> 显存够用时优先本机</label>
      </div>

      <div class="flex-row mt-12">
        <button class="btn btn-primary ${sim.loading ? "is-spinning" : ""}" data-action="run-sim" ${sim.loading ? "disabled" : ""}>
          ${sim.loading ? ICONS.refresh : ICONS.compass}
          <span>${sim.loading ? "正在结合实时遥测计算..." : "评估最优算力方案"}</span>
        </button>
      </div>

      ${
        rec
          ? `
            <div class="verdict-card ${
              rec.target === "local"
                ? "verdict-local"
                : rec.target === "colab"
                ? "verdict-colab"
                : "verdict-blocked"
            }">
              <div class="verdict-head">
                <div>
                  <div class="status-label ${
                    rec.target === "local"
                      ? "status-local"
                      : rec.target === "colab"
                      ? "status-accent"
                      : "status-danger"
                  }">
                    ${rec.target === "local" ? ICONS.gpu : rec.target === "colab" ? ICONS.cloud : ICONS.alert}
                    <span>${
                      rec.target === "local"
                        ? "推荐本机执行"
                        : rec.target === "colab"
                        ? "推荐上云执行"
                        : "当前调度受阻"
                    }</span>
                    ${
                      rec.recommended_account
                        ? `<span class="muted">· 优选账号 ${esc(rec.recommended_account)}</span>`
                        : ""
                    }
                  </div>
                  <div class="verdict-target">${esc(rec.accelerator || "无可用目标")}</div>
                </div>
                <div class="verdict-cost">
                  <strong>${rec.estimated_cost_cu != null ? `${rec.estimated_cost_cu.toFixed(2)} CU` : "0.00 CU"}</strong>
                  <span>${rec.rate_cu_per_hr != null ? `${rec.rate_cu_per_hr.toFixed(2)} CU/h · 预计 ${rec.estimated_minutes} 分钟` : "本机免计费"}</span>
                </div>
              </div>

              <div class="verdict-meta">
                <span>需求显存 <b>${rec.required_vram_gb} GB</b> (${esc(rec.vram_source)})</span>
                <span>本机安全可用 <b>${rec.local_usable_vram_gb} GB</b></span>
                <span>预算确认闸门 <b>${rec.approval_required ? "需手动确认" : "可自动放行"}</b></span>
              </div>

              <ul class="reason-list">
                ${rec.reasons.map((r) => `<li>${ICONS.check}<span>${esc(r)}</span></li>`).join("")}
              </ul>

              ${
                rec.approval_reasons.length > 0
                  ? `<div class="banner banner-warn" style="margin:0 0 12px;"><div class="banner-body">${ICONS.shield}<span><strong>预算守卫提示：</strong>${rec.approval_reasons
                      .map((r) => esc(r))
                      .join("；")}</span></div></div>`
                  : ""
              }

              ${
                rec.alternatives.length > 0
                  ? `<div class="muted" style="font-size:12.5px;margin-bottom:8px;">备选云端机型：${rec.alternatives
                      .map((alt) => `${alt.accelerator} (${alt.vram_gb}GB · ${alt.rate_cu_per_hr} CU/h · 约 ${alt.estimated_cost_cu} CU)`)
                      .join(" / ")}</div>`
                  : ""
              }

              ${
                rec.failover_candidates && rec.failover_candidates.length > 0
                  ? `<div class="muted" style="font-size:12.5px;margin-bottom:12px;">容量满自动容错备选：${rec.failover_candidates
                      .slice(0, 3)
                      .map((fc) => {
                        const accObj = fc.account_id
                          ? accounts.find((a) => a.account_id === fc.account_id || a.email === fc.account_id)
                          : null;
                        const accLabel = accObj
                          ? accObj.label || accObj.email
                          : fc.account_id || "当前账号";
                        const hm = fc.high_mem ? " High-RAM" : "";
                        const rate =
                          fc.rate_cu_per_hr != null ? ` (${fc.rate_cu_per_hr.toFixed(2)} CU/h)` : "";
                        return `${esc(accLabel)} · ${esc(fc.accelerator)}${hm}${rate}`;
                      })
                      .join(" / ")}</div>`
                  : ""
              }

              <div class="flex-row">
                ${
                  rec.target !== "blocked"
                    ? `<button class="btn btn-local" data-action="sim-to-console">${ICONS.terminal}<span>带入控制台运行</span></button>`
                    : ""
                }
                ${
                  rec.target === "colab" && rec.accelerator
                    ? `<button class="btn btn-primary" data-action="sim-open-create" data-gpu="${esc(rec.accelerator)}">${ICONS.plus}<span>展开建机配置</span></button>`
                    : ""
                }
              </div>
            </div>
          `
          : ""
      }
    </section>
  `;
}
