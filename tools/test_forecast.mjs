// node tools/test_forecast.mjs
import assert from "node:assert/strict";
import { history, expected, plan, changes, rhythm, error } from "../web/js/forecast.js";

const now = new Date(2027, 0, 14, 12).getTime() / 1000, DAY = 86400;                    // a Thursday at noon
const lines = [];
for (let ago = 0; ago <= 28; ago++) {
  const friday = new Date((now - ago * DAY) * 1000).getDay() === 5;
  lines.push([ago, 17, "banana", ago ? (friday ? 20000 : 5000) : 2000, 35, friday ? 9 : 3]);
}
lines.push([20, 9, "date", 3000, 60, 1]);
const products = [{ id: "banana", name: "Banana", active: 1, stock_g: 16000 }, { id: "date", name: "Date", active: 1, stock_g: null }, { id: "kiwi", name: "Kiwi", active: 1, stock_g: 100 }];
const h = history(lines, now - 28 * DAY, now);

assert.equal(h.span, 28);
assert.ok(expected(h, "banana", -1) > 14000, "Friday is expected to be strong");
assert.ok(expected(h, "banana", -2) < 7000, "Saturday is a normal day");
assert.equal(expected(h, "kiwi", -1), 0);
const [banana, date] = plan(h, products, 3);
assert.equal(banana.ends, 1, "today's rest and Friday use up 16 kg");
assert.ok(banana.buy > 10000 && banana.buy % 500 === 0);
assert.equal(date.buy, null, "no stock is counted: no advice on buying");
assert.ok(error(h) < .15, "a regular shop is predicted well");
assert.equal(error(history(lines.slice(0, 5), now - 5 * DAY, now)), null);
assert.equal(plan(history([], null, now), products, 3).length, 0);
const r = rhythm(h);
assert.deepEqual([r.busiest, r.hours], [5, [17, 17]]);
assert.equal(rhythm(history([], null, now)), null);
assert.equal(changes(h, products)[0].now, 245);
assert.equal(changes(h, products)[1].sold, 20);
console.log("forecast: all good");
