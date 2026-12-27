// Offline checks for the rendered queue and log-derived metrics.
import assert from "node:assert/strict";
import { build } from "esbuild";

const bundle = await build({
  entryPoints: ["src/views/console.ts"], bundle: true, write: false, format: "esm",
});
const { renderConsoleTab } = await import(
  "data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].contents).toString("base64")
);
const snap = { cloud: { assignments: [] }, preferences: { console_history_limit: 15 } };
const job = {
  job_id: "test", target: "colab", account: "<test>", status: "running",
  step: 2, max_steps: 12, code: "train()",
  queue: [{ id: "a", title: "<img onerror=alert()>" }],
  completed_steps: [{ seconds: 1, title: "first", output: "<script>bad</script>" }],
};
const con = {
  job, target: "local", elapsedSec: 4, jobStatus: "running", code: "draft",
  execution: {
    stdout: "Epoch 1/5 loss=0.9 accuracy=0.7\nEpoch 2/5 loss=0.4 acc=91% val_loss=0.35\n",
    stderr: '{"learning_rate": 1e-4, "val_acc": .8}',
  },
};
const html = () => renderConsoleTab(snap, con);
assert.match(html(), /步骤 2 \/ 3/);
assert.match(html(), /data-action="con-enqueue"/);
assert.match(html(), /data-action="con-dequeue" data-item="a"/);
assert.match(html(), /&lt;img/);
assert.doesNotMatch(html(), /<script>|<img onerror/);
assert.match(html(), /<progress max="5" value="2"/);
assert.match(html(), /<strong>0.91<\/strong>/);
assert.match(html(), /<strong>0.0001<\/strong>/);
assert.equal(html().match(/class="metric-cell"/g).length, 5);
assert.equal(html().match(/<polyline/g).length, 2);
job.auto_stop = true;
assert.doesNotMatch(html(), /data-action="con-enqueue"/);
job.auto_stop = false;
job.read_only = true;
assert.doesNotMatch(html(), /data-action="con-enqueue"/);
assert.match(html(), /data-action="con-interrupt" disabled/);
job.read_only = false;
job.max_steps = 3;
assert.match(html(), /data-action="con-enqueue" disabled/);
con.execution = { stdout: "loss=nan acc=invalid Epoch 2/0 not_loss=7 lr=1e999" };
assert.doesNotMatch(html(), /class="training"/);
con.execution = { stdout: "loss=1\n".repeat(250) };
assert.match(html(), /最近 100 个记录点/);
assert.doesNotMatch(html(), /NaN|Infinity/);
console.log("Console rendering checks passed");
