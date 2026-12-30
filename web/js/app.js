// Start-up: find out whether there is a server (otherwise: online demo), sign in, switch pages, keep the visible page fresh.
import { LANG, switchLanguage, $, $$, el, state, store, get, send, toast, onSignedOut, isOwner } from "./core.js";
import { refreshStation, openStation } from "./station.js";
import { openSales } from "./sales.js";
import { openProducts } from "./products.js";
import { openShop } from "./shop.js";
import { openConnect } from "./connect.js";
import { openDeveloper, closeDeveloper } from "./developer.js";

const PAGES = { station: openStation, sales: openSales, products: openProducts, shop: openShop, connect: openConnect, developer: openDeveloper };

function showPage() {
  if (!state.user) return;
  let [page, part] = location.hash.slice(1).split("/");
  if (!(page in PAGES) || (["shop", "connect", "developer"].includes(page) && !isOwner())) page = "station";
  if (state.page !== page) scrollTo(0, 0);
  if (state.page === "developer" && page !== "developer") closeDeveloper();
  state.page = page;
  for (const id in PAGES) $("#" + id).hidden = id !== page;
  $$("#nav a").forEach(a => a.toggleAttribute("aria-current", a.hash === "#" + (page === "connect" ? "shop" : page)));
  PAGES[page](part);
}
addEventListener("hashchange", showPage);

// ---- accounts
let setupNeeded = false;
async function showGate() {
  Object.assign(state, { token: "", user: null });
  store.del("token");
  $("#top").hidden = true;
  for (const id in PAGES) $("#" + id).hidden = true;
  const { needed, code } = await get("setup");
  setupNeeded = needed;
  $("#loginTitle").textContent = needed ? "Create the owner account" : "Sign in";
  $("#loginText").textContent = needed ? "This is the first visit. The owner sets prices, staff and scales." : "Use the account of your shop.";
  $("#codeRow").hidden = !(needed && code);
  $("#loginGo").textContent = needed ? "Create account" : "Sign in";
  $("#loginPass").autocomplete = needed ? "new-password" : "current-password";
  $("#gate").hidden = false;
}
onSignedOut(() => { toast("Please sign in again"); showGate(); });

$("#login").onsubmit = async e => {
  e.preventDefault();
  const account = { username: $("#loginName").value.trim(), password: $("#loginPass").value };
  try {
    if (setupNeeded) await send("POST", "setup", { ...account, code: $("#loginCode").value.trim() });
    state.token = (await send("POST", "login", account)).token;
    store.set("token", state.token);
    $("#loginPass").value = "";
    await enter();
  } catch (err) { toast(err.message, true); }
};

export async function signOut() { await send("POST", "logout").catch(() => {}); showGate(); }

async function enter() {
  state.user = await get("me");
  $("#gate").hidden = true;
  $("#top").hidden = false;
  $$("[data-owner]").forEach(n => { n.hidden = !isOwner(); });
  await loadScales();
  showPage();
}

// ---- the scale in the header
export async function loadScales() {
  state.scales = await get("scales");
  const own = state.scales.filter(s => s.type === "scale" && !s.gateway), pick = $("#scalePick"), key = own.map(s => s.id + s.name).join();
  if (!own.some(s => s.id === state.scale)) state.scale = own.find(s => s.id === store.get("scale"))?.id || own[0]?.id || "";
  if (pick.dataset.key !== key) {
    pick.dataset.key = key;
    pick.replaceChildren(...(own.length ? own.map(s => el("option", { value: s.id }, s.name)) : [el("option", { value: "" }, "No scale yet")]), ...(isOwner() ? [el("option", { value: "+" }, "+ Add a scale")] : []));
  }
  pick.value = state.scale;
  $("#lamp").className = own.find(s => s.id === state.scale)?.online ? "on" : "";
  $("#lamp").title = own.find(s => s.id === state.scale)?.online ? "Online" : "Offline";
}
$("#scalePick").onchange = e => { if (e.target.value === "+") { e.target.value = state.scale; location.hash = "developer/install"; return; } state.scale = e.target.value; store.set("scale", state.scale); showPage(); loadScales(); };

setInterval(() => { if (state.user && !document.hidden) loadScales().catch(() => {}); }, 5000);
(async function follow() {                                    // the station page asks again as soon as it has an answer
  if (state.user && state.page === "station" && !document.hidden && state.scale) await refreshStation();
  setTimeout(follow, state.demo ? 120 : 500);
})();

$$(".lang").forEach(b => { if (LANG === "ar") { b.textContent = "English"; b.lang = "en"; } b.onclick = switchLanguage; });

// ---- start
(async () => {
  const wanted = new URLSearchParams(location.search).has("demo") || "demo" in document.documentElement.dataset;                      // tools/build_site.py marks the copy on the website
  const server = !wanted && await fetch("api/health").then(r => r.ok && r.json()).then(j => j?.status === "ok").catch(() => false);
  if (!server) {
    state.demo = true;
    await (await import("./demo.js")).startDemo();
    document.body.classList.add("demo");
    $("#demoTag").hidden = false;
    if (location.pathname.endsWith("/app/")) {                                                          // on the website: the same bar as on its other pages (site/header.html)
      const home = LANG === "ar" ? "../ar/" : "../";
      $(".brand").href = home;
      $("#nav").prepend(el("a", { class: "site", href: home }, "Home"), el("a", { class: "site", href: home + "try/" }, "Try it"));
    }
    state.token = "demo";
    return enter();
  }
  state.token = store.get("token", "");
  if (state.token) try { return await enter(); } catch (e) { if (e.status !== 401) toast(e.message, true); }
  if (!state.user && $("#gate").hidden) showGate();
})();
