// Sales: what was sold, when, compared with the time before, and what needs attention.
import { LOCALE, $, $$, el, state, get, send, request, toast, download, kilos, money, when, store, picture, isOwner, confirmed, dialog, busy } from "./core.js";
import { barChart } from "./charts.js";
import { openAdvice } from "./advice.js";

const DAY = 86400, midnight = (back = 0) => { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - back); return d.getTime() / 1000; };
let days = null, sales = [], shown = 12;

$$("#salesTabs button").forEach(b => b.onclick = () => { location.hash = b.dataset.part === "advice" ? "sales/advice" : "sales"; });
export async function openSales(part) {
  const advice = part === "advice";
  $$("#salesTabs button").forEach(b => b.setAttribute("aria-pressed", (b.dataset.part === "advice") === advice));
  $("#advice").hidden = !advice; $("#report").hidden = $("#range").hidden = advice;
  if (advice) return openAdvice($("#advice"));
  days ??= Number(store.get("days", state.demo ? 30 : 7));
  $$("#range button").forEach(b => b.setAttribute("aria-pressed", Number(b.dataset.days) === days));
  const since = days ? midnight(days - 1) : 0;
  try {
    const [all, products] = await Promise.all([get(`sales?limit=10000&since=${days ? since - days * DAY : 0}`), get("products")]);
    sales = all.filter(s => s.created >= since);
    const before = days ? all.filter(s => s.created < since && s.created < Date.now() / 1000 - days * DAY) : null;        // the same hours of the period before
    showNumbers(sales, before); showChart(since); showRanking(products); showHours(); showAttention(products); showSales();
  } catch (e) { toast(e.message, true); }
}
$$("#range button").forEach(b => b.onclick = () => { days = Number(b.dataset.days); store.set("days", days); shown = 12; openSales(); });

const sum = (list, f) => list.reduce((a, s) => a + f(s), 0), revenue = list => sum(list, s => Number(s.total));
function showNumbers(list, before) {
  const measures = [["Revenue", revenue, money, "SAR"], ["Sales", l => l.length, String, ""], ["Weight", l => sum(l, s => s.weight_g) / 1000, v => v.toFixed(1), "kg"], ["Average sale", l => l.length ? revenue(l) / l.length : 0, money, "SAR"]];
  $("#kpis").replaceChildren(...measures.map(([name, f, text, unit]) => {
    const value = f(list), old = before && f(before), change = old && before.length >= 5 ? Math.round((value / old - 1) * 100) : null;
    return el("div", {}, el("span", {}, name), el("b", {}, text(value)), unit && el("small", {}, unit),
      change != null && el("em", { class: change < 0 ? "down" : "up" }, `${change < 0 ? "▼" : "▲"} ${Math.abs(change)}%`, el("i", {}, days === 1 ? " vs yesterday by now" : ` vs ${days} days before`)));
  }));
}

function showChart(since) {
  const oldest = sales.at(-1)?.created ?? Date.now() / 1000, first = new Date((since || oldest) * 1000), hourly = days === 1;
  first.setHours(0, 0, 0, 0);
  const count = hourly ? 24 : Math.min(120, Math.round((new Date().setHours(0, 0, 0, 0) - first) / 864e5) + 1);
  const rows = Array.from({ length: count }, (_, i) => {
    if (hourly) { const h = String(i).padStart(2, "0") + ":00"; return { name: h, tick: i % 3 ? "" : h, value: 0, count: 0 }; }
    const d = new Date(first); d.setDate(d.getDate() + i);
    const name = d.toLocaleDateString(LOCALE, { day: "numeric", month: "short" });
    return { name, tick: name, value: 0, count: 0, at: d.getTime() };
  });
  for (const s of sales) {
    const d = new Date(s.created * 1000), row = hourly ? rows[d.getHours()] : rows.find(r => r.at === new Date(d).setHours(0, 0, 0, 0));
    if (row) { row.value += Number(s.total); row.count++; }
  }
  $("#chartTitle").textContent = hourly ? "Revenue by hour, SAR" : "Revenue by day, SAR";
  barChart($("#revenueChart"), rows, r => `${r.name}: ${money(r.value)} SAR, ${r.count} ${r.count === 1 ? "sale" : "sales"}`, "No sales in this period.");
}

function showRanking(products) {
  const by = {};
  for (const s of sales) { const t = by[s.product_id] ??= { id: s.product_id, name: s.product_name, value: 0, grams: 0 }; t.value += Number(s.total); t.grams += s.weight_g; }
  const top = Object.values(by).sort((a, b) => b.value - a.value).slice(0, 6);
  $("#ranking").replaceChildren(...top.map(t => {
    const fill = el("i"); fill.style.width = t.value / top[0].value * 100 + "%";
    return el("div", { class: "rank" }, picture(t.id, t.name), el("span", {}, `${products.find(p => p.id === t.id)?.name || t.name}, ${(t.grams / 1000).toFixed(1)} kg`), el("b", {}, money(t.value) + " SAR"), el("span", { class: "bar" }, fill));
  }));
  if (!top.length) $("#ranking").textContent = "Nothing sold in this period.";
}

function showHours() {
  const by = Array(24).fill(0);
  sales.forEach(s => by[new Date(s.created * 1000).getHours()]++);
  const most = Math.max(1, ...by);
  $("#hours").replaceChildren(...by.map((n, h) => { const c = el("span", { title: `${h}:00, ${n} sales` }, String(h)); c.style.setProperty("--v", n / most); return c; }));
}

// Things somebody should do something about
export function attention(products, scales) {
  const kg = g => (g / 1000).toFixed(1) + " kg";
  return [
    ...products.filter(p => p.active && p.stock_g != null && p.stock_g <= (p.low_g || 0)).map(p => [p.stock_g <= 0 ? `${p.name}: sold out` : `${p.name}: only ${kg(p.stock_g)} left`, "#products"]),
    ...scales.filter(s => s.type === "scale" && !s.online && (s.last_seen || s.gateway)).map(s => [`${s.name} is not connected`, "#shop"]),
    ...scales.filter(s => s.online && s.link === false).map(s => [`${s.name}: the camera board does not answer`, "#developer/boards"]),
    ...scales.filter(s => s.online && s.cal === false).map(s => [`${s.name} is not calibrated and does not sell`, "#developer/weight"]),
  ];
}
function showAttention(products) {
  const list = attention(products, state.scales);
  $("#attention").replaceChildren(...(list.length ? [el("div", { class: "note" }, el("b", {}, "Needs attention"), el("ul", {}, list.map(([text, where]) => el("li", {}, isOwner() || where === "#products" ? el("a", { href: where }, text) : text))))] : []));
}

const SOURCES = { camera: "Camera", manual: "By hand", offline: "While offline" };
function showSales() {
  $("#salesRows").replaceChildren(...sales.slice(0, shown).map(s => el("div", { class: "sale" }, picture(s.product_id, s.product_name),
    el("span", {}, el("b", {}, s.product_name), el("small", {}, `${when(s.created)}, ${SOURCES[s.source] || s.source}`)), el("span", { class: "w" }, `${kilos(s.weight_g)} kg × ${s.price_kg}`), el("b", { class: "n" }, s.total),
    isOwner() && !s.receipt_id ? el("button", { class: "linkish", onclick: () => remove(s) }, "Remove") : el("small", { class: "done" }, s.receipt_id ? "On receipt" : ""))));
  if (!sales.length) $("#salesRows").textContent = "No sales in this period.";
  $("#moreSales").hidden = sales.length <= shown;
  $("#moreSales").textContent = `Show more (${sales.length - shown} left)`;
}
async function remove(s) {
  if (!await confirmed(`Remove ${s.product_name}, ${s.total} SAR?`, "Remove sale")) return;
  try { await send("DELETE", "sales/" + encodeURIComponent(s.id)); toast("Sale removed, stock corrected"); openSales(); } catch (e) { toast(e.message, true); }
}
$("#moreSales").onclick = () => { shown += 50; showSales(); };
$("#exportBtn").onclick = e => busy(e.target, "Preparing…", async () => download(await (await request(`sales.csv?since=${days ? midnight(days - 1) : 0}`, { raw: true })).blob(), "massvision-sales.csv"));

$("#closeDay").onclick = e => busy(e.target, "", async () => {
  const since = midnight(), [today, receipts, shop] = await Promise.all([get(`sales?limit=10000&since=${since}`), get("receipts?limit=500"), get("shop")]);
  const mine = receipts.filter(r => r.created >= since), part = how => mine.filter(r => r.payment === how), loose = today.filter(s => !s.receipt_id), by = {};
  today.forEach(s => { const t = by[s.product_name] ??= { g: 0, v: 0 }; t.g += s.weight_g; t.v += Number(s.total); });
  const pair = (a, b, c = "") => el("p", { class: "pair " + c }, el("span", {}, a), el("b", {}, b));
  dialog(close => [el("article", { class: "receipt" }, el("h2", {}, shop.name || "MassVision"), el("p", {}, "End of day, " + new Date().toLocaleDateString(LOCALE, { day: "numeric", month: "long", year: "numeric" })),
    el("table", {}, el("tbody", {}, Object.entries(by).sort((a, b) => b[1].v - a[1].v).map(([n, t]) => el("tr", {}, el("td", {}, el("b", {}, n), el("small", {}, kilos(t.g) + " kg")), el("td", { class: "n" }, money(t.v)))))),
    pair("Card", money(revenue(part("card")))), pair("Cash in the drawer", money(revenue(part("cash")))), pair("Labels without a receipt", money(revenue(loose))), pair("Total SAR", money(revenue(today)), "grand")),
  el("div", { class: "line noprint" }, el("button", { class: "btn main", onclick: () => print() }, "Print"), el("button", { class: "btn", onclick: () => close() }, "Done"))], "paper");
});
