import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync("webapp/index.html", "utf8");
const script = html.split("<script>").at(-1).split("</script>")[0];
const start = script.indexOf("function scheduleDaysLabel");
const end = script.indexOf("async function addDayoff");
const nodes = new Map();
function node(value = "") { return { value, textContent: "", checked: false, disabled: false, innerHTML: "", addEventListener() {}, classList: { toggle() {}, add() {}, remove() {} } }; }
for (const id of ["settingsLoading", "settingsCards", "settingsEditor", "summaryTime", "summaryDuration", "summaryDays", "summaryBreak", "scheduleStart", "scheduleEnd", "scheduleDuration", "scheduleBreak", "scheduleBreakStart", "scheduleBreakEnd", "scheduleBreakFields", "scheduleWeekdays", "saveScheduleBtn", "vacationList", "vacStart", "vacEnd", "dateScheduleList", "dateScheduleDate"]) nodes.set(id, node());
const context = {
  userId: 99, adminSelectedDate: null, scheduleRequestSeq: 0, scheduleState: null, document: { body: { classList: { add() {}, remove() {} } }, getElementById: id => nodes.get(id) || (nodes.set(id, node()), nodes.get(id)), querySelectorAll: selector => selector === ".weekday:checked" ? [{ value: "0" }, { value: "2" }] : [] },
  tg: { showAlert: message => { context.alert = message; } }, window: {},
  apiFetch: async (url, options) => {
    context.calls.push({ url, options });
    if (url.includes("work-schedule") && options?.method === "PUT") return { ok: false, json: async () => ({ detail: "conflict" }) };
    if (url.includes("work-schedule")) return { ok: true, json: async () => ({ start: "09:00", end: "18:30", duration: 30, weekdays: [0, 1, 2, 3, 4], break_enabled: false, revision: 1 }) };
    return { ok: true, json: async () => ({ vacations: [], schedules: [] }) };
  },
  calls: [], loadDayoffs() {}, loadAdminBookings() {}, loadVacations: async () => {}, loadDateSchedules: async () => {},
};
for (const [id, value] of nodes) context[id] = value;
vm.createContext(context);
vm.runInContext(`${script.slice(start, end)}; globalThis.loadScheduleSettings=loadScheduleSettings; globalThis.openScheduleEditor=openScheduleEditor; globalThis.closeScheduleEditor=closeScheduleEditor;`, context);

await context.loadScheduleSettings();
assert.equal(nodes.get("summaryTime").textContent, "09:00–18:30 ›");
assert.equal(nodes.get("summaryDuration").textContent, "30 мин ›");
context.openScheduleEditor("time");
assert.match(nodes.get("settingsEditor").innerHTML, /Рабочее время/);
context.closeScheduleEditor();
assert.equal(nodes.get("settingsEditor").innerHTML, "");
assert.equal(nodes.get("summaryTime").textContent, "09:00–18:30 ›");
assert.equal(nodes.get("saveScheduleBtn").disabled, false);
console.log("work schedule functional checks passed");
