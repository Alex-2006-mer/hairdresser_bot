import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync("webapp/index.html", "utf8");
const script = html.match(/function formatClientDate[\s\S]*?(?=\nasync function loadDayoffs)/)?.[0];
assert.ok(script, "client profile functions must exist");

const nodes = new Map();
function node() {
  return { innerHTML: "", textContent: "", scrollTop: 0, disabled: false,
    classList: { add() {}, remove() {}, toggle() {} },
    insertAdjacentHTML(_position, value) { this.innerHTML += value; },
  };
}
for (const id of ["clientsList", "admin-clients", "admin-client-profile", "clientProfileContent"]) nodes.set(id, node());
const response = {
  client: { name: "Test User", username: "tester", source: "telegram", registered_at: "2026-12-24T10:00:00" },
  statistics: { total: 1, upcoming: 1, completed: 0, canceled: 0, past: 0 },
  next_booking: { date: "2099-01-02", time: "14:00" },
  upcoming_bookings: [{ date: "2099-01-02", time: "14:00", status: "booked" }],
  history: [], pagination: { limit: 10, offset: 0, has_more: false },
};
const context = {
  document: { getElementById: (id) => { if (!nodes.has(id)) nodes.set(id, node()); return nodes.get(id); } },
  window: { scrollY: 0, scrollTo() {} },
  tg: { BackButton: { show() {}, hide() {}, onClick() {}, offClick() {} } },
  apiFetch: async () => ({ ok: true, json: async () => response }),
  userId: 99, clientProfileClientId: null, clientProfileOffset: 0, clientProfileLimit: 10,
  clientProfileSeq: 0, clientsScrollTop: 0,
  esc: (value) => String(value),
};
vm.createContext(context);
vm.runInContext(`${script}; globalThis.openClientProfile = openClientProfile;`, context);
await context.openClientProfile(10);
assert.match(nodes.get("clientProfileContent").innerHTML, /Test User/);
assert.match(nodes.get("clientProfileContent").innerHTML, /Telegram/);
assert.match(nodes.get("clientProfileContent").innerHTML, /02\.01\.2099/);
assert.equal(context.clientProfileClientId, 10);

const stale = [];
context.apiFetch = (url) => new Promise((resolve) => stale.push({ url, resolve }));
const first = context.openClientProfile(10);
const second = context.openClientProfile(-1);
stale[1].resolve({ ok: true, json: async () => ({ ...response, client: { ...response.client, name: "Manual" } }) });
await second;
stale[0].resolve({ ok: true, json: async () => response });
await first;
assert.match(nodes.get("clientProfileContent").innerHTML, /Manual/);
assert.doesNotMatch(nodes.get("clientProfileContent").innerHTML, /Test User/);

console.log("client profile functional checks passed");
