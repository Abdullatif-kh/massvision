// The online demo: a simulated ESP32 and a simulated server, so the whole page works without hardware.
//
//   Board   does what firmware/massvision_scale and the camera board do: weighs (recorded weight curves), asks the camera, reports.
//   server  answers the same paths as backend/app, from memory.
//
// Real in here: the INT8 model (js/model.js, the same weights as on the chip), the photos and weights of the shelf, the way the weight
// settles, and the 173 sales in the statistics. Their dates are moved so that the last day is today.
import { $, $$, el, sleep, toast, useTransport } from "./core.js";
import { loadModel, modelView } from "./model.js";
import { makeScreen, ready } from "./screen.js";

const now = () => Date.now() / 1000, uid = () => Math.random().toString(16).slice(2, 14), cents = v => (Math.round(v * 100 + 1e-7) / 100).toFixed(2);
const LABELS = ["banana", "apple", "orange", "tomato", "cucumber", "other"], ROI = [320, 240, 480];
const VERSION = "2.2.0";                                                       // written by tools/version.py
let data, model;

// ================================================================ the server
const NO_CAMERA = { text: "The camera board does not answer.", hint: "Choose the item by hand. Then check that the camera board has power." };
const db = { products: [], sales: [], receipts: [], shots: [], photos: {}, logs: [], staff: [{ username: "owner", role: "owner" }, { username: "sara", role: "cashier" }],
  shop: { name: "Green Corner", vat_number: "300000000000003", note: "Demo receipt, not a real invoice" }, collect: false, seq: 0, connections: [], backup: 0, parts: { scale: "old", camera: "old", model: "ok" }, busy: [] };
const live = { session: null, grams: 0, stable: false, product: null, confidence: null, source: null, problem: null, top: [], votes: [], sale: null, cancelled: null, basketSince: 0, seen: 0, status: {}, photo: null, queue: [], results: {}, lastCommand: 0,
  config: { roi: ROI, weigh: "fast", samples: [] }, name: "Counter 1" };
const log = (src, level, msg) => { db.logs.push({ seq: ++db.seq, t: now(), src, level, msg }); if (db.logs.length > 800) db.logs.shift(); };
class Refused extends Error { constructor(status, text) { super(text); this.status = status; } }
const refuse = (status, text) => { throw new Refused(status, text); };

const product = id => db.products.find(p => p.id === id);
const stock = (id, grams) => { const p = product(id); if (p?.stock_g != null) p.stock_g += grams; };
const paid = () => live.sale?.receipt && live.sale.session === live.session;
const clear = () => Object.assign(live, { product: null, confidence: null, source: null, problem: null, votes: [], top: [] });
const online = () => now() - live.seen < 3;

function sell() {
  if (!live.session || live.cancelled === live.session || paid()) return;
  const p = product(live.product), last = live.sale, same = last && (last.session === live.session || (!last.receipt && last.product_id === p.id && now() - last.t < 10 && Math.abs(last.weight_g - live.grams) <= Math.max(10, .06 * live.grams)));
  if (same) { stock(last.product_id, last.weight_g); db.sales.splice(db.sales.indexOf(last), 1); }
  live.sale = { id: same ? last.id : "sale-" + uid(), product_id: p.id, product_name: p.name, weight_g: live.grams, price_kg: p.price_kg, total: cents(p.price_kg * live.grams / 1000), created: same ? last.created : now(), source: live.source, scale_id: "scale-01", receipt_id: null, session: live.session, t: now() };
  db.sales.unshift(live.sale);
  stock(p.id, -live.grams);
}
function display() { const s = station(); return { session: s.session, ...s.product && { id: s.product.id, name: s.product.name, price: s.product.price_kg, total: s.product.total, confidence: s.product.confidence, manual: s.product.source === "manual" } }; }

// what the scale sends
const device = {
  report(r) {
    if (!live.seen || !online()) log("scale", "info", `${live.name} is online`);
    live.seen = now(); live.status = r;
    if (r.grams < 5) { live.session = null; live.grams = 0; live.stable = false; live.photo = null; clear(); }
    else {
      if (!live.session || Math.abs(r.grams - live.grams) > Math.max(35, .08 * live.grams)) { live.session = uid(); clear(); }
      live.grams = r.grams; live.stable = r.stable;
    }
    return { session: live.session, cmd: live.queue.shift() || null, display: display() };
  },
  recognition(r) {
    if (r.session !== live.session) refuse(409, "That item is no longer on the scale");
    live.top = r.top; live.photo = r.photo;
    const p = product(r.label);
    if (!p?.active || r.conf < .7 || r.margin < .1) {
      live.votes = [];
      const shot = saveShot(r, "recognition");
      live.problem = { text: shot.reason, hint: shot.hint };
      return { accepted: false, display: display() };
    }
    if (db.collect) { const id = uid(); db.photos[id] = { kind: "collected", label: r.label, src: r.photo, weight_g: live.grams }; }
    live.votes = [...live.votes.filter(v => v === p.id).slice(-1), p.id];
    if (live.votes.length === 2 || (r.conf >= .85 && r.margin >= .5)) {
      Object.assign(live, { product: p.id, confidence: r.conf, source: "camera", problem: null });
      sell();
      log("camera", "info", `${live.name}: ${p.id} at ${Math.round(r.conf * 100)}%, ${live.grams} g`);
    }
    return { accepted: !!live.product, display: display() };
  },
  offline(list) {
    for (const s of list) { db.sales.unshift({ ...s, id: "scale-" + uid(), source: "offline", scale_id: "scale-01", receipt_id: null }); stock(s.product_id, -s.weight_g); }
    db.sales.sort((a, b) => b.created - a.created);
    log("server", "info", `${live.name}: ${list.length} sale(s) made offline were added`);
    return { done: list.length };
  },
};
function saveShot(r, kind) {
  const best = r.label, percent = Math.round(r.conf * 100);
  let reason = `Recognised ${best} at ${percent}%.`, hint = "";
  if (r.conf < .7) { reason = `Not sure what this is: best guess \u201c${best}\u201d at ${percent}% (needs 70%).`; hint = "Put one item alone on the platform in even light, or choose the item by hand."; }
  else if (r.margin < .1) { reason = `Two guesses are too close: \u201c${best}\u201d and \u201c${r.top[1].label}\u201d.`; hint = "Turn the item a little, or choose it by hand."; }
  else if (best === "other") { reason = "This does not look like one of the supported items."; hint = "Put one banana, apple, orange, tomato or cucumber alone on the platform, or choose the item by hand."; }
  else if (!product(best)?.active) { reason = `\u201c${best}\u201d was recognised but it is not for sale.`; hint = "Add it on the Products page, or choose the item by hand."; }
  if (r.mean < 40) { reason = `The picture is too dark (brightness ${r.mean}/255). ` + reason; hint = "Add light over the platform."; }
  const shot = { id: uid(), created: now(), kind, label: best, confidence: r.conf, margin: r.margin, top: r.top, mean: r.mean, std: r.std, sharp: r.sharp, cam_ms: 98, infer_ms: 292, reason, hint, photo: true };
  db.photos[shot.id] = { kind: "shot", label: best, src: r.photo, weight_g: live.grams };
  db.shots.unshift(shot); db.shots.splice(80);
  log("camera", hint ? "warn" : "info", `${live.name}: ${reason}`);
  return shot;
}

function station() {
  const on = online(), p = on && live.product && product(live.product);
  return { scale: "scale-01", name: live.name, online: on, session: on ? live.session : null, weight_g: on ? live.grams : 0, stable: on && live.stable, calibrated: true, top: live.top, problem: on ? live.problem || (board.camera ? null : NO_CAMERA) : null, photo: on ? live.photo : null, roi: ROI,
    sale: live.sale && live.session && live.sale.session === live.session && !live.sale.receipt ? live.sale.id : null,
    product: p ? { id: p.id, code: p.code, name: p.name, price_kg: p.price_kg, was_kg: p.was_kg, total: cents(p.price_kg * live.grams / 1000), confidence: live.confidence, source: live.source } : null, screen: board.screen() };
}
const basket = () => { const items = db.sales.filter(s => s.scale_id === "scale-01" && !s.receipt_id && s.created > live.basketSince && ["camera", "manual"].includes(s.source)).reverse(); return { items, total: cents(items.reduce((a, i) => a + Number(i.total), 0)) }; };
const teachable = () => [...LABELS.slice(0, -1), ...db.products.filter(p => p.active && !LABELS.includes(p.id)).map(p => p.id), "other"];
const photoCounts = () => { const all = Object.values(db.photos), taught = all.filter(p => p.kind === "taught"), steps = {}; for (const p of taught) if (p.situation) (steps[p.label] ??= {})[p.situation] = (steps[p.label][p.situation] || 0) + 1; return { labels: Object.fromEntries(teachable().map(l => [l, taught.filter(p => p.label === l).length])), steps, known: LABELS, collect: db.collect, collected: all.filter(p => p.kind === "collected").length }; };
const priceOf = text => { const v = Number(text); if (!/^\d+(\.\d{1,2})?$/.test(String(text)) || v <= 0 || v > 1e5) refuse(422, "A price is a positive number with at most 2 decimals"); return v.toFixed(2); };
const receiptOf = r => ({ ...r, items: db.sales.filter(s => s.receipt_id === r.id).reverse(), shop: db.shop, vat: db.shop.vat_number ? cents(r.total * 15 / 115) : null });

const routes = {
  "GET me": () => ({ username: "owner", role: "owner", gateway: false }),
  "GET scales": () => [{ id: "scale-01", type: "scale", name: live.name, online: online(), last_seen: live.seen || null, link: board.camera, cal: true }],
  "PATCH scales/*": (_, b) => { if (b.name) live.name = b.name; for (const k of ["roi", "weigh"]) if (b[k]) live.config[k] = b[k]; return { ok: true }; },
  "GET scales/*/station": station,
  "GET scales/*/hardware": () => ({ ...live.status, online: online(), last_seen: live.seen, config: live.config, sec: true, cam: online() && board.camera ? { temp: board.temp(17), up: board.up(), heap: 118, psram: 5210, cpu: 240 } : null }),
  "POST scales/*/item": (_, b) => { if (!live.stable || live.session !== b.session) refuse(409, "Wait until the weight is steady"); if (paid()) refuse(409, "This item is already paid"); clear(); Object.assign(live, { product: b.product_id, source: "manual", cancelled: null }); sell(); return station(); },
  "DELETE scales/*/item": () => { if (!live.sale || paid()) refuse(409, "Nothing on the scale has been sold"); stock(live.sale.product_id, live.sale.weight_g); db.sales.splice(db.sales.indexOf(live.sale), 1); Object.assign(live, { cancelled: live.session, sale: null }); clear(); return { ok: true }; },
  "GET scales/*/basket": basket,
  "DELETE scales/*/basket": () => { live.basketSince = now(); return { ok: true }; },
  "POST scales/*/basket/pay": (_, b) => {
    const { items, total } = basket(); if (!items.length) refuse(409, "The basket is empty");
    const r = { id: uid(), number: 1001 + db.receipts.length, created: now(), payment: b.payment, total, scale_id: "scale-01", seller: "owner" };
    items.forEach(i => { i.receipt_id = r.id; }); if (live.sale) live.sale.receipt = true;
    db.receipts.unshift(r); live.basketSince = now(); return receiptOf(r);
  },
  "GET receipts": () => db.receipts,
  "GET receipts/*": ([id]) => receiptOf(db.receipts.find(r => r.id === id)),
  "GET products": () => [...db.products].sort((a, b) => a.name.localeCompare(b.name)),
  "POST products": (_, b) => { const id = b.name.toLowerCase().trim().replace(/\s+/g, "-"); if (product(id)) refuse(409, "That product already exists"); db.products.push({ id, name: b.name, code: b.code || "", price_kg: priceOf(b.price_kg), was_kg: null, active: 1, stock_g: null, low_g: 0, version: 1 }); return { id }; },
  "PATCH products/*": ([id], b) => {
    if (b.code && db.products.some(p => p.code === b.code && p.id !== id)) refuse(409, `${db.products.find(p => p.code === b.code).name} already has the code ${b.code}`);
    const p = product(id), normal = p.was_kg || p.price_kg;
    if (b.price_kg != null) Object.assign(p, { price_kg: priceOf(b.price_kg), was_kg: null });
    if (b.offer_kg === "" && p.was_kg) Object.assign(p, { price_kg: p.was_kg, was_kg: null });
    else if (b.offer_kg) { const offer = priceOf(b.offer_kg); if (Number(offer) >= Number(normal)) refuse(422, `An offer must be lower than the normal price, ${normal}`); Object.assign(p, { price_kg: offer, was_kg: normal }); }
    if (b.code != null) p.code = b.code; if (b.name) p.name = b.name; if (b.active != null) p.active = Number(b.active); if (b.stock_g != null) p.stock_g = b.stock_g < 0 ? null : b.stock_g; if (b.low_g != null) p.low_g = b.low_g;
    p.version++; return { ...p };
  },
  "GET sales": (_, __, q) => db.sales.filter(s => s.created >= Number(q.get("since") || 0)).slice(0, Number(q.get("limit") || 1000)),
  "DELETE sales/*": ([id]) => { const i = db.sales.findIndex(s => s.id === id), s = db.sales[i]; stock(s.product_id, s.weight_g); db.sales.splice(i, 1); if (live.sale === s) { Object.assign(live, { cancelled: live.session, sale: null }); clear(); } return { ok: true }; },
  "GET sales.csv": () => new Response("time_utc,item,weight_g,price_kg,total_sar,source\n" + db.sales.map(s => [new Date(s.created * 1000).toISOString().slice(0, 19).replace("T", " "), s.product_name, s.weight_g, s.price_kg, s.total, s.source].join()).join("\n")),
  "GET shop": () => db.shop, "PUT shop": (_, b) => { Object.assign(db.shop, b); return { ok: true }; },
  "GET staff": () => db.staff, "POST staff": (_, b) => { db.staff.push({ username: b.username, role: b.role }); return { ok: true }; }, "DELETE staff/*": ([name]) => { db.staff = db.staff.filter(u => u.username !== name); return { ok: true }; },
  "POST logout": () => { toast("There is no account in the online demo", true); throw new Refused(409, "No account"); }, "GET setup": () => ({ needed: false, code: false }),
  "POST scales/*/commands": (_, b) => { if (!online()) refuse(409, "The scale is offline. Turn on the simulated ESP32 on the Station page."); const id = ++live.lastCommand; live.results[id] = { id, op: b.op, done: false }; live.queue.push({ id, ...b }); return live.results[id]; },
  "GET scales/*/commands/*": ([, id]) => live.results[id],
  "GET scales/*/shots": (_, __, q) => db.shots.slice(0, Number(q.get("limit") || 12)), "DELETE scales/*/shots": () => { db.shots = []; return { ok: true }; },
  "GET scales/*/telemetry": () => data.telemetry.slice(-60).map(([, scale, camera], i, all) => ({ ts: now() - (all.length - i) * 60, bot_temp: scale, cam_temp: camera })),
  "GET photos": photoCounts, "PUT photos/collect": (_, b) => { db.collect = b.on; return photoCounts(); },
  "POST photos": (_, b) => { const id = "t" + b.shot, s = db.shots.find(s => s.id === b.shot) || {}; db.photos[id] = { ...db.photos[b.shot], kind: "taught", label: b.label, situation: b.situation }; return { id, seen: { mean: s.mean, std: s.std, sharp: s.sharp }, ...photoCounts() }; },
  "DELETE photos/*": ([id]) => { delete db.photos[id]; return photoCounts(); },
  "GET sales/summary": (_, __, q) => {
    // the real sales cover one week, too short for advice: an invented shop, and the page says so
    const today = new Date().getDay(), hourNow = new Date().getHours(), lines = [], open = [[9, 4], [10, 6], [11, 6], [12, 4], [16, 7], [17, 10], [18, 12], [19, 12], [20, 9], [21, 5]], all = open.reduce((a, o) => a + o[1], 0);
    let seed = 7; const chance = () => (seed = seed * 16807 % 2147483647) / 2147483647;
    for (let ago = 35; ago >= 0; ago--) for (const [id, kg, trend] of [["banana", 8.5, 0], ["apple", 3.1, 0], ["orange", 5.5, -.35], ["tomato", 7, .3], ["cucumber", 4.6, 0]]) for (const [hour, share] of open) {
      if (!ago && hour >= hourNow) continue;
      const grams = kg * 1000 * share / all * [1, .9, .9, 1, 1.3, 1.7, 1.15][((today - ago) % 7 + 7) % 7] * (ago <= 7 ? 1 + trend : 1) * (.75 + .5 * chance());
      lines.push([ago, hour, id, Math.round(grams), grams / 1000 * Number(product(id).price_kg), Math.max(1, Math.round(grams / 420))]);
    }
    return { lines, first: now() - 35 * 86400, sample: true };
  },
  "POST products/import": (_, b) => {
    const out = b.products.map(r => {
      const p = db.products.find(x => (r.code && x.code === r.code) || x.id === r.id || (r.name && x.name.toLowerCase() === r.name.toLowerCase())), base = { code: r.code || null, name: r.name || p?.name || "", id: p?.id || null };
      if (r.price_per_kg != null && !(Number(r.price_per_kg) > 0)) return { ...base, result: "refused", problem: "A price is a positive number with at most 2 decimals" };
      if (!p) { if (!r.name || r.price_per_kg == null) return { ...base, result: "refused", problem: "A new product needs a name and a price" }; if (!b.dry) db.products.push({ id: r.name.toLowerCase().replace(/\s+/g, "-"), name: r.name, code: r.code, price_kg: cents(r.price_per_kg), was_kg: null, active: 1, stock_g: r.stock_kg != null ? r.stock_kg * 1000 : null, low_g: 0, version: 1 }); return { ...base, result: "added", new_price: r.price_per_kg }; }
      const old = p.was_kg || p.price_kg, price = r.price_per_kg != null && Number(r.price_per_kg) !== Number(old), more = (r.code && r.code !== p.code) || (r.name && r.name !== p.name) || (r.stock_kg != null && r.stock_kg * 1000 !== p.stock_g);
      if (!b.dry) { if (price) Object.assign(p, { price_kg: cents(r.price_per_kg), was_kg: null }); if (r.code) p.code = r.code; if (r.name) p.name = r.name; if (r.stock_kg != null) p.stock_g = r.stock_kg * 1000; }
      return { ...base, name: p.name, result: price || more ? "changed" : "same", old_price: price ? old : null, new_price: price ? cents(r.price_per_kg) : null };
    });
    return { products: out };
  },
  "GET connections": () => db.connections, "POST connections": (_, b) => { const c = { id: uid(), name: b.name, hook_url: "", created: now(), last_used: null, last_sent: null, last_error: null, prices: true, waiting: 0 }; db.connections.push(c); return { ...c, key: "mv_demo_" + uid() + uid() }; },
  "PATCH connections/*": ([id], b) => Object.assign(db.connections.find(c => c.id === id), b), "DELETE connections/*": ([id]) => { db.connections = db.connections.filter(c => c.id !== id); return { ok: true }; },
  "POST connections/*/key": ([id]) => ({ ...db.connections.find(c => c.id === id), key: "mv_demo_" + uid() + uid() }), "GET connections/*/secret": () => ({ secret: "whsec_demo" + uid() }),
  "POST connections/*/test": () => ({ ok: false, problem: "The online demo sends nothing out. On your own server this button sends a test sale.", ms: 0 }),
  "GET backups": () => ({ last: db.backup || null, copies: [0, 1, 2].map(d => ({ name: `daily-${d}.zip`, size: 41200 - d * 900, created: new Date().setHours(3, 0, 0, 0) / 1000 - d * 86400 })) }),
  "GET backup": () => refuse(409, "The backup is made by your own server. The online demo keeps nothing."), "GET backups/*": () => refuse(409, "The backup is made by your own server. The online demo keeps nothing."), "POST restore": () => refuse(409, "The backup is made by your own server. The online demo keeps nothing."),
  "GET model": () => ({ labels: LABELS, own: false, missing: [] }), "POST model": () => refuse(409, "Loading a model needs your own server and scale."),
  "GET updates": () => ({ version: VERSION, model: { labels: LABELS, own: false }, scales: [{ id: "scale-01", name: live.name, online: online(), parts: db.parts, installed: { scale: db.parts.scale === "ok" ? VERSION : null, camera: db.parts.camera === "ok" ? VERSION : null }, busy: db.busy, problem: null }] }),
  "POST scales/*/update": () => {
    if (live.session) refuse(409, "Take the item off the scale first");
    db.busy = Object.keys(db.parts).filter(k => db.parts[k] === "old");
    (async () => { while (db.busy.length) { await sleep(5000); db.parts = { ...db.parts, [db.busy[0]]: "ok" }; db.busy = db.busy.slice(1); } })();
    return { updating: db.busy };
  },
  "GET photos.zip": () => refuse(409, "The ZIP is made by the real server. The full training photos are on GitHub, in dataset/"),
  "GET photos/*": ([id]) => fetch(db.photos[id.replace(".jpg", "")].src),
  "GET logs": (_, __, q) => { const floor = { debug: 0, info: 1, warn: 2, error: 3 }; return { entries: db.logs.filter(l => l.seq > Number(q.get("since")) && floor[l.level] >= floor[q.get("level") || "info"] && (!q.get("src") || l.src === q.get("src"))), latest: db.seq }; },
  "DELETE logs": () => { db.logs = []; return { ok: true }; },
};
const table = Object.entries(routes).map(([key, handler]) => { const [method, path] = key.split(" "); return { method, handler, match: new RegExp("^" + path.replace(/\./g, "\\.").replace(/\*/g, "([^/]+)") + "$") }; });
async function answer(path, { method = "GET", body } = {}) {
  const url = new URL(path.replace(/^api\//, "http://demo/")), name = url.pathname.slice(1);
  for (const r of table) {
    const m = r.method === method && name.match(r.match);
    if (!m) continue;
    try { const out = await r.handler(m.slice(1).map(decodeURIComponent), body && JSON.parse(body), url.searchParams); return out instanceof Response ? out : new Response(JSON.stringify(out)); }
    catch (e) { return new Response(JSON.stringify({ detail: e.message }), { status: e.status || 500 }); }
  }
  return new Response(JSON.stringify({ detail: "Not part of the online demo" }), { status: 404 });
}

// ================================================================ the scale: two boards
const board = {
  power: false, wifi: true, camera: true, item: null, placed: 0, weight: 0, locked: null, tries: 0, looking: false, answer: null, local: null, outbox: [], started: 0, unsure: "", demoStep: -1, demoAt: 0, wire: [],
  up() { return Math.round((Date.now() - this.started) / 1000); },
  temp(more) { return Math.round((38 + more + 12 * (1 - Math.exp(-this.up() / 300))) * 10) / 10; },
  booting() { return Date.now() - this.started < 2200; },
  server() { return this.power && this.wifi && !this.booting(); },

  switchOn() {
    if (this.power) return;
    Object.assign(this, { power: true, started: Date.now(), locked: null, weight: 0, answer: null, local: null, tries: 0 });
    if (this.item) this.placed = Date.now() + 2200;
    drawBoard();
  },
  switchOff() { this.power = false; this.answer = this.local = null; live.seen = 0; drawBoard(); },
  put(item) {
    this.switchOn();
    Object.assign(this, { item, placed: Math.max(Date.now(), this.started + 2200), trace: null, locked: null, tries: 0, answer: null, local: null, unsure: "" });
    if (item) { const list = data.traces[live.config.weigh === "fast" ? "fast" : Object.keys(data.traces).find(k => k !== "fast")]; this.trace = list[Math.floor(Math.random() * list.length)]; }
    live.photo = null;
  },

  // The weight as recorded on the real scale: how it swings in, then the noise around the final value
  read() {
    const age = Date.now() - this.placed;
    if (!this.item || age < 0) { this.weight = 0; this.locked = null; return; }
    const points = this.trace.points, next = points.findIndex(p => p[0] > age), ratio = next < 0 ? 1 + (Math.random() - .5) * .003 : next ? points[next - 1][1] : 1;
    this.weight = this.item.grams * ratio * Math.min(1, .25 + age / 260);
    if (this.locked == null && age >= this.trace.lock) this.locked = this.item.grams;
  },
  grams() { return Math.round(this.locked ?? this.weight); },

  async send(path, call, bytes) {                                       // one request over the simulated internet
    const started = performance.now();
    await sleep(35 + Math.random() * 60);
    if (!this.server()) throw Error("no connection");
    const out = call();
    this.wire.unshift({ path, bytes, ms: Math.round(performance.now() - started) }); this.wire.splice(4);
    return out;
  },

  async look(test) {                                                    // photo, crop and model: what the camera board does
    this.looking = true; this.tries++;
    const started = Date.now(), item = test && !this.item ? null : this.item, photo = item?.url || "demo/" + (item?.photo || "photos/empty.jpg"), session = this.answer?.session;
    const frame = await pixels(photo), shift = this.tries > 1 ? 6 : 0;                                             // the second photo is never quite the same
    const result = model.classify(modelView(frame.data, frame.width, frame.height, [ROI[0] - shift, ROI[1], ROI[2] - 2 * shift]));
    await sleep(Math.max(0, 390 - (Date.now() - started)));
    this.looking = false;
    return { ...result, photo, session, still: item === this.item };
  },

  async think() {                                                       // the main loop of the firmware, ten times a second
    if (!this.power || this.booting()) return;
    this.read();
    const stable = this.locked != null, present = this.weight >= 5;
    const changed = Math.abs(this.grams() - (this.sent ?? -1)) >= 2 || stable !== this.sentStable, due = Date.now() - (this.sentAt || 0) > (changed ? 400 : 900);
    if (this.server() && due && !this.sending) {
      this.sending = true; this.sentAt = Date.now(); this.sent = this.grams(); this.sentStable = stable;
      const r = { grams: present ? this.grams() : 0, stable: stable && present, cal: true, link: this.camera, ch: 6, rssi: -58 - Math.round(Math.random() * 6), bot_temp: this.temp(8), raw: 184200 + Math.round(this.weight * 215.4), delta: Math.round(this.weight * 215.4 + (Math.random() - .5) * 90), range8: Math.round(40 + Math.random() * 90), thr: 1100, factor: 215.4, up: this.up(), heap: 142, fw: "simulated", ip: "192.168.1.24", ssid: "Shop Wi-Fi", state: !present ? "EMPTY" : stable ? "IDENTIFYING" : "SETTLING", tries: this.tries };
      try {
        if (this.outbox.length && !present) { const list = this.outbox.splice(0); await this.send("offline", () => device.offline(list), 90 * list.length); toast(`${list.length === 1 ? "A sale" : list.length + " sales"} made offline arrived at the server`); }
        const out = await this.send("report", () => device.report(r), 610);
        this.answer = out.display; if (out.cmd) this.run(out.cmd);
      } catch { /* sells on its own until the connection is back */ }
      this.sending = false;
    }
    if (!present) { this.tries = 0; this.unsure = ""; this.local = null; return; }
    const done = this.answer?.id || this.local || this.looking || this.deciding || !this.camera || this.tries >= 2 || !stable;
    if (done || (this.server() && !this.answer?.session)) return;
    this.deciding = true;
    try { await this.decide(); } finally { this.deciding = false; }
  },

  async decide() {
    const seen = await this.look();
    if (!seen.still) return;
    if (this.server()) {
      seen.session = this.answer?.session;
      try {
        const out = await this.send("recognition", () => device.recognition(seen), 380);
        if (out.accepted) this.answer = out.display;
      } catch { return; }
      this.unsure = seen.label === "other" ? "Unknown item" : seen.conf < .7 ? `Low match ${Math.round(seen.conf * 100)}%` : "Unclear";
    } else {
      const p = product(seen.label);
      if (p?.active && seen.conf >= .7 && seen.margin >= .1) {
        this.local = { id: p.id, name: p.name, price: p.price_kg, total: cents(p.price_kg * this.grams() / 1000), confidence: seen.conf, offline: true };
        this.outbox.push({ product_id: p.id, product_name: p.name, weight_g: this.grams(), price_kg: p.price_kg, total: this.local.total, created: now() });
        drawBoard();
      } else this.unsure = "Unknown item";
    }
  },

  async run({ id, op, arg }) {                                          // commands from the Developer page
    const answers = { health: () => this.camera ? { ok: true, temp: this.temp(17), heap: 118 } : { ok: false }, inet: () => ({ ok: true, ms: 41 }), sd: () => ({ verify: true, type: "SDHC/SDXC", cardMB: 30436, writeKBs: 212, readKBs: 390 }), cal: () => ({ factor: 215.4 }), noise: () => ({ p2p: 120, thr: 1100 }), scan: () => ({ nets: [{ s: "Shop Wi-Fi", r: -58, e: true }, { s: "Guest", r: -71, e: false }] }) };
    let ok = true, result = {}, error = null;
    if (op === "snap") {
      if (!this.camera) { ok = false; error = "The camera board is not reachable (wireless link down). Check it has power."; }
      else { const tries = this.tries, seen = await this.look(true); this.tries = tries; result = { diag_id: saveShot(seen, "test").id }; }
    } else { await sleep(op === "noise" ? 4000 : 500); result = answers[op]?.() || {}; if (op === "cal" && !this.item) { ok = false; error = "No weight detected: press Tare with the platform empty, then place the known weight"; } }
    if (op === "tft" && arg === "demo") { this.demoStep = 0; this.demoAt = Date.now(); }
    if (op === "reboot") { this.switchOff(); setTimeout(() => this.switchOn(), 500); }
    Object.assign(live.results[id], { done: true, ok, data: result, error });
    log("scale", ok ? "info" : "warn", `${live.name}: ${op} ${ok ? "done" : "failed: " + error}`);
  },

  screen() {
    const base = { wifi: this.wifi, server: this.server(), camera: this.camera, grams: this.grams(), tries: this.tries };
    if (!this.power) return { ...base, mode: "off" };
    if (this.booting()) return { ...base, mode: "splash" };
    if (this.demoStep >= 0) {
      const i = Math.floor((Date.now() - this.demoAt) / 1800);
      if (i < DEMO_SCREENS.length) return { ...base, wifi: true, server: true, camera: true, ...DEMO_SCREENS[i] };
      this.demoStep = -1;
    }
    const sold = this.answer?.id ? this.answer : this.local;
    if (this.weight < 5) return { ...base, grams: 0, tries: 0, mode: "place" };
    if (sold) return { ...base, ...sold, tries: 0, mode: "result" };
    if (this.locked == null) return { ...base, mode: "weighing" };
    return this.tries >= 2 && !this.looking ? { ...base, mode: "unsure", reason: this.unsure } : { ...base, mode: "checking" };
  },
};
export const DEMO_SCREENS = [{ mode: "splash" }, { mode: "place" }, { mode: "weighing", grams: 142 }, { mode: "checking", grams: 142, tries: 2 }, { mode: "result", id: "banana", name: "Banana", grams: 348, price: "7.00", total: "2.44", confidence: .98 }, { mode: "result", id: "tomato", name: "Tomato", grams: 310, price: "6.00", total: "1.86", confidence: .79 },
  { mode: "result", id: "cucumber", name: "Cucumber", grams: 118, price: "5.00", total: "0.59", manual: true }, { mode: "unsure", reason: "Low match 41%" }, { mode: "calibrate" }, { mode: "teach" }];

const cache = {};
function pixels(src) {
  return cache[src] ??= (async () => {
    const image = new Image(); image.src = src; await image.decode();
    const c = Object.assign(document.createElement("canvas"), { width: 640, height: 480 }), pen = c.getContext("2d", { willReadFrequently: true });
    const k = Math.max(640 / image.width, 480 / image.height), w = image.width * k, h = image.height * k;
    pen.drawImage(image, (640 - w) / 2, (480 - h) / 2, w, h);
    return pen.getImageData(0, 0, 640, 480);
  })();
}
// A visitor's own photo is turned upside down first, because the camera on the scale hangs that way.
async function ownPhoto(file) {
  const bitmap = await createImageBitmap(file), c = Object.assign(document.createElement("canvas"), { width: 640, height: 480 }), pen = c.getContext("2d");
  const k = Math.max(640 / bitmap.width, 480 / bitmap.height);
  pen.translate(640, 480); pen.rotate(Math.PI);
  pen.drawImage(bitmap, (640 - bitmap.width * k) / 2, (480 - bitmap.height * k) / 2, bitmap.width * k, bitmap.height * k);
  return c.toDataURL("image/jpeg", .9);
}

// ================================================================ what the visitor sees of it
let paint = null, bits = {};
const LINES = { report: ["POST /api/device/scale", "weight and state"], recognition: ["POST /api/device/scale/recognition", "name and certainty"], offline: ["POST /api/device/scale/offline", "sales made offline"] };
function buildBoard() {
  const canvas = el("canvas", { class: "tft", "aria-label": "Screen of the scale" });
  paint = makeScreen(canvas);
  const toggle = (key, name, text) => { const b = el("button", { class: "switch", role: "switch", onclick: () => { board[key] = !board[key]; drawBoard(); } }, el("i"), el("span", {}, el("b", {}, name), el("small", {}, text))); bits[key] = b; return b; };
  bits.power = el("button", { class: "btn main big", onclick: () => board.power ? board.switchOff() : board.switchOn() });
  bits.wire = el("ol", { class: "wire" }); bits.note = el("p", { class: "fine" });
  $("#board").replaceChildren(el("figure", {}, canvas), el("div", { class: "stack" }, el("div", {}, el("h2", {}, "Simulated ESP32"), el("p", { class: "fine" }, "This is the screen on the scale. Switch things off and see what it does.")), bits.power, toggle("wifi", "Internet", "Off: it sells on its own"), toggle("camera", "Camera board", "Off: choose the item by hand"), bits.note),
    el("div", { class: "stack" }, el("div", {}, el("h2", {}, "What it sends to the server"), el("p", { class: "fine" }, "Weighing and recognising happen on the scale. Only small messages leave it.")), bits.wire));
  $("#board").hidden = false;
}
function drawBoard() {
  if (!paint) return;
  paint(board.screen());
  bits.power.textContent = board.power ? "Turn off" : "Turn on the ESP32";
  bits.wifi.setAttribute("aria-checked", board.wifi); bits.camera.setAttribute("aria-checked", board.camera);
  bits.note.textContent = board.outbox.length ? `${board.outbox.length} ${board.outbox.length === 1 ? "sale is" : "sales are"} kept on the scale until the internet is back and the scale is empty.` : "";
  const key = JSON.stringify(board.wire);
  if (bits.wire.dataset.key !== key) { bits.wire.dataset.key = key; bits.wire.replaceChildren(...(board.wire.length ? board.wire.map(w => el("li", {}, el("code", {}, LINES[w.path][0]), el("span", {}, `${LINES[w.path][1]}, about ${w.bytes} bytes, answered in ${w.ms}\u00a0ms`))) : [el("li", {}, el("span", {}, "Nothing yet."))])); }
}

function buildShelf(items) {
  const press = button => $$(".item").forEach(b => b.setAttribute("aria-pressed", b === button));
  const icon = path => { const s = el("span"); s.innerHTML = `<svg viewBox="0 0 24 24">${path}</svg>`; return s; };
  const lift = () => { if ($("#scale").getBoundingClientRect().top < 0) $("#scale").scrollIntoView({ behavior: "smooth", block: "start" }); };
  const file = el("input", { type: "file", accept: "image/*", hidden: true });
  const own = el("button", { class: "item", onclick: () => file.click() }, icon('<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>'), "Your photo");
  file.onchange = async () => {
    if (!file.files[0]) return;
    try { board.put({ id: "own", name: "Your photo", grams: 250, url: await ownPhoto(file.files[0]) }); press(own); lift(); } catch { toast("That file could not be read as a photo", true); }
    file.value = "";
  };
  $("#shelfItems").replaceChildren(...items.map(item => { const b = el("button", { class: "item", onclick: () => { board.put(item); press(b); lift(); } }, el("span", {}, el("img", { src: "demo/" + item.photo, alt: "" })), item.name); return b; }),
    own, el("button", { class: "item", onclick: () => { board.put(null); press(null); } }, icon('<path d="M6 6l12 12M18 6L6 18"/>'), "Empty the scale"), file);
  $("#shelf").hidden = false;
}

export async function startDemo() {
  [data, model] = await Promise.all([fetch("demo/data.json").then(r => r.json()), loadModel(), ready]);
  const extra = { banana: [24000, 5000], apple: [3200, 4000], orange: [18500, 5000], tomato: [21000, 5000], cucumber: [15500, 4000] };
  db.products = data.products.map(p => ({ was_kg: null, ...p, stock_g: extra[p.id][0], low_g: extra[p.id][1] }));
  const last = Math.max(...data.sales.map(s => s[4])), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(last * 1000).setHours(0, 0, 0, 0)) / 864e5);
  db.sales = data.sales.map(([id, weight_g, price_kg, total, created, source], i) => ({ id: "real-" + i, product_id: id, product_name: product(id)?.name || id, weight_g, price_kg, total, created: created + days * 86400, source: source.startsWith("scale") ? "offline" : source, scale_id: "scale-01", receipt_id: null }))
    .map(s => s.created > now() ? { ...s, created: s.created - 86400 } : s).sort((a, b) => b.created - a.created);
  live.basketSince = now();
  log("server", "info", "MassVision started (simulated)");
  useTransport(answer);
  addEventListener("power-on", () => board.switchOn());
  buildBoard(); buildShelf(data.items); drawBoard();
  setInterval(() => { if (!document.hidden) { board.think().catch(e => { board.looking = board.sending = board.deciding = false; console.error(e); }); drawBoard(); } }, 100);
}
