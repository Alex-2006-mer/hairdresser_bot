import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync("webapp/index.html", "utf8");
const functionText = html.match(/async function confirmBooking\(\) \{[\s\S]*?\n\}/)?.[0];
assert.ok(functionText, "confirmBooking must exist");

function createHarness(fetchImpl) {
  const button = { disabled: false, classList: { add() {}, remove() {} } };
  const alerts = [];
  const context = {
    selectedBookDate: "2030-01-02", selectedBookTime: "12:00", bookingBusy: false,
    userId: 7, apiFetch: fetchImpl, tg: { showAlert: (message) => alerts.push(message) },
    document: { getElementById: () => button }, loadBookSlots: () => {},
  };
  vm.createContext(context);
  vm.runInContext(`${functionText}; globalThis.confirmBooking = confirmBooking;`, context);
  return { context, button, alerts };
}

const deferred = {};
let normalCalls = 0;
const normal = createHarness(() => new Promise((resolve) => {
  normalCalls += 1;
  deferred.resolve = resolve;
}));
const first = normal.context.confirmBooking();
const second = normal.context.confirmBooking();
assert.equal(normal.context.bookingBusy, true);
assert.equal(normal.button.disabled, true);
await second;
assert.equal(normalCalls, 1, "double click must be ignored");
normal.context.selectedBookDate = "2030-01-03";
normal.context.selectedBookTime = "15:30";
deferred.resolve({ json: async () => ({ ok: true }) });
await first;
assert.match(normal.alerts[0], /2030-01-02.*12:00/);
assert.equal(normal.context.selectedBookDate, "2030-01-03");
assert.equal(normal.context.selectedBookTime, "15:30");
assert.equal(normal.button.disabled, false);

let calls = 0;
const retry = createHarness(async () => {
  calls += 1;
  if (calls === 1) throw new Error("network");
  return { json: async () => ({ ok: false, error: "slot busy" }) };
});
await retry.context.confirmBooking();
assert.equal(retry.button.disabled, false);
await retry.context.confirmBooking();
assert.equal(calls, 2);
assert.equal(retry.button.disabled, false);
assert.ok(retry.alerts.some((message) => message.includes("network")));
assert.ok(retry.alerts.some((message) => message.includes("slot busy")));

console.log("booking confirmation functional checks passed");
