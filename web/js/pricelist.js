// The price list as a file: change prices in Excel, or take over the list your sales program exports. Nothing is saved before you have seen
// what would change.
import { el, state, send, toast, dialog, button, busy, download, chooseFile, money } from "./core.js";

const COLUMNS = {
  code: ["code", "plu", "sku", "barcode", "item code", "item no", "number", "رقم", "رقم الصنف", "الرقم", "الكود", "كود", "رمز الصنف", "الباركود"],
  name: ["name", "item", "product", "description", "item name", "product name", "الاسم", "اسم الصنف", "الصنف", "اسم المنتج", "المنتج", "الوصف"],
  price_per_kg: ["price", "price per kg", "price_kg", "price_per_kg", "unit price", "sale price", "sales price", "السعر", "سعر البيع", "سعر الكيلو", "سعر الوحدة"],
  stock_kg: ["stock", "stock kg", "stock_kg", "quantity", "qty", "on hand", "المخزون", "الكمية", "الرصيد"],
};

// Rows of a CSV text. Excel writes commas or semicolons depending on the country, and other programs write tabs.
export function rowsOf(text) {
  text = text.replace(/^\ufeff/, "");
  const first = text.split(/\r?\n/, 1)[0], mark = ["\t", ";", ","].map(m => [first.split(m).length, m]).sort((a, b) => b[0] - a[0])[0][1], rows = [];
  let row = [], cell = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) { if (c !== '"') cell += c; else if (text[i + 1] === '"') { cell += '"'; i++; } else quoted = false; }
    else if (c === '"') quoted = true;
    else if (c === mark) { row.push(cell); cell = ""; }
    else if (c === "\n") { row.push(cell); rows.push(row); row = []; cell = ""; }
    else if (c !== "\r") cell += c;
  }
  if (cell || row.length) rows.push([...row, cell]);
  return rows.map(r => r.map(c => c.trim())).filter(r => r.some(Boolean));
}
const latin = s => s.replace(/[٠-٩]/g, d => "٠١٢٣٤٥٦٧٨٩".indexOf(d)).replace("٫", ".");
export const number = s => { s = latin(s).replace(/[^\d.,-]/g, ""); if (s.includes(",") && s.includes(".")) s = s.replaceAll(s.lastIndexOf(",") > s.lastIndexOf(".") ? "." : ",", ""); return s.replace(",", "."); };

export function productsOf(text) {
  const [head, ...rows] = rowsOf(text), clean = head?.map(h => h.toLowerCase().replace(/[()]/g, "").replace(/\s*(sar|ر\.س|ريال)\s*/g, "").trim()) || [];
  const at = Object.fromEntries(Object.entries(COLUMNS).map(([key, names]) => [key, clean.findIndex(h => names.includes(h))]));
  if (at.price_per_kg < 0 && at.stock_kg < 0) throw Error("The first row needs column titles: Code, Name, Price, Stock. Only the columns you want to change are needed.");
  if (at.code < 0 && at.name < 0) throw Error("The file needs a column called Code or Name, to know which product each price belongs to.");
  return rows.map(r => {
    const item = {}, cell = key => at[key] >= 0 ? r[at[key]] || "" : "";
    if (cell("code")) item.code = latin(cell("code"));
    if (cell("name")) item.name = cell("name").slice(0, 40);
    if (cell("price_per_kg")) item.price_per_kg = String(Math.round(Number(number(cell("price_per_kg"))) * 100) / 100);
    if (cell("stock_kg") && Number(number(cell("stock_kg"))) >= 0) item.stock_kg = Number(number(cell("stock_kg")));
    return item;
  }).filter(i => i.code || i.name);
}

async function read(file) {
  if (/\.xlsx?$/i.test(file.name)) throw Error("This is an Excel workbook. In Excel choose Save as, then CSV, and choose that file.");
  const bytes = await file.arrayBuffer();
  try { return new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch { return new TextDecoder("windows-1256").decode(bytes); }       // Arabic Excel without UTF-8
}
const quote = v => /[",;\n]/.test(v ?? "") ? `"${String(v).replaceAll('"', '""')}"` : v ?? "", plain = t => /^[=+\-@]/.test(t) ? "'" + t : t;

export function priceList(products, done) {
  const save = () => download(new Blob(["\ufeffCode,Name,Price,Stock\r\n" + products.map(p => [p.code, plain(p.name), p.was_kg || p.price_kg, p.stock_g == null ? "" : p.stock_g / 1000].map(quote).join()).join("\r\n")], { type: "text/csv" }), "massvision-prices.csv");
  dialog(close => [el("h2", {}, "Change many prices at once"),
    el("ol", { class: "steps" }, el("li", {}, el("b", {}, "Download the list. "), "It opens in Excel or Google Sheets."), el("li", {}, el("b", {}, "Change the prices "), "and save it as CSV. A new row adds a product."), el("li", {}, el("b", {}, "Choose the file. "), "You see every change before it is saved.")),
    el("p", { class: "fine" }, "A price file from your sales program works too, if its first row has titles such as Code, Name and Price."),
    el("div", { class: "line" }, button("Download the list", save), button("Choose a file", async () => { const file = await chooseFile(".csv,.txt,.tsv,.xlsx,text/csv"); if (file) await preview(productsOf(await read(file)), done); }, { kind: "main" }), el("button", { class: "btn quiet", onclick: () => close() }, "Close"))]);
}

async function preview(items, done) {
  if (!items.length) throw Error("No products were found in this file");
  const parts = [], call = async dry => { const all = []; for (let i = 0; i < items.length; i += 500) all.push(...(await send("POST", "products/import", { products: items.slice(i, i + 500), dry })).products); return all; };
  const found = await call(true), of = kind => found.filter(p => p.result === kind), changed = of("changed"), added = of("added"), bad = of("refused");
  const block = (title, list, row) => list.length && parts.push(el("h3", {}, title), el("div", { class: "tall" }, list.slice(0, 200).map(row)));
  block("Will change", changed, p => el("p", { class: "pair" }, el("span", {}, p.name), p.new_price ? el("b", {}, el("s", {}, money(p.old_price)), " → ", money(p.new_price)) : el("span", {}, "details")));
  block("Will be added", added, p => el("p", { class: "pair" }, el("span", {}, p.name), el("span", {}, p.code || "")));
  block("Cannot be used", bad, p => el("p", { class: "pair poor" }, el("span", {}, p.name || p.code), el("span", {}, p.problem)));
  const go = el("button", { class: "btn main", disabled: !changed.length && !added.length }, "Save the changes");
  dialog(close => {
    go.onclick = () => busy(go, "Saving…", async () => { await call(false); close(); toast("Saved. The scales use the new prices now."); done(); });
    return [el("h2", {}, changed.length || added.length ? "Please check" : "Nothing to change"), el("p", {}, `${changed.length} changed, ${added.length} new, ${of("same").length} the same`, bad.length ? `, ${bad.length} not usable` : ""), ...parts, el("div", { class: "line" }, go, el("button", { class: "btn quiet", onclick: () => close() }, "Close"))];
  });
}
