// Advice: what to buy, what runs out, what changed. The arithmetic is in forecast.js; this file says it in plain words.
import { el, get, store, toast, picture, money, button, copyText, tr, LOCALE } from "./core.js";
import { MIN_DAYS, WEEKS, history, plan, changes, rhythm, error } from "./forecast.js";

const DAY = 864e5, kg = g => (g / 1000).toFixed(1) + " kg";
const dayName = (ahead, style = "long") => new Date(Date.now() + ahead * DAY).toLocaleDateString(LOCALE, { weekday: style });
const weekdayName = (d, style = "long") => new Date(2027, 0, 3 + d).toLocaleDateString(LOCALE, { weekday: style });                    // 3 January 2027 is a Sunday
const clock = h => String(h).padStart(2, "0") + ":00";
let horizon = 0;

export async function openAdvice(box) {
  try {
    const [sold, products] = await Promise.all([get(`sales/summary?days=${WEEKS * 7}&offset=${-new Date().getTimezoneOffset()}`), get("products")]);
    const h = history(sold.lines, sold.first);
    box.replaceChildren(...(h.span < MIN_DAYS ? [tooEarly(h)] : [...(sold.sample ? [el("p", { class: "note" }, "These are sample figures, to show the page with five weeks of sales.")] : []), ...page(h, products)]));
  } catch (e) { toast(e.message, true); }
}

function tooEarly(h) {
  const bar = el("i");
  bar.style.width = h.span / MIN_DAYS * 100 + "%";
  return el("div", { class: "card" }, el("h2", {}, "Advice needs a full week of sales"), el("p", {}, `There are ${h.span} of ${MIN_DAYS} days so far. Just go on selling: this page then tells what to buy, what runs out and when your customers come.`), el("span", { class: "bar thick" }, bar));
}

function page(h, products) {
  horizon ||= Number(store.get("horizon", 3));
  const all = plan(h, products, horizon), change = changes(h, products), beat = rhythm(h), off = error(h);
  return [news(all, change, beat), shopping(h, products, off), el("div", { class: "two" }, compare(change), heat(h, beat))];
}

// ---- at most five sentences, the urgent ones first
function news(all, change, beat) {
  const out = [], say = (kind, title, text, where) => out.push(el(where ? "a" : "div", { class: "say " + kind, href: where }, el("b", {}, title), el("span", {}, text)));
  const soon = all.filter(p => p.ends != null && p.ends <= 2).slice(0, 2);
  for (const p of soon) say("hot", p.stock === 0 ? `${p.name} is sold out` : p.ends === 0 ? `${p.name} runs out today` : p.ends === 1 ? `${p.name} runs out tomorrow` : `${p.name} runs out on ${dayName(p.ends)}`, p.stock === 0 ? `You normally sell ${kg(p.daily)} a day.` : `${kg(p.stock)} left, you normally sell ${kg(p.daily)} a day.`);
  const real = change.filter(c => c.before >= 20), up = real.filter(c => c.now > c.before * 1.25).sort((a, b) => b.now - b.before - a.now + a.before)[0], down = real.filter(c => c.now < c.before * .75).sort((a, b) => a.now - a.before - b.now + b.before)[0];
  if (up) say("up", `${up.name} is selling better`, `${money(up.now)} SAR in the last 7 days, ${money(up.before)} SAR in the 7 days before.`);
  if (down) say("down", `${down.name} is selling less`, `${money(down.now)} SAR in the last 7 days, ${money(down.before)} SAR in the 7 days before.`);
  const still = change.filter(c => c.sold > 7 && c.sold < 1e6).sort((a, b) => b.sold - a.sold)[0];
  if (still && out.length < 5) say("down", `${still.name} has not sold for ${still.sold} days`, "Try an offer, or take it off the list.", "#products");
  if (beat && beat.busiest !== beat.quietest && out.length < 5) say("", `${weekdayName(beat.busiest)} is your busiest day`, `Half of all customers come between ${clock(beat.hours[0])} and ${clock(beat.hours[1] + 1)}.`);
  return el("div", { class: "says" }, out.length ? out : [el("div", { class: "say" }, el("b", {}, "Everything is calm"), el("span", {}, "Nothing runs out in the next days and sales are as usual."))]);
}

// ---- the shopping list
function shopping(h, products, off) {
  const card = el("div", { class: "card" });
  const draw = () => {
    const all = plan(h, products, horizon), buy = all.filter(p => p.buy);
    const choose = el("div", { class: "seg", role: "group", "aria-label": "Buy for" }, [[1, "1 day"], [3, "3 days"], [7, "7 days"]].map(([n, text]) => el("button", { "aria-pressed": String(n === horizon), onclick: () => { horizon = n; store.set("horizon", n); draw(); } }, text)));
    const row = p => el("div", { class: "need" }, picture(p.id, p.name), el("span", {}, el("b", {}, p.name), el("small", {}, `sells about ${kg(p.daily)} a day`)),
      el("span", { class: "when" }, p.stock == null ? el("a", { href: "#products" }, "Enter the stock") : el("i", { class: "pill " + (p.ends == null ? "ok" : p.ends <= 1 ? "bad" : p.ends <= 3 ? "wait" : "ok") }, p.stock === 0 ? "Sold out" : p.ends == null ? "Enough for weeks" : p.ends === 0 ? "Ends today" : p.ends > 6 ? `Lasts ${p.ends} days` : `Ends ${dayName(p.ends)}`), p.stock != null && p.stock > 0 && el("small", {}, `${kg(p.stock)} left`)),
      el("b", { class: "amount" + (p.buy ? "" : " none") }, p.buy == null ? "–" : p.buy ? kg(p.buy) : "Nothing"));
    card.replaceChildren(el("div", { class: "head" }, el("div", {}, el("h2", {}, "What to buy"), el("p", { class: "fine" }, "So that nothing runs out in the next days, with 10% spare.")), choose),
      el("div", { class: "needs" }, all.length ? all.map(row) : el("p", {}, "Nothing was sold in the last weeks.")),
      ...(buy.length ? [el("div", { class: "line" }, button("Copy the list", () => copyText(buy.map(p => `${tr(p.name)}: ${tr(kg(p.buy))}`).join("\n"), "Copied. Paste it into a message to your supplier."), { kind: "main" }))] : []),
      el("p", { class: "fine" }, off == null ? "The estimate gets better with every week of sales." : off > .45 ? `Your sales change a lot from day to day: this estimate was off by ${Math.round(off * 100)}% in the last 7 days. Use it as a hint only.` : `Checked against your last 7 days: this estimate was off by ${Math.round(off * 100)}% on average.`));
  };
  draw();
  return card;
}

// ---- this week and the week before, for every product
function compare(change) {
  const list = change.filter(c => c.now || c.before).sort((a, b) => b.now - a.now).slice(0, 8), most = Math.max(1, ...list.flatMap(c => [c.now, c.before]));
  const bar = (value, kind) => { const b = el("i", { class: kind }); b.style.width = value / most * 100 + "%"; return b; };
  return el("div", { class: "card" }, el("h2", {}, "Last 7 days and the 7 before, SAR"), el("p", { class: "keys" }, el("i", { class: "now" }), "Last 7 days", el("i", {}), "7 days before"),
    el("div", { class: "versus" }, list.map(c => { const p = c.before >= 1 ? Math.round((c.now / c.before - 1) * 100) : null; return el("div", { title: `${money(c.now)} / ${money(c.before)} SAR` }, el("b", {}, c.name), el("span", { class: "bars" }, bar(c.now, "now"), bar(c.before, "")), el("span", { class: "n" }, money(c.now)), el("em", { class: p == null ? "" : p < 0 ? "down" : "up" }, p == null ? "new" : `${p < 0 ? "▼" : "▲"} ${Math.abs(p)}%`)); })));
}

// ---- customers by weekday and hour
function heat(h, beat) {
  if (!beat) return el("div");
  const open = beat.byHour.map((n, i) => n ? i : -1).filter(i => i >= 0), from = Math.min(...open), to = Math.max(...open), most = Math.max(...h.hours.flat()), step = to - from > 11 ? 3 : 2;
  const grid = el("div", { class: "heat" });
  grid.style.setProperty("--n", to - from + 1);
  for (let d = 0; d < 7; d++) {
    grid.append(el("span", {}, weekdayName(d, "short")));
    for (let i = from; i <= to; i++) { const n = h.hours[d][i], cell = el("i", { title: `${weekdayName(d)} ${clock(i)}: ${n}` }); cell.style.setProperty("--v", n / most); grid.append(cell); }
  }
  grid.append(el("span"), ...Array.from({ length: to - from + 1 }, (_, i) => el("small", {}, i % step ? "" : String(from + i))));
  return el("div", { class: "card" }, el("h2", {}, "When your customers come"), el("p", { class: "fine" }, "Darker means more sales. Plan staff and restocking around it."), grid);
}
