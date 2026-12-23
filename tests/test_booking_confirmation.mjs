import assert from "node:assert/strict";
import fs from "node:fs";

const html = fs.readFileSync("webapp/index.html", "utf8");
const functionText = html.match(/async function confirmBooking\(\) \{[\s\S]*?\n\}/)?.[0];
assert.ok(functionText, "confirmBooking must exist");
assert.match(functionText, /const bookingDate = selectedBookDate/);
assert.match(functionText, /const bookingTime = selectedBookTime/);
assert.match(functionText, /bookingDate, time: bookingTime/);
assert.match(functionText, /bookingDate} в \$\{bookingTime}/);
assert.match(functionText, /if \(bookingBusy\) return/);
assert.match(functionText, /button\.disabled = true/);
assert.match(functionText, /finally/);
assert.match(functionText, /button\.disabled = false/);

console.log("booking confirmation regression checks passed");
