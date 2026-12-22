// Products: prices, offers and stock.
import { $, el, state, get, send, toast, picture, dialog, isOwner } from "./core.js";
import { priceList } from "./pricelist.js";

let products = [];
export async function openProducts(part) {
  $("#gatewayNote").hidden = !state.user.gateway;
  try { products = await get("products"); show(); if (part === "new" && isOwner() && !state.user.gateway) edit(null); } catch (e) { toast(e.message, true); }
}
$("#findProduct").oninput = show;

const kg = g => (g / 1000).toFixed(1) + " kg";
const stockText = p => p.stock_g == null ? "" : p.stock_g <= 0 ? "Sold out" : p.stock_g <= p.low_g ? `Low: ${kg(p.stock_g)} left` : `${kg(p.stock_g)} left`;
function show() {
  const word = $("#findProduct").value.trim().toLowerCase(), editable = isOwner() && !state.user.gateway;
  $("#productGrid").replaceChildren(...products.filter(p => p.name.toLowerCase().includes(word)).sort((a, b) => b.active - a.active || a.name.localeCompare(b.name)).map(p =>
    el(editable ? "button" : "div", { class: "good" + (p.active ? "" : " off"), onclick: editable && (() => edit(p)) }, picture(p.id, p.name),
      el("b", {}, p.name), el("span", { class: "cost" }, p.price_kg, el("small", {}, " SAR/kg"), p.was_kg && el("s", {}, p.was_kg)),
      el("span", { class: "tags" }, !p.active && el("i", { class: "tag" }, "Not for sale"), p.was_kg && el("i", { class: "tag on" }, "Offer"), p.stock_g != null && el("i", { class: "tag" + (p.stock_g <= p.low_g ? " off" : "") }, stockText(p))))));
}
$("#addProduct").onclick = () => edit(null);
$("#priceList").onclick = () => priceList(products, openProducts);

function edit(p) {
  const field = (label, value, more = {}) => { const input = el("input", { value: value ?? "", inputMode: "decimal", ...more }); return [el("label", {}, label, input), input]; };
  const [nameRow, name] = field("Name", p?.name, { inputMode: "text", maxLength: 40, required: true }), [priceRow, price] = field("Price per kg, SAR", p?.was_kg || p?.price_kg, { required: true });
  const [offerRow, offer] = field("Offer price", p?.was_kg ? p.price_kg : "", { placeholder: "No offer" }), [stockRow, stock] = field("In stock, kg", p?.stock_g != null ? p.stock_g / 1000 : "", { placeholder: "Not counted" });
  const [lowRow, low] = field("Warn below, kg", p?.low_g ? p.low_g / 1000 : ""), [codeRow, code] = field("Number in your sales program", p?.code, { inputMode: "text", maxLength: 30, placeholder: "Not needed" }), active = el("input", { type: "checkbox", checked: p ? !!p.active : true });
  const grams = input => Math.round(Number(input.value.replace(",", ".")) * 1000);
  dialog(close => el("form", { class: "stack", onsubmit: async e => {
    e.preventDefault();
    try {
      let now = p;
      if (!p) { const { id } = await send("POST", "products", { name: name.value.trim(), price_kg: price.value.trim() }); now = (await get("products")).find(x => x.id === id); }
      const change = async body => { now = await send("PATCH", "products/" + encodeURIComponent(now.id), { version: now.version, ...body }); };
      const normal = now.was_kg || now.price_kg;
      if (p && Number(price.value) !== Number(normal)) await change({ price_kg: price.value.trim() });
      if (offer.value.trim() !== (now.was_kg ? now.price_kg : "")) await change({ offer_kg: offer.value.trim() });
      await change({ code: code.value.trim(), name: name.value.trim(), active: active.checked, stock_g: stock.value.trim() ? grams(stock) : -1, low_g: low.value.trim() ? grams(low) : 0 });
      toast(`${name.value} saved. The scale uses the new price now.`); close();
    } catch (err) { toast(err.message, true); }
    openProducts();
  } }, el("h2", {}, p ? p.name : "New product"), nameRow, el("div", { class: "pairs" }, priceRow, offerRow, stockRow, lowRow), codeRow, el("label", { class: "check" }, active, "For sale"),
  !p && el("p", { class: "fine" }, "The camera does not know a new product yet: choose it by hand, or ", el("a", { href: "#developer/model", onclick: () => close() }, "teach the camera to recognise it")),
  el("div", { class: "line" }, el("button", { class: "btn main" }, "Save"), el("button", { class: "btn", type: "button", onclick: () => close() }, "Close"))));
}
