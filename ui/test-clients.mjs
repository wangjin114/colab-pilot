import assert from "node:assert/strict";
import { build } from "esbuild";

const bundle = await build({
  entryPoints: ["src/views/settings.ts"], bundle: true, write: false, format: "esm",
});
const { renderClientSetup } = await import(
  "data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].contents).toString("base64")
);
const snap = { local: { host_os: "Windows" } };
assert.equal(renderClientSetup(snap), "");
snap.client_setup = { codex: "local/path", claude: "<test>" };
const html = renderClientSetup(snap);
assert.match(html, /PowerShell/);
assert.match(html, /data-client="claude"/);
assert.match(html, /data-client="codex"/);
assert.doesNotMatch(html, /<test>/);
assert.match(html, /&lt;test&gt;/);
snap.local.host_os = "Linux";
assert.doesNotMatch(renderClientSetup(snap), /PowerShell/);
console.log("Client setup checks passed");
