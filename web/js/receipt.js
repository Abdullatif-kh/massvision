// The receipt of one customer: shown and printed.
import { el, dialog, kilos, money, when } from "./core.js";
import { zatcaCode, qrSvg } from "./zatca.js";

function qr(text) {
  const box = el("div", { class: "qr" });
  box.innerHTML = qrSvg(text);
  return box;
}

export const paper = r => el("article", { class: "receipt" },
  el("h2", {}, r.shop.name || "MassVision"),
  r.vat != null && el("p", {}, "Simplified tax invoice"),
  el("p", {}, `No. ${r.number}, ${when(r.created)}`),
  r.vat != null && el("p", {}, "VAT number " + r.shop.vat_number),
  el("table", {}, el("tbody", {}, r.items.map(i => el("tr", {}, el("td", {}, el("b", {}, i.product_name), el("small", {}, `${kilos(i.weight_g)} kg × ${i.price_kg}`)), el("td", { class: "n" }, i.total))))),
  r.vat != null && el("p", { class: "pair" }, el("span", {}, "VAT 15%, included"), el("span", {}, r.vat)),
  el("p", { class: "pair grand" }, el("span", {}, "Total SAR"), el("b", {}, money(r.total))),
  el("p", {}, r.payment === "card" ? "Paid by card" : "Paid in cash"),
  r.vat != null && qr(zatcaCode(r.shop, r.created, r.total, r.vat)),
  r.shop.note && el("p", {}, r.shop.note));

export const showReceipt = r => dialog(close => [paper(r), el("div", { class: "line noprint" }, el("button", { class: "btn main", onclick: () => print() }, "Print"), el("button", { class: "btn", onclick: () => close() }, "Done"))], "paper");
