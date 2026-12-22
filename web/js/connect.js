// Connecting the shop's own sales program. Three ways, from "nothing to set up" to fully automatic, because every program can do something else.
import { $, el, state, LANG, get, send, toast, dialog, button, confirmed, copyText, ago } from "./core.js";
import { barcodeSvg, priceCode } from "./barcode.js";

const DOCS = "https://github.com/Abdullatif-kh/massvision/blob/main/docs/integration.md";
const address = () => (state.demo ? "https://your-server.example" : location.origin + location.pathname.replace(/\/(index\.html)?$/, "")) + "/api/v1";
const lamp = c => c.last_error ? ["bad", "Cannot deliver"] : Math.max(c.last_used || 0, c.last_sent || 0) ? ["ok", "Connected"] : ["wait", "Waiting for the first contact"];

// two arrows between the program and the scale: prices one way, sales the other
const picture = () => el("div", { class: "swap" }, el("b", {}, "Sales program"), el("span", {}, el("i", {}, "Prices"), el("i", {}, "Sales")), el("b", {}, "Scales"));

export async function showPosCard(box) {
  const list = state.user.gateway ? [] : await get("connections").catch(() => []);
  box.replaceChildren(el("h2", {}, "Your sales program"), picture(),
    ...(state.user.gateway ? [el("p", {}, "This is a gateway. Connect the sales program to the cloud server.")] : list.length ? list.map(c => el("div", { class: "row" }, el("b", { "data-raw": "" }, c.name), el("i", { class: "pill " + lamp(c)[0] }, lamp(c)[1]))) : [el("p", {}, "Every sale on the scale appears in your cashier or accounting program, and a price changed there is on all scales at once.")]),
    ...(state.user.gateway ? [] : [el("a", { class: "btn main", href: "#connect" }, list.length ? "Open" : "Connect it")]));
}

export async function openConnect() {
  const box = $("#connect");
  if (state.user.gateway) { location.hash = "shop"; return; }
  try {
    const [list, products] = await Promise.all([get("connections"), get("products")]);
    const coded = products.filter(p => p.active && /^\d{1,5}$/.test(p.code || "")), active = products.filter(p => p.active).length, example = coded[0] || { id: "banana", name: "Banana", code: "101" }, code = priceCode(example.id, 2.44, example.code);
    const way = (n, title, who, ...inside) => el("section", { class: "card step" }, el("b", { class: "num", "aria-hidden": "true" }, String(n)), el("div", { class: "stack" }, el("div", {}, el("h2", {}, title), el("p", { class: "fine" }, who)), ...inside));
    box.replaceChildren(el("div", { class: "head" }, el("h1", {}, "Connect your sales program"), el("a", { class: "btn", href: "#shop" }, "Back to Shop")),
      el("div", { class: "ink" }, picture(), el("p", {}, "Three ways. Start with the first one: it needs nothing but numbers, and works with almost every cash register. The other two add to it.")),
      way(1, "Scan the label at the till", "For every program that can read scale barcodes. Nothing to install.",
        el("div", { class: "scan" }, el("figure", {}, el("div", { class: "code" }, el("div", { class: "bars" }), el("span", { dir: "ltr" }, code)), el("figcaption", { dir: "ltr" }, "21 · ", el("b", {}, code.slice(2, 7)), " · ", el("b", {}, code.slice(7, 12)), " · ", code.slice(12))),
          el("ol", { class: "steps" }, el("li", {}, "Give every product here the same number it has in your program (1 to 5 digits)."), el("li", {}, "In your program, turn on scale barcodes with this pattern: ", el("b", {}, "starts with 21, then 5 digits product, 5 digits price in halalas.")), el("li", {}, "The cashier scans the label: the product and the price appear."))),
        el("p", {}, coded.length === active ? "All products have a number." : `${coded.length} of ${active} products have a number.`), el("div", { class: "line" }, el("a", { class: "btn main", href: "#products" }, "Give products their numbers"))),
      way(2, "Bring the prices as a file", "For programs that can export a price list, or for prices kept in Excel.",
        el("p", {}, "Export the list from your program and choose it on the Products page. You see every change before it is saved."), el("div", { class: "line" }, el("a", { class: "btn", href: "#products" }, "Open Products, then Price list file"))),
      way(3, "Automatic, both ways", "For programs with an API, or with a developer who can add a few lines.",
        el("p", {}, "A new price in the program is on every scale with the next item. Every sale, correction and receipt arrives in the program within seconds. If the program is off, the sales wait and nothing is lost."),
        ...list.map(connection), addForm(list)));
    box.querySelector(".bars").innerHTML = barcodeSvg(code);
  } catch (e) { toast(e.message, true); }
}

function addForm(list) {
  const name = el("input", { required: true, maxLength: 40, placeholder: "Name of the program", "aria-label": "Name of the program" });
  return el("form", { class: "line grow", onsubmit: async e => {
    e.preventDefault();
    try { const made = await send("POST", "connections", { name: name.value.trim() }); await openConnect(); showKey(made.name, made.key); } catch (x) { toast(x.message, true); }
  } }, name, el("button", { class: "btn" + (list.length ? "" : " main") }, list.length ? "Connect another program" : "Create a connection"));
}

const copyRow = (label, value) => { const input = el("input", { value, readOnly: true, dir: "ltr", onfocus: () => input.select() }); return el("div", { class: "copy" }, el("label", {}, label, input), button("Copy", () => copyText(value))); };
function showKey(name, key) {
  const letter = LANG === "ar" ? `السلام عليكم، نرغب بربط برنامج المبيعات عندنا مع موازين MassVision.\n\nالعنوان: ${address()}\nالمفتاح: ${key}\nالدليل مع أمثلة: ${DOCS}\n\nنحتاج أمرين:\n1. إذا تغيّر سعر في البرنامج يُرسل إلى الموازين.\n2. كل عملية بيع على الميزان تُسجَّل في البرنامج.` : `Please connect our sales program with our MassVision scales.\n\nAddress: ${address()}\nKey: ${key}\nGuide with examples: ${DOCS}\n\nWe need two things:\n1. When a price changes in the program, send it to the scales.\n2. Every sale on the scale should be booked in the program.`;
  dialog(close => [el("h2", {}, "The connection is ready"), el("p", {}, "The key is shown only now. Whoever has it can read your sales and change prices, so give it only to the person who sets up your program."),
    copyRow("Address", address()), copyRow("Key", key), el("p", {}, "Not a technician? Copy the finished message and send it to the support of your sales program."),
    el("div", { class: "line" }, button("Copy the message for support", () => copyText(letter), { kind: "main" }), el("button", { class: "btn", onclick: () => close() }, "Done"))]);
}

function connection(c) {
  const url = el("input", { value: c.hook_url, placeholder: "https://…", dir: "ltr", type: "url", "aria-label": "Address that receives the sales" }), prices = el("input", { type: "checkbox", checked: c.prices }), result = el("p", { class: "fine", role: "status" });
  const where = "connections/" + c.id, save = async body => { await send("PATCH", where, body); toast("Saved"); };
  const tell = r => { result.className = r.ok ? "good" : "poor"; result.textContent = r.ok ? `The test sale arrived in ${r.ms} ms.` : r.problem; };
  if (c.last_error) tell({ problem: c.last_error });
  prices.onchange = () => save({ prices: prices.checked }).catch(e => { toast(e.message, true); prices.checked = !prices.checked; });
  return el("article", { class: "linkcard" }, el("div", { class: "head" }, el("h3", { "data-raw": "" }, c.name), el("i", { class: "pill " + lamp(c)[0] }, lamp(c)[1])),
    el("p", { class: "fine" }, `Last request ${ago(c.last_used)}`, c.hook_url ? `, last sale sent ${ago(c.last_sent)}` : "", c.waiting ? `, ${c.waiting} waiting` : ""),
    el("label", { class: "check" }, prices, "This program may change products and prices"),
    el("form", { class: "copy", onsubmit: async e => { e.preventDefault(); try { await save({ hook_url: url.value.trim() }); if (url.value.trim()) tell(await send("POST", where + "/test")); else openConnect(); } catch (x) { tell({ problem: x.message }); } } }, el("label", {}, "Send every sale to this address (your program shows it as webhook URL)", url), el("button", { class: "btn" }, "Save and test")), result,
    el("details", {}, el("summary", {}, "For the developer"), el("p", {}, "Send a price:"), el("pre", { class: "out", dir: "ltr" }, el("code", {}, `curl -X PUT ${address()}/products \\\n  -H "Authorization: Bearer KEY" -H "Content-Type: application/json" \\\n  -d '{"products": [{"code": "101", "name": "Banana", "price_per_kg": "6.50"}]}'`)),
      el("p", {}, "Every sale arrives like this:"), el("pre", { class: "out", dir: "ltr" }, el("code", {}, '{"type": "sale.saved", "timestamp": "2027-01-14T16:20:05Z",\n "data": {"id": "sale-5f1c…", "product_code": "101", "product_name": "Banana",\n          "weight_kg": "0.348", "price_per_kg": "6.50", "total": "2.26", …}}')),
      el("div", { class: "line" }, el("a", { class: "btn", href: DOCS, target: "_blank", rel: "noopener" }, "Guide with examples"), button("Copy the signing secret", async () => copyText((await get(where + "/secret")).secret)))),
    el("div", { class: "line" }, button("New key", async () => { if (await confirmed("Make a new key? The old one stops working at once.", "Make a new key")) showKey(c.name, (await send("POST", where + "/key")).key); }), button("Disconnect", async () => { if (!await confirmed(`Disconnect ${c.name}?`, "Disconnect")) return; await send("DELETE", where); openConnect(); }, { kind: "quiet" })));
}
