import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync("webapp/index.html", "utf8");
const script = html.split("<script>").at(-1).split("</script>")[0];
const source = script.slice(script.indexOf("function openQuickAdd"), script.indexOf("async function submitQuickAdd"));
const nodes = new Map();
let inputHandler;
const makeNode = () => ({ value: "", innerHTML: "", classList: { add() {}, remove() {}, toggle() {} }, focus() {}, querySelectorAll: () => [], addEventListener(_event, handler) { inputHandler = handler; } });
for (const id of ["quickName", "quickClientSuggestions", "quickSelectedClient", "quickAddWhen"]) nodes.set(id, makeNode());
const clients = ["Александр", ...Array.from({ length: 10 }, (_, i) => `Александр ${i + 1}`)].map((name, i) => ({ id: i + 1, name, username: "", source: "manual", registered_at: "2030-01-01" }));
const context = {
  document: { getElementById: (id) => nodes.get(id) },
  apiFetch: async () => ({ json: async () => ({ clients }) }),
  userId: 99, quickSearchSeq: 0, quickSearchTimer: null, quickClientId: null, quickExactMatch: false,
  quickDate: null, quickTime: null, openModalById() {}, formatDateRu: () => "date", esc: (v) => v,
  setTimeout, clearTimeout, URLSearchParams, console,
};
vm.createContext(context);
vm.runInContext(`${source}; globalThis.searchQuickClients=searchQuickClients; globalThis.normalizeQuickClientName=normalizeQuickClientName;`, context);
await context.searchQuickClients("Александр");
assert.match(nodes.get("quickClientSuggestions").innerHTML, /Александр/);
assert.equal(context.quickExactMatch, true);
assert.ok(nodes.get("quickClientSuggestions").innerHTML.indexOf("Александр<") < nodes.get("quickClientSuggestions").innerHTML.indexOf("Александр 1"));
assert.ok((nodes.get("quickClientSuggestions").innerHTML.match(/data-client-id=/g) || []).length >= 11);
nodes.get("quickName").value = "Пётр";
inputHandler({ target: nodes.get("quickName") });
assert.equal(nodes.get("quickClientSuggestions").innerHTML, "");
assert.equal(context.quickExactMatch, false);
console.log("quick autocomplete functional checks passed");
