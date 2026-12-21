// The receipt of one customer: shown, printed, and with the QR code that Saudi simplified invoices carry (ZATCA, first phase).
import { el, dialog, kilos, money, when } from "./core.js";
import qrcode from "../vendor/qrcode.js";

// Five fields, each as tag + length + UTF-8 text, then base64: seller, VAT number, time, total with VAT, VAT.
export function zatcaCode({ name, vat_number }, created, total, vat) {
  const bytes = [name, vat_number, new Date(created * 1000).toISOString().replace(/\.\d+/, ""), total, vat].flatMap((value, i) => {
    const text = [...new TextEncoder().encode(value)];
    return [i + 1, text.length, ...text];
  });
  return btoa(String.fromCharCode(...bytes));
}

function qr(text) {
  const code = qrcode(0, "M");
  code.addData(text);
  code.make();
  const box = el("div", { class: "qr" });
  box.innerHTML = code.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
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
