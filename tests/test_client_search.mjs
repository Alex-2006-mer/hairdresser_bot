import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync("webapp/index.html", "utf8");
const script = html.split("<script>").at(-1).split("</script>")[0];
const start = script.indexOf("async function loadClients");
const end = script.indexOf("function formatClientDate");
const source = script.slice(start, end);
const nodes = new Map();
const node = () => ({ innerHTML: "", value: "", textContent: "", style: {}, scrollTop: 0, classList: { add() {}, remove() {}, toggle() {} }, appendChild() {}, addEventListener() {}, focus() {} });
nodes.set("clientsList", node()); nodes.set("clientSearch", node()); nodes.set("clientSearchClear", node());
let requests = [];
const context = {
  document: { getElementById: (id) => nodes.get(id) },
  userId: 99, clientFilter: "all", clientsLoadSeq: 0, clientSearchTimer: null,
  apiFetch: (url) => { requests.push(url); return Promise.resolve({ ok: true, json: async () => ({ clients: [], counts: { all: 0, telegram: 0, manual: 0 } }) }); },
  updateClientFilterCounts() {}, esc: (value) => value, openClientProfile() {}, setTimeout, clearTimeout, URLSearchParams,
};
vm.createContext(context);
vm.runInContext(`${source}; globalThis.loadClients=loadClients; globalThis.scheduleClientSearch=scheduleClientSearch; globalThis.clearClientSearch=clearClientSearch;`, context);
nodes.get("clientSearch").value = "Алекс";
nodes.get("clientSearchClear").style.display = "block";
context.scheduleClientSearch();
await new Promise((resolve) => setTimeout(resolve, 350));
assert.match(requests[0], /search=%D0%90%D0%BB%D0%B5%D0%BA/);
context.clearClientSearch();
assert.equal(nodes.get("clientSearch").value, "");
assert.equal(nodes.get("clientSearchClear").style.display, "none");
assert.ok(requests.length >= 2);
console.log("client search functional checks passed");
