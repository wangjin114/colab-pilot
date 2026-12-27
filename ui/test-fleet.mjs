// Offline rendering regression. Run with node test-fleet.mjs after npm ci.
import assert from "node:assert/strict";
import { build } from "esbuild";

const bundle = await build({
  entryPoints: ["src/views/fleet.ts"], bundle: true, write: false, format: "esm",
});
const { renderFleet, fleetUncertain } = await import(
  "data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].contents).toString("base64")
);
const account = {
  authenticated: true, account_id: "a", balance: 12, burn_rate: 2, assignments_count: 1,
  assignments: [{ name: "<test>", endpoint: "shared", hardware: "T4" }],
};
const snap = {
  cloud: { account_id: "a" }, preferences: { low_balance_threshold: 10 },
  accounts: { items: [account, { ...account, account_id: "b", balance: 30, burn_rate: 3,
    expiring_units: 5, expiring_days: 2 }, { account_id: "c", authenticated: false, balance: null }] },
};
const ui = {confirmOtherStop: { account: "b", endpoint: "shared", force: true }};
const render = (filter = "all") => renderFleet(snap, ui, filter);
const html = render();
assert.match(html, /42\.00/);
assert.match(html, /5\.00/);
assert.match(html, /6 小时 0 分/);
assert.match(html, /10 小时 0 分/);
assert.match(html, /1 个账号的数据不完整/);
assert.match(html, /&lt;test&gt;/);
assert.doesNotMatch(html, /<test>/);
assert.match(html, /other-stop-confirm" data-account="b" data-endpoint="shared" data-force="1"/);
assert.match(html, /rt-stop-ask" data-account="a"/);
assert.doesNotMatch(render("running"), /需重新授权/);
assert.doesNotMatch(render("attention"), /data-account="a"/);
assert.match(render("attention"), /2 天后到期/);
assert.equal(fleetUncertain(snap), true);
snap.accounts.items.pop();
assert.equal(fleetUncertain(snap), false);
account.usage_known = false;
assert.equal(fleetUncertain(snap), true);
assert.doesNotMatch(render(), /6 小时 0 分/);
snap.accounts.items = [{ ...account, balance: 888, error: "offline", usage_known: undefined }];
assert.doesNotMatch(render(), /888/);
snap.accounts.items = [];
assert.match(render(), /还没有绑定账号/);
console.log("Fleet rendering checks passed");
