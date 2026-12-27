import type { RecoverableConsoleJob } from "../types.js";
import { esc } from "./accounts.js";

const labels = { loss: "Loss", val_loss: "Val loss", accuracy: "Accuracy", val_accuracy: "Val accuracy", lr: "学习率" };
type Metric = keyof typeof labels;
const pattern = /\b(val_loss|loss|val_accuracy|val_acc|accuracy|acc|learning_rate|lr)["']?\s*[:=]\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(%?)(?=$|[\s,;|}\]])/gi;

export function renderMetrics(exec: any): string {
  const log = [exec?.stdout, exec?.stderr].map(x => String(x || "").slice(-32000)).join("\n");
  const series = new Map<Metric, number[]>();
  for (const match of log.matchAll(pattern)) {
    const key = match[1].toLowerCase().replace(/learning_rate/, "lr").replace(/acc$/, "accuracy") as Metric;
    const value = Number(match[2]) / (match[3] ? 100 : 1);
    if (!Number.isFinite(value)) continue;
    if (!series.has(key)) series.set(key, []);
    series.get(key)!.push(value);
  }
  const epoch = [...log.matchAll(/\bepoch\s*[:=]?\s*(\d+)\s*\/\s*(\d+)/gi)].pop();
  const n = Number(epoch?.[1]), total = Number(epoch?.[2]);
  const progress = n >= 0 && total >= n && total > 0 && Number.isSafeInteger(total)
    ? `<div class="epoch-line">Epoch ${n} / ${total}<progress max="${total}" value="${n}"></progress></div>` : "";
  if (!progress && !series.size) return "";
  const cards = [...series].map(([key, values]) => {
    const samples = values.slice(-100);
    const min = Math.min(...samples), max = Math.max(...samples);
    const scale = Math.max(Math.abs(min), Math.abs(max)) || 1;
    const points = samples.map((v, i) => {
      const y = min === max ? .5 : (max / scale - v / scale) / (max / scale - min / scale);
      return `${(i * 98 / (samples.length - 1 || 1) + 1).toFixed(1)},${(2 + 22 * y).toFixed(1)}`;
    }).join(" ");
    const value = Number(samples[samples.length - 1].toPrecision(5));
    return `<div class="metric-cell"><span>${labels[key]}</span><strong>${value}</strong>
      ${samples.length > 1 ? `<svg viewBox="0 0 100 26" preserveAspectRatio="none" role="img" aria-label="最近 ${samples.length} 个记录点">
        <polyline fill="none" stroke="currentColor" stroke-width="1.6" vector-effect="non-scaling-stroke" points="${points}"/></svg>` : ""}
    </div>`;
  }).join("");
  return `<div class="training" title="从当前步骤的输出提取，曲线按记录顺序显示最近 100 个值，各自独立缩放">${progress}<div class="metrics-grid">${cards}</div></div>`;
}

export function renderSteps(job: RecoverableConsoleJob | null): string {
  if (!job?.step) return "";
  const queue = job.queue || [];
  const completed = job.completed_steps || [];
  const cloud = job.target === "colab";
  const target = cloud ? [job.account, job.execution?.session || job.execution?.hardware].filter(Boolean).join(" · ") : "本机 Python";
  const note = job.finished ? "" : job.read_only ? "任务由另一个服务运行，请在原窗口管理队列。" : cloud && job.auto_stop ? "已开启自动关机，无法追加步骤。"
    : "后续步骤只使用当前会话，失败或中断后不再继续。" + (cloud ? " 云端实例持续计费。" : "");
  return `<section class="step-list" aria-label="执行队列">
    <div class="step-row"><strong>步骤 ${job.step} / ${job.step + (job.pending_count ?? queue.length) + (job.skipped || 0)}</strong>
      <span class="muted">${esc(target)}</span></div>
    ${completed.map((s, i) => `<details><summary>${i + 1} · ${esc(s.title)} · ${s.seconds.toFixed(1)}s</summary>
        <pre class="output-box">${esc(s.output || "（无文本输出）")}</pre></details>`).join("")}
    <div class="step-row current"><span>${job.step} · ${esc((job.code || "").split("\n")[0].slice(0, 90))}</span></div>
    ${queue.map((s, i) => `<div class="step-row"><span>${job.step! + i + 1} · ${esc(s.title)}</span>
      <button class="btn btn-ghost btn-sm" data-action="con-dequeue" data-item="${esc(s.id)}">移除</button></div>`).join("")}
    ${job.skipped ? `<span class="pill pill-warn">${job.skipped} 步未执行</span>` : ""}
    ${note ? `<small class="muted">${note}</small>` : ""}
  </section>`;
}
