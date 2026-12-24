import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync("webapp/index.html", "utf8");
const script = html.split("<script>").at(-1).split("</script>")[0];
const pick = (name, next) => script.slice(script.indexOf(`function ${name}`), script.indexOf(next));
const snippets = pick("adminTab", "function getDateISO") + pick("closeClientProfile", "async function loadDayoffs");
const nodes = new Map();
function makeNode(hidden = false) {
  return { classList: { hidden, add(name) { if (name === "hidden") this.hidden = true; }, remove(name) { if (name === "hidden") this.hidden = false; }, toggle() {} }, scrollTop: 0 };
}
for (const id of ["admin-schedule", "admin-clients", "admin-settings", "admin-client-profile", "atab-schedule", "atab-clients", "atab-settings", "clientsList"]) nodes.set(id, makeNode(id !== "admin-schedule" && id !== "atab-schedule"));
const backHandlers = new Set();
const context = {
  document: { getElementById: (id) => nodes.get(id) },
  tg: { BackButton: { show() {}, hide() {}, onClick(fn) { backHandlers.add(fn); }, offClick(fn) { backHandlers.delete(fn); } } },
  window: { scrollTo() {}, scrollY: 0 },
  clientProfileSeq: 0, clientProfileClientId: 10, clientsScrollTop: 123, clientsLoadSeq: 0,
  loadClients() {}, loadDayoffs() {}, loadAdminBookings() {}, adminSelectedDate: null,
};
vm.createContext(context);
vm.runInContext(`${snippets}; globalThis.adminTab = adminTab; globalThis.closeClientProfile = closeClientProfile;`, context);

nodes.get("admin-client-profile").classList.remove("hidden");
nodes.get("admin-clients").classList.add("hidden");
context.adminTab("schedule");
assert.equal(nodes.get("admin-client-profile").classList.hidden, true);
assert.equal(nodes.get("admin-schedule").classList.hidden, false);
assert.equal(nodes.get("admin-settings").classList.hidden, true);
assert.equal(context.clientProfileClientId, null);

nodes.get("admin-client-profile").classList.remove("hidden");
context.closeClientProfile();
assert.equal(nodes.get("admin-client-profile").classList.hidden, true);
assert.equal(nodes.get("admin-clients").classList.hidden, false);
assert.equal(backHandlers.size, 0);

context.tg.BackButton.onClick(context.closeClientProfile);
context.tg.BackButton.onClick(context.closeClientProfile);
assert.equal(backHandlers.size, 1, "BackButton must have one handler");
console.log("admin navigation functional checks passed");
