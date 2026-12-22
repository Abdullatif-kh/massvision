// Shared helpers: page elements, remembered values, requests to the server, messages and dialogs.

import { LOCALE } from "./i18n.js";
export { tr, LANG, LOCALE, switchLanguage } from "./i18n.js";

export const $ = s => document.querySelector(s);
export const $$ = s => [...document.querySelectorAll(s)];
export const sleep = ms => new Promise(r => setTimeout(r, ms));
export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// el("div", { class: "row", onclick: fn }, child, "text")
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k in node && k !== "list") node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.flat().filter(c => c != null && c !== false));
  return node;
}

// Sets a text only when it has changed, so that screen readers and the translation have nothing to do otherwise
export const setText = (node, text) => { if (node.shows !== text) { node.shows = text; node.textContent = text; } };

export const store = {
  get(key, fallback = null) { try { return localStorage.getItem("mv." + key) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem("mv." + key, value); } catch { /* private window: nothing is remembered */ } },
  del(key) { try { localStorage.removeItem("mv." + key); } catch { /* same */ } },
};

// Everything the pages share. `scale` is the id of the chosen scale, `scales` the last answer of /api/scales.
export const state = { demo: false, token: "", user: null, page: "station", scale: "", scales: [] };
export const isOwner = () => state.user?.role === "owner";

let toastTimer = 0;
export function toast(text, bad = false) {
  const box = $("#toast");
  box.textContent = text;
  box.className = "toast show" + (bad ? " bad" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("show"), 4500);
}

// ---- requests. The online demo replaces `transport` with a simulated server that answers the same way (js/demo.js).
let transport = (path, options) => fetch(path, options), whenSignedOut = () => {};
export const useTransport = fn => { transport = fn; };
export const onSignedOut = fn => { whenSignedOut = fn; };

export async function request(path, { raw = false, type = "application/json", ...options } = {}) {
  const headers = { "Content-Type": type, ...(state.token && { Authorization: "Bearer " + state.token }) };
  let reply;
  try { reply = await transport("api/" + path, { ...options, headers }); }
  catch { throw Error("Cannot reach the MassVision server"); }
  if (reply.ok) return raw ? reply : reply.json();
  let detail;
  try { detail = (await reply.json()).detail; } catch { detail = reply.statusText; }
  if (reply.status === 401 && state.token) whenSignedOut();
  if (Array.isArray(detail)) detail = detail.map(d => `${d.loc?.at(-1)}: ${d.msg}`).join(". ");                // validation errors
  throw Object.assign(Error(detail || "HTTP " + reply.status), { status: reply.status });
}
export const get = path => request(path);
export const send = (method, path, body) => request(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
export const ofScale = path => `scales/${encodeURIComponent(state.scale)}/${path}`;

// Runs a command on the scale and waits for its answer. It travels in the answer to the scale's next report.
export async function command(op, arg = "") {
  let reply = await send("POST", ofScale("commands"), { op, arg: String(arg) });
  const limit = Date.now() + 60000, id = reply.id, where = ofScale("commands/" + id);
  while (!reply.done && Date.now() < limit) { await sleep(500); reply = await get(where); }
  if (!reply.done) throw Error("The scale did not answer in time");
  if (!reply.ok) throw Error(reply.error || "The scale reported an error");
  return reply.data || {};
}

export async function copyText(text, said = "Copied") {
  try { await navigator.clipboard.writeText(text); }
  catch {                                                       // plain http inside the shop: the browser offers only the old way
    const box = el("textarea", { value: text, readOnly: true, class: "sr" });
    ($("#dialog").open ? $("#dialog") : document.body).append(box);
    box.select();
    document.execCommand("copy");
    box.remove();
  }
  toast(said);
}
// Lets the person choose a file. Resolves with nothing when they change their mind.
export const chooseFile = accept => new Promise(done => { const input = el("input", { type: "file", accept }); input.onchange = () => done(input.files[0]); input.oncancel = () => done(); input.click(); });

// Disables a button while `work` runs and shows any error as a message.
export async function busy(button, label, work) {
  const before = [...button.childNodes];
  button.disabled = true;
  if (label) button.textContent = label;
  try { return await work(); }
  catch (e) { toast(e.message, true); }
  finally { button.disabled = false; button.replaceChildren(...before); }
}
export const button = (label, work, { kind = "", wait = "" } = {}) => {
  const b = el("button", { class: "btn " + kind, type: "button" }, label);
  b.onclick = () => busy(b, wait, () => work(b));
  return b;
};

// ---- one dialog for the whole page. `build(close)` returns what goes inside.
export function dialog(build, className = "") {
  const box = $("#dialog"), close = () => box.close();
  box.className = className;
  box.replaceChildren(...[build(close)].flat());
  box.onclick = e => { if (e.target === box) close(); };
  if (!box.open) box.showModal();
  return close;
}
export const confirmed = (question, yes) => new Promise(done => {
  const close = dialog(() => [el("h2", {}, question), el("div", { class: "line" }, el("button", { class: "btn main", onclick: () => { done(true); close(); } }, yes), el("button", { class: "btn", onclick: () => close() }, "Keep it"))]);
  $("#dialog").onclose = () => done(false);
});

export function download(blob, name) {
  const url = URL.createObjectURL(blob);
  el("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export const kilos = grams => (grams / 1000).toFixed(3);
export const money = n => Number(n).toLocaleString("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const when = (t, options = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) => new Date(t * 1000).toLocaleString(LOCALE, { hourCycle: "h23", ...options });
export const ago = t => { const s = Date.now() / 1000 - t; return !t ? "never" : s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : s < 86400 ? Math.round(s / 3600) + " h ago" : when(t); };

// ---- products and their pictures, used by several pages
export const PICTURES = ["banana", "apple", "orange", "tomato", "cucumber", "potato"];
export const picture = (id, name) => PICTURES.includes(id)
  ? el("img", { src: `assets/fruit/${id}.png`, alt: "" })
  : el("span", { class: "letter", "aria-hidden": "true" }, (name || id || "?").charAt(0).toUpperCase());

// ---- errors in the page are written to the server's log, so a problem at the counter can be traced later
const reported = {};
function reportError(text) {
  if (state.demo || !state.token || Date.now() - (reported[text] || 0) < 30000) return;
  reported[text] = Date.now();
  send("POST", "client-log", { msg: text.slice(0, 480) }).catch(() => {});
}
addEventListener("error", e => reportError(`Page error: ${e.message} (${String(e.filename || "").split("/").pop()}:${e.lineno})`));
addEventListener("unhandledrejection", e => reportError("Page error: " + (e.reason?.message || e.reason)));
