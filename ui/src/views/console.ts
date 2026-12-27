import { ICONS } from "../icons.js";
import { renderMetrics, renderSteps } from "./progress.js";
import type { Snapshot, RecoverableConsoleJob } from "../types.js";
import { esc, formatBytes } from "./accounts.js";

export interface ConsoleUiState {
  target: string;
  account: string;
  highMem: boolean;
  code: string;
  autoStop: boolean;
  pullArtifacts: string;
  confirmed: boolean;
  jobId: string | null;
  job: RecoverableConsoleJob | null;
  queueBusy: boolean;
  reconnecting: boolean;
  jobStatus: string | null;
  elapsedSec: number;
  interrupting: boolean;
  restartingLocalKernel: boolean;
  execution: any | null;
  recoveredNotice: string | null;
  copiedKey: string | null;
  fileSession: string;
  remotePath: string;
  files: Array<{ name: string; path: string; type: string; size?: number; last_modified?: string }>;
  filesLoading: boolean;
  uploading: boolean;
  localUploadOpen: boolean;
  localUploadPath: string;
  useGitignore: boolean;
  incrementalSync: boolean;
  localDownloadDir: string;
  confirmDeletePath: string | null;
}

export function buildCombinedConsoleText(exec: any): string {
  if (!exec) return "";
  const parts: string[] = [];
  if (exec.stdout) parts.push(String(exec.stdout).replace(/\n$/, ""));
  if (exec.display) parts.push(String(exec.display).replace(/\n$/, ""));
  if (exec.stderr) parts.push(`[STDERR]\n${String(exec.stderr).replace(/\n$/, "")}`);
  if (Array.isArray(exec.errors)) {
    for (const e of exec.errors) {
      parts.push(`[ERROR] ${e.ename || "Error"}: ${e.evalue || ""}\n${e.traceback || ""}`);
    }
  }
  return parts.join("\n\n");
}

export function consoleStatusText(status: string | null, interrupting: boolean): string {
  if (interrupting) return "正在发送中断";
  if (status === "starting") return "预热连接中";
  if (status === "running") return "流式执行中";
  if (status === "done") return "执行成功";
  if (status === "interrupted") return "已中断";
  return "执行出错";
}

export function renderConsoleTab(snap: Snapshot, con: ConsoleUiState): string {
  const active = snap.cloud.assignments || [];
  const accounts = snap.accounts?.items || [];
  const isRunning = con.jobStatus === "starting" || con.jobStatus === "running";
  const job = con.job;
  const canQueue = !job?.read_only && job?.status === "running" && !job.interrupt_requested
    && job.max_steps && (job.target === "local" || !job.auto_stop);
  const full = job && (job.step || 1) + (job.queue?.length || 0) >= (job.max_steps || 0);
  const isLocalTarget = con.target === "local";
  const showAccountSelect = !isLocalTarget && (accounts.length > 1 || Boolean(con.account));
  const matchedConAcc = con.account
    ? accounts.find((a) => a.account_id === con.account || a.email === con.account)
    : null;
  const conAccVal = matchedConAcc ? matchedConAcc.account_id : con.account;

  const targetOptions = [
    `<option value="auto" ${con.target === "auto" ? "selected" : ""}>自动选卡（本机 RTX / 云端优选）</option>`,
    `<option value="local" ${con.target === "local" ? "selected" : ""}>本机 Python / RTX 显卡 (0.00 CU/h)</option>`,
    ...active.map(
      (a) =>
        `<option value="session:${esc(a.name)}" ${
          con.target === `session:${a.name}` ? "selected" : ""
        }>活跃实例: ${esc(a.name)} (${esc(a.hardware)} · ${esc(a.shape)})</option>`
    ),
    ...["CPU", "T4", "L4", "A100", "G4"].map(
      (hw) =>
        `<option value="auto:${hw}" ${
          con.target === `auto:${hw}` ? "selected" : ""
        }>按需新建或复用 Colab ${hw}</option>`
    ),
  ].join("");

  const exec = con.execution;
  const combinedText = buildCombinedConsoleText(exec);
  const statusPillCls =
    con.jobStatus === "done"
      ? "pill-ok"
      : con.jobStatus === "running" || con.jobStatus === "starting"
      ? "pill-accent"
      : con.jobStatus === "interrupted"
      ? "pill-warn"
      : "pill-danger";

  const statusTag = con.jobStatus
    ? `<span id="console-status-tag" class="pill ${statusPillCls}">${
        isRunning ? `<span class="pulse-dot"></span>` : ""
      }<span id="console-status-label">${esc(
        consoleStatusText(con.jobStatus, con.interrupting)
      )} · ${con.elapsedSec.toFixed(1)}s</span></span>`
    : "";

  const imagesHtml =
    Array.isArray(exec?.image_previews) && exec.image_previews.length > 0
      ? `<div id="console-images-box" class="output-images">${exec.image_previews
          .map(
            (im: any) =>
              `<img src="data:${esc(im.mime || "image/png")};base64,${im.data_b64 || im.data || ""}" alt="执行输出图像" />`
          )
          .join("")}</div>`
      : `<div id="console-images-box"></div>`;

  const outputSection =
    exec || isRunning
      ? `
        ${
          con.recoveredNotice
            ? `
              <div class="banner banner-info mt-12" style="margin-bottom:0;">
                <div class="banner-body">
                  ${ICONS.history}
                  <span>${esc(con.recoveredNotice)}</span>
                </div>
              </div>
            `
            : ""
        }
        <div class="output-panel">
          <div class="output-head">
            <div class="flex-row">
              ${statusTag}
              <span id="console-exec-meta" class="muted mono" style="font-size:12px;">${
                exec?.hardware
                  ? `目标: ${esc(exec.hardware)} (${esc(exec.session || exec.target || "")})`
                  : isRunning
                  ? "正在连接执行节点..."
                  : ""
              }</span>
              ${
                exec?.artifact_dir
                  ? `<span class="muted mono" style="font-size:12px;">产物目录: ${esc(exec.artifact_dir)}</span>`
                  : ""
              }
            </div>
            <div class="flex-row">
              ${
                exec?.artifact_dir
                  ? `<button class="btn btn-ghost btn-sm" data-action="copy-artifact-dir" data-path="${esc(exec.artifact_dir)}">
                      ${con.copiedKey === "artifact-dir" ? ICONS.check : ICONS.copy}
                      <span>${con.copiedKey === "artifact-dir" ? "已复制路径" : "产物路径"}</span>
                    </button>`
                  : ""
              }
              ${
                combinedText
                  ? `<button class="btn btn-ghost btn-sm" data-action="copy-output">
                      ${con.copiedKey === "console-out" ? ICONS.check : ICONS.copy}
                      <span>${con.copiedKey === "console-out" ? "已复制" : "复制输出"}</span>
                    </button>`
                  : ""
              }
              ${
                !isRunning
                  ? `<button class="btn btn-ghost btn-sm" data-action="con-clear-output">${ICONS.close}<span>清空</span></button>`
                  : ""
              }
            </div>
          </div>
          <div id="console-metrics">${renderMetrics(exec)}</div>
        <pre id="console-output-box" class="output-box">${esc(
            combinedText || (isRunning ? "等待实时输出流..." : "（无文本输出）")
          )}</pre>
          ${imagesHtml}
        </div>
      `
      : "";

  const historyList = snap.console_history || [];
  const historyHtml =
    historyList.length === 0
      ? `<div class="muted" style="font-size:12.5px;">暂无执行记录，每次运行后自动保存，可在设置调整保留条数。</div>`
      : historyList
          .map(
            (h, idx) => `
              <div class="list-row">
                <div class="flex-row" style="overflow:hidden;flex:1;min-width:180px;">
                  <span class="tag ${h.target === "local" ? "tag-local" : "tag-accent"}">${esc(h.hardware || h.target)}</span>
                  <span class="mono" style="font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(
                    h.code.replace(/\s+/g, " ").slice(0, 84)
                  )}</span>
                </div>
                <div class="flex-row">
                  <span class="muted" style="font-size:12px;">${h.elapsed_seconds ?? 0}s</span>
                  <button class="btn btn-ghost btn-sm" data-action="refill-history" data-idx="${idx}">回填</button>
                </div>
              </div>
            `
          )
          .join("");

  const effFileSession = con.fileSession || (active[0]?.name ?? "");
  const parentPath =
    con.remotePath && con.remotePath !== "/content" && con.remotePath !== "/"
      ? con.remotePath.split("/").slice(0, -1).join("/") || "/"
      : "";

  const fileBrowserHtml =
    !snap.cloud.authenticated || active.length === 0
      ? `<div class="muted" style="font-size:12.5px;">启动任意一台云端实例后，即可在此浏览、上传、下载或管理 <span class="mono">/content</span> 目录文件。</div>`
      : `
        <div class="flex-row">
          <select class="select" id="file-session" style="width:180px;">
            ${active
              .map(
                (a) =>
                  `<option value="${esc(a.name)}" ${effFileSession === a.name ? "selected" : ""}>${esc(a.name)} (${esc(
                    a.hardware
                  )})</option>`
              )
              .join("")}
          </select>
          <input class="input mono" id="file-remote-path" value="${esc(con.remotePath)}" style="flex:1;min-width:150px;" />
          ${parentPath ? `<button class="btn btn-sm" data-action="file-cd" data-path="${esc(parentPath)}">上级目录</button>` : ""}
          <button class="btn btn-sm ${con.filesLoading ? "is-spinning" : ""}" data-action="file-refresh" ${con.filesLoading ? "disabled" : ""}>
            ${ICONS.refresh}<span>${con.filesLoading ? "读取中..." : "刷新"}</span>
          </button>
          <button class="btn btn-primary btn-sm" data-action="file-pick-browser" ${con.uploading ? "disabled" : ""}>
            ${ICONS.upload}<span>${con.uploading ? "上传中..." : "直传文件"}</span>
          </button>
          <button class="btn btn-sm" data-action="toggle-local-sync">
            ${ICONS.sliders}<span>${con.localUploadOpen ? "收起本机同步" : "本机路径同步"}</span>
          </button>
        </div>

        ${
          con.localUploadOpen
            ? `
              <div class="runtime-card accent-mid mt-10">
                <div class="form-grid">
                  <div class="field">
                    <label>按本机绝对路径上传大文件或项目目录</label>
                    <div class="flex-row">
                      <input class="input mono" id="local-upload-path" value="${esc(con.localUploadPath)}" placeholder="例如 C:\\Projects\\my-repo" style="flex:1;" />
                      <button class="btn btn-local btn-sm" data-action="submit-local-upload" ${con.uploading ? "disabled" : ""}>${ICONS.upload}<span>同步到当前目录</span></button>
                    </div>
                    <label class="check-line mt-6"><input type="checkbox" id="local-use-gitignore" ${
                      con.useGitignore ? "checked" : ""
                    }/> 遵循 .gitignore 忽略规则</label>
                    <label class="check-line mt-6"><input type="checkbox" id="local-incremental" ${
                      con.incrementalSync ? "checked" : ""
                    }/> 增量同步（按哈希跳过未改动文件）</label>
                  </div>
                  <div class="field">
                    <label>下载到本地保存目录（留空默认 Downloads）</label>
                    <input class="input mono" id="local-download-dir" value="${esc(con.localDownloadDir)}" placeholder="留空默认 ~/Downloads" />
                  </div>
                </div>
              </div>
            `
            : ""
        }

        <div class="list-col mt-10">
          ${
            con.files.length === 0
              ? `<div class="muted" style="font-size:12.5px;">点击「刷新」查看 <span class="mono">${esc(con.remotePath)}</span> 目录内容。</div>`
              : con.files
                  .map((f) => {
                    const isDir = f.type === "directory";
                    const isConfirm = con.confirmDeletePath === f.path;
                    return `
                      <div class="list-row mono">
                        <div class="flex-row" style="overflow:hidden;min-width:160px;">
                          ${
                            isDir
                              ? `<button class="file-name-btn" data-action="file-cd" data-path="${esc(f.path)}">${ICONS.folder}<span>${esc(f.name)}/</span></button>`
                              : `<span class="file-name-label">${ICONS.file}<span>${esc(f.name)}</span></span>`
                          }
                          <span class="muted" style="font-size:12px;">${isDir ? "目录" : formatBytes(f.size)}</span>
                        </div>
                        <div class="flex-row">
                          <button class="btn btn-ghost btn-sm" data-action="file-copy-path" data-path="${esc(f.path)}">
                            ${con.copiedKey === f.path ? ICONS.check : ICONS.copy}
                            <span>${con.copiedKey === f.path ? "已复制" : "路径"}</span>
                          </button>
                          <button class="btn btn-sm" data-action="file-download" data-path="${esc(f.path)}">
                            ${ICONS.download}<span>下载</span>
                          </button>
                          ${
                            isConfirm
                              ? `
                                <button class="btn btn-danger btn-sm" data-action="file-delete-confirm" data-path="${esc(f.path)}">确认删除</button>
                                <button class="btn btn-sm" data-action="file-delete-cancel">取消</button>
                              `
                              : `<button class="btn btn-danger btn-sm" data-action="file-delete-ask" data-path="${esc(f.path)}">${ICONS.trash}<span>删除</span></button>`
                          }
                        </div>
                      </div>
                    `;
                  })
                  .join("")
          }
        </div>
      `;

  return `
    <section class="panel">
      <div class="panel-head">
        <div class="panel-title panel-title-local">
          ${ICONS.terminal}
          <span>流式代码控制台</span>
        </div>
        <div class="snippet-bar" role="group" aria-label="快捷代码片段">
          <button class="snippet-btn" data-action="snippet" data-kind="gpu">${ICONS.gpu}<span>显卡诊断</span></button>
          <button class="snippet-btn" data-action="snippet" data-kind="torch">${ICONS.bolt}<span>PyTorch 测速</span></button>
          <button class="snippet-btn" data-action="snippet" data-kind="plot"><span>绘图测试</span></button>
          <button class="snippet-btn" data-action="snippet" data-kind="disk"><span>磁盘环境</span></button>
        </div>
      </div>

      <fieldset class="console-config" ${isRunning ? "disabled" : ""}>
      <div class="flex-row">
        <select class="select" id="con-target" style="flex:1;min-width:min(230px,100%);">${targetOptions}</select>
        ${
          showAccountSelect
            ? `<select class="select select-compact" id="con-account" title="选择本次云端执行的目标账号">
                <option value="" ${!conAccVal ? "selected" : ""}>当前激活账号</option>
                ${accounts
                  .map(
                    (a) =>
                      `<option value="${esc(a.account_id)}" ${conAccVal === a.account_id ? "selected" : ""}>${esc(
                        a.label || a.email
                      )}</option>`
                  )
                  .join("")}
                ${
                  conAccVal && !accounts.some((a) => a.account_id === conAccVal)
                    ? `<option value="${esc(conAccVal)}" selected>${esc(conAccVal)}</option>`
                    : ""
                }
              </select>`
            : ""
        }
        ${
          !isLocalTarget
            ? `<label class="check-line"><input type="checkbox" id="con-highmem" ${con.highMem ? "checked" : ""}/> High-RAM</label>`
            : ""
        }
        <label class="check-line"><input type="checkbox" id="con-autostop" ${con.autoStop ? "checked" : ""}/> 跑完自动关机</label>
        <label class="check-line"><input type="checkbox" id="con-confirmed" ${con.confirmed ? "checked" : ""}/> 允许高费率机型</label>
      </div>

      ${
        con.autoStop
          ? `
            <div class="flex-row mt-10">
              <input
                class="input input-compact mono"
                id="con-pull-artifacts"
                value="${esc(con.pullArtifacts)}"
                placeholder="关机前自动拉回产物路径或通配符（逗号分隔，例如 /content/outputs/*.pt）"
                style="flex:1;min-width:240px;"
              />
            </div>
          `
          : ""
      }

      </fieldset>
      <div class="editor-frame">
        <textarea class="textarea" id="con-code" spellcheck="false" placeholder="输入 Python 代码、!shell 或 %%bash 脚本，按 Ctrl+Enter 流式运行...">${esc(
          con.code
        )}</textarea>
        <div class="editor-foot">
          <div class="flex-row">
            ${isRunning && canQueue
              ? `<button class="btn btn-primary" data-action="con-enqueue" ${con.queueBusy || full || con.interrupting || con.reconnecting ? "disabled" : ""}>
                  ${ICONS.play}<span>${full ? "队列已满" : "追加到当前会话"}</span>
                </button>`
              : `<button class="btn btn-primary" data-action="con-run" ${isRunning ? "disabled" : ""}>
              ${isRunning ? ICONS.refresh : ICONS.play}
              <span id="console-run-btn-label">${
                isRunning ? `流式运行中 (${con.elapsedSec.toFixed(1)}s)...` : "运行代码 (Ctrl+Enter)"
              }</span>
            </button>`}
            ${
              isRunning
                ? `<button class="btn btn-danger" data-action="con-interrupt" ${con.interrupting || job?.read_only ? "disabled" : ""}>
                    ${ICONS.stop}
                    <span>${con.interrupting ? "正在发送中断..." : "中断并取消后续步骤"}</span>
                  </button>`
                : isLocalTarget
                ? `<button
                    class="btn btn-sm ${con.restartingLocalKernel ? "is-spinning" : ""}"
                    data-action="restart-local-kernel"
                    title="重启本机常驻 Python 内核并释放显存"
                    ${con.restartingLocalKernel ? "disabled" : ""}
                  >${ICONS.refresh}<span>${con.restartingLocalKernel ? "重启中..." : "重启本机内核"}</span></button>`
                : ""
            }
          </div>
          <button class="btn btn-ghost btn-sm" data-action="con-clear-code">${ICONS.trash}<span>清空代码</span></button>
        </div>
      </div>

      ${con.reconnecting ? `<div class="banner banner-info">连接暂时中断，正在重新查询状态。请勿重复运行。</div>` : ""}
      ${renderSteps(job)}
      ${outputSection}
    </section>

    <section class="panel">
      <div class="panel-head">
        <div class="panel-title panel-title-cloud">
          ${ICONS.folder}
          <span>云端 /content 文件浏览</span>
        </div>
      </div>
      ${fileBrowserHtml}
    </section>

    <section class="panel">
      <div class="panel-head">
        <div class="panel-title">${ICONS.history}<span>执行历史 (${historyList.length}/${snap.preferences.console_history_limit})</span></div>
        ${
          historyList.length > 0
            ? `<button class="btn btn-ghost btn-sm" data-action="clear-history">${ICONS.trash}<span>清空历史</span></button>`
            : ""
        }
      </div>
      <div class="list-col">${historyHtml}</div>
    </section>
  `;
}
