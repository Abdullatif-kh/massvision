// The counter: live weight, what the camera saw, the printed price label, the basket, and the screen for the customer.
import { tr, LOCALE, setText, $, $$, el, state, get, send, toast, kilos, when, money, busy, dialog, picture, PICTURES, ofScale, isOwner } from "./core.js";
import { barcodeSvg, priceCode } from "./barcode.js";
import { showReceipt } from "./receipt.js";

let now = null, basket = { items: [], total: "0.00" }, basketKey = null;

export async function openStation() {
  const none = !state.scale;
  $("#ticket").className = "ticket idle";
  printed = ""; basketKey = null;
  if (none) {
    phase("No scale yet", "");
    setText($("#blankTitle"), "Connect your first scale"); $("#blankText").shows = null;
    $("#blankText").replaceChildren(isOwner() ? el("a", { href: "#developer/install" }, "Install the firmware and pair it") : "Ask the owner to pair a scale.", " or ", el("a", { href: "?demo" }, "try a simulated one"), ".");
  }
}

export async function refreshStation() {
  try { show(await get(ofScale("station"))); }
  catch (e) { tape.to(0); phase(e.message, ""); }
}

function phase(text, look) {
  setText($("#phase"), text);
  $("#scale").className = "scale " + look;
}

function show(s) {
  now = s;
  const alone = state.demo && s.screen.mode !== "off" && s.screen.mode !== "splash";             // the demo can see the board itself
  const loaded = s.online && s.weight_g >= 5, problem = s.stable && !s.product ? s.problem : null, p = s.product;
  $("#weight").textContent = kilos(s.weight_g);
  $("#weight").parentNode.classList.toggle("long", s.weight_g >= 10000);
  tape.to(s.weight_g);
  $("#calNote").hidden = !(s.online && !s.calibrated);

  if (!s.online) phase(alone ? "No internet, selling on its own" : "The scale is off or not connected", "");
  else if (p) phase(p.source === "manual" ? "Chosen by you" : "Recognised", "sold");
  else if (problem) phase("Not sold", "refused");
  else if (loaded) phase(s.stable ? "Looking…" : "Weighing…", "looking");
  else phase("Ready", "");

  showView(s, loaded);
  showGuesses(loaded ? s.top : []);
  showTicket(s, problem, alone);
  $("#fix").hidden = !(s.online && s.stable);
  setText($("#wrongItem"), p ? "Wrong item?" : "Choose the item");
  $("#cancelSale").hidden = !s.sale;
  const key = [s.session, s.sale, p?.id, s.weight_g].join();
  if (key !== basketKey) { basketKey = key; loadBasket(); if (!state.demo) loadRecent(); }
  showCustomer();
}

async function loadRecent() {
  const sales = await get("sales?limit=5");
  $("#recent").hidden = !sales.length;
  $("#recentRows").replaceChildren(...sales.map(s => el("div", { class: "row" }, el("span", {}, picture(s.product_id, s.product_name), el("b", {}, s.product_name), el("small", {}, `${kilos(s.weight_g)} kg, ${when(s.created)}`)), el("b", {}, s.total))));
}

// The picture is drawn so that the area the model sees fills the square, turned upright (the camera hangs upside down).
function showView(s, loaded) {
  const photo = $("#viewPhoto"), art = $("#viewArt");
  photo.hidden = !s.photo;
  if (s.photo) {
    if (photo.dataset.src !== s.photo) photo.src = photo.dataset.src = s.photo;
    const [cx, cy, size] = s.roi || [320, 240, 480];
    photo.style.cssText = `width:${64000 / size}%;left:${50 - (640 - cx) / size * 100}%;top:${50 - (480 - cy) / size * 100}%;transform:rotate(180deg)`;
  }
  art.hidden = !!s.photo;
  if (!s.photo) {
    const src = loaded && PICTURES.includes(s.product?.id) ? `assets/fruit/${s.product.id}.png` : "assets/icon.svg";
    if (art.getAttribute("src") !== src) art.src = src;
  }
}

export const labelName = label => label === "other" ? "Not fruit" : label.charAt(0).toUpperCase() + label.slice(1);
export const guessRows = top => top.map(g => {
  const percent = Math.round(g.conf * 100), bar = el("i");
  bar.style.setProperty("--p", percent + "%");
  return el("li", {}, el("span", {}, labelName(g.label)), bar, el("span", {}, percent + "%"));
});
function showGuesses(top) {
  const list = $("#guesses"), key = JSON.stringify(top);
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  list.replaceChildren(...guessRows(top));
}

let printed = "";
function showTicket(s, problem, alone) {
  const ticket = $("#ticket"), p = s.product;
  if (p) {
    const code = priceCode(p.id, Number(p.total), p.code), key = [s.session, p.id, s.weight_g, p.total, p.confidence].join();
    if (key === printed) return;
    if (printed.split(",")[0] !== String(s.session)) { ticket.className = "ticket idle"; void ticket.offsetWidth; }     // new item: print again
    printed = key;
    $("#tkName").textContent = p.name;
    $("#tkWeight").textContent = kilos(s.weight_g) + " kg";
    $("#tkUnit").replaceChildren(p.price_kg + " SAR", p.was_kg ? el("s", {}, p.was_kg) : "");
    $("#tkTotal").textContent = p.total;
    $("#tkTime").textContent = new Date().toLocaleString(LOCALE, { hourCycle: "h23", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
    $("#tkBars").innerHTML = barcodeSvg(code);
    $("#tkCode").textContent = code;
    $("#tkSource").textContent = p.source === "manual" ? "Item chosen by the seller." : `Recognised by the camera, ${Math.round(p.confidence * 100)}% sure.`;
    ticket.className = "ticket printed";
    return;
  }
  printed = "";
  const look = "ticket " + (problem ? "refused" : "idle"), title = problem ? problem.text : !s.online ? (alone ? "The server cannot see the scale" : "The scale is not connected") : "Put one kind of fruit or vegetable on the scale";
  const text = problem ? problem.hint : !s.online ? (alone ? "Its own screen, below, still shows the item and the price. The sale arrives here when the internet is back." : state.demo ? "This is a simulated one. Turn it on, or just pick something from the shelf." : "Check its power and Wi-Fi. Sales it makes meanwhile arrive when it is back.") : "It is recognised, weighed and priced for you. The label prints here.";
  $("#powerOn").hidden = !state.demo || s.online || s.screen.mode !== "off";
  if (ticket.className !== look) ticket.className = look;
  setText($("#blankTitle"), title);
  setText($("#blankText"), text);
}

$("#powerOn").onclick = () => dispatchEvent(new Event("power-on"));                      // the online demo listens (js/demo.js)

// ---- choosing the item by hand: big buttons, usable with a thumb
$("#wrongItem").onclick = async () => {
  const products = (await get("products")).filter(p => p.active), session = now.session;
  dialog(close => [el("h2", {}, "What is on the scale?"), el("div", { class: "touch" }, products.map(p => el("button", { onclick: async () => {
    close();
    try { show(await send("POST", ofScale("item"), { session, product_id: p.id })); } catch (e) { toast(e.message, true); }
  } }, picture(p.id, p.name), el("b", {}, p.name), el("span", {}, p.price_kg + " SAR/kg"))))], "wide");
};
$("#cancelSale").onclick = e => busy(e.target, "", async () => { await send("DELETE", ofScale("item")); basketKey = null; toast("Sale cancelled"); });

// ---- basket
async function loadBasket() {
  try { basket = await get(ofScale("basket")); } catch { return; }
  $("#basketItems").replaceChildren(...basket.items.slice().reverse().map(i => el("li", {}, picture(i.product_id, i.product_name), el("span", {}, i.product_name, el("small", {}, kilos(i.weight_g) + " kg")), el("b", {}, i.total))));
  $("#basketCount").textContent = basket.items.length === 1 ? "1 item" : basket.items.length + " items";
  $("#basketTotal").textContent = money(basket.total);
  $$("#payCard, #payCash, #nextOne").forEach(b => { b.disabled = !basket.items.length; });
  showCustomer();
}
const pay = how => e => busy(e.target, "Saving…", async () => { const r = await send("POST", ofScale("basket/pay"), { payment: how }); basketKey = null; showReceipt(r); }).then(loadBasket);
$("#payCard").onclick = pay("card");
$("#payCash").onclick = pay("cash");
$("#nextOne").onclick = e => busy(e.target, "", async () => { await send("DELETE", ofScale("basket")); toast("Ready for the next customer"); }).then(loadBasket);

// ---- the screen that faces the customer
$("#screenBtn").onclick = () => { $("#customer").hidden = false; document.documentElement.requestFullscreen?.().catch(() => {}); customerKey = ""; showCustomer(); $("#customerClose").focus(); };
$("#customerClose").onclick = () => { $("#customer").hidden = true; if (document.fullscreenElement) document.exitFullscreen(); $("#screenBtn").focus(); };
let customerKey = "";
function showCustomer() {
  if ($("#customer").hidden || !now) return;
  const p = now.product, key = JSON.stringify([p, now.weight_g, basket.total]);
  if (key === customerKey) return;
  customerKey = key;
  $("#customerBody").replaceChildren(...(p
    ? [picture(p.id, p.name), el("div", {}, el("h2", {}, p.name), el("p", {}, `${kilos(now.weight_g)} kg × ${p.price_kg} SAR`), el("p", { class: "big" }, p.total, el("small", {}, " SAR")))]
    : [el("img", { src: "assets/icon.svg", alt: "" }), el("div", {}, el("h2", {}, now.weight_g ? "One moment…" : "Place your item on the scale"), el("p", {}, now.weight_g ? kilos(now.weight_g) + " kg" : "One kind at a time"))]));
  $("#customerCount").textContent = basket.items.length === 1 ? "1 item" : basket.items.length + " items";
  $("#customerTotal").textContent = money(basket.total) + " SAR";
}

// ---- the measuring tape: the weight slides under a fixed lime mark, like the ruler in the MassVision logo
const tape = (() => {
  const canvas = $("#tape"), pen = canvas.getContext("2d"), STEP = 13;                     // pixels per 10 g
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  let shown = 0, goal = 0, running = false;
  function draw() {
    const w = canvas.clientWidth, h = canvas.clientHeight, dpr = devicePixelRatio || 1;
    if (!w) return;
    if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    pen.setTransform(dpr, 0, 0, dpr, 0, 0);
    pen.clearRect(0, 0, w, h);
    pen.font = "600 15px Archivo, Cairo, sans-serif"; pen.textAlign = "center"; pen.direction = document.dir || "ltr";
    const first = Math.max(0, Math.floor(shown / 10 - w / 2 / STEP)), last = Math.min(1000, Math.ceil(shown / 10 + w / 2 / STEP));
    for (let i = first; i <= last; i++) {
      const x = w / 2 + (i - shown / 10) * STEP, big = i % 10 === 0;
      pen.fillStyle = big ? "#fff" : "#7d8276";
      pen.fillRect(x - 1, 0, 2, big ? 26 : i % 5 === 0 ? 18 : 11);
      if (big && Math.abs(x - w / 2) > 4) pen.fillText(tr(i < 100 ? i * 10 + " g" : (i / 100).toFixed(1) + " kg"), x, 47);
    }
    pen.fillStyle = "#d8ed28";
    pen.fillRect(w / 2 - 2, 0, 4, h);
  }
  function step() {
    shown += (goal - shown) * .16;
    if (Math.abs(goal - shown) < .2 || still.matches) shown = goal;
    draw();
    running = shown !== goal;
    if (running) requestAnimationFrame(step);
  }
  new ResizeObserver(draw).observe(canvas);
  document.fonts?.ready.then(draw);
  return { to(grams) { goal = Math.max(0, grams); if (!running && goal !== shown) { running = true; requestAnimationFrame(step); } } };
})();
